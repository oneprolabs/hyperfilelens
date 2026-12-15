package engine

import (
	"context"
	"crypto/ed25519"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/http/httptrace"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"hyperfilelens/agent/internal/model"
)

func TestEstimateManagedTargetClockBoundsAndEvidence(t *testing.T) {
	server := time.Now().UTC().Truncate(time.Second)
	raw, _ := json.Marshal(server)
	for _, tc := range []struct {
		name              string
		offset, roundTrip time.Duration
		change            func(*temporaryS3Identity)
		stamp             json.RawMessage
		want              int64
	}{
		{"slow Agent", -91 * time.Second, 2 * time.Second, nil, raw, -91},
		{"fast Agent", 91 * time.Second, 4 * time.Second, nil, raw, 91},
		{"too much latency", 91 * time.Second, 5 * time.Second, nil, raw, 0},
		{"no meaningful direction", 2 * time.Second, 4 * time.Second, nil, raw, 0},
		{"missing time", -91 * time.Second, time.Second, nil, nil, 0},
		{"unsound time", 7 * 24 * time.Hour, time.Second, nil, raw, 0},
		{"expired credential", -91 * time.Second, time.Second, func(i *temporaryS3Identity) { i.ExpiresAt = server }, raw, 0},
		{"implausible lifetime", -91 * time.Second, time.Second, func(i *temporaryS3Identity) { i.ExpiresAt = server.Add(time.Hour) }, raw, 0},
	} {
		t.Run(tc.name, func(t *testing.T) {
			identity := temporaryS3Identity{
				AccessKeyID: "test-access", SecretAccessKey: "test-secret", SessionToken: "test-session",
				ExpiresAt: server.Add(15 * time.Minute), LeaseExpiresAt: server.Add(30 * time.Minute),
			}
			if tc.change != nil {
				tc.change(&identity)
			}
			sent := server.Add(tc.offset - tc.roundTrip/2)
			if got := estimateManagedTargetClock(identity, tc.stamp, sent, sent.Add(tc.roundTrip), time.Minute).seconds; got != tc.want {
				t.Fatalf("estimate %d, want %d", got, tc.want)
			}
		})
	}
}

func TestRepositoryLeaseManagedTargetClockBoundaryAndValidity(t *testing.T) {
	base := time.Now().UTC().Truncate(time.Second)
	raw, _ := json.Marshal(base)
	identity := temporaryS3Identity{
		AccessKeyID: "test-access", SecretAccessKey: "test-secret", SessionToken: "test-session",
		ExpiresAt: base.Add(15 * time.Minute), LeaseExpiresAt: base.Add(30 * time.Minute),
	}
	for _, offset := range []int{-121, -120, -119, -90, -60, 0, 60, 90, 119, 120, 121} {
		t.Run(fmt.Sprint(offset), func(t *testing.T) {
			local := base.Add(time.Duration(offset) * time.Second)
			projected, deadline, err := validateManagedTargetIdentity(identity, raw, local, local, time.Minute)
			if offset <= -120 || offset >= 120 {
				out := repositoryCredentialFailure(err, nil)
				if out.Result["error_code"] != "AGENT_CLOCK_SKEW" ||
					out.Result["clock_offset_seconds"] != int64(offset) || out.Result["clock_limit_seconds"] != int64(120) {
					t.Fatalf("unexpected skew result: %#v", out.Result)
				}
				return
			}
			if err != nil || !projected.ExpiresAt.Equal(local.Add(15*time.Minute)) || !deadline.Equal(local.Add(14*time.Minute)) {
				t.Fatalf("unexpected validity for offset %d: %v", offset, err)
			}
		})
	}
	for _, tc := range []struct {
		name     string
		offset   time.Duration
		identity time.Time
		lease    time.Time
		expected error
	}{
		{"fast Agent with 75 valid seconds", 110 * time.Second, base.Add(75 * time.Second), identity.LeaseExpiresAt, nil},
		{"slow Agent cannot use expired identity", -110 * time.Second, base.Add(-time.Second), identity.LeaseExpiresAt, errRepositoryIdentityExpired},
		{"expiration equality is expired", -110 * time.Second, base, identity.LeaseExpiresAt, errRepositoryIdentityExpired},
		{"expiration takes precedence over offset", -130 * time.Second, base, identity.LeaseExpiresAt, errRepositoryIdentityExpired},
		{"expired lease cannot be renewed locally", -110 * time.Second, identity.ExpiresAt, base, errRepositoryLeaseExpired},
		{"safety margin is not expiration", -110 * time.Second, base.Add(time.Minute), identity.LeaseExpiresAt, errRepositoryLifetimeInsufficient},
		{"upper credential lifetime is still enforced", -110 * time.Second, base.Add(time.Hour), identity.LeaseExpiresAt, errRepositoryIdentityInvalid},
		{"upper lease lifetime is still enforced", 110 * time.Second, identity.ExpiresAt, base.Add(time.Hour), errRepositoryIdentityInvalid},
	} {
		t.Run(tc.name, func(t *testing.T) {
			local := base.Add(tc.offset)
			i := identity
			i.ExpiresAt, i.LeaseExpiresAt = tc.identity, tc.lease
			_, _, err := validateManagedTargetIdentity(i, raw, local, local, time.Minute)
			if !errors.Is(err, tc.expected) {
				t.Fatalf("got %v, want %v", err, tc.expected)
			}
		})
	}

	sent := base.Add(119 * time.Second)
	_, _, err := validateManagedTargetIdentity(identity, raw, sent, sent.Add(2*time.Second), time.Minute)
	if !errors.Is(err, errRepositoryClockUncertain) {
		t.Fatalf("an offset interval straddling 120s must be inconclusive: %v", err)
	}
	_, _, err = validateManagedTargetIdentity(identity, raw, sent, sent.Add(-time.Second), time.Minute)
	if !errors.Is(err, errRepositoryTimeReference) {
		t.Fatalf("a backwards sample must be inconclusive: %v", err)
	}
	sent = base.Add(90 * time.Second)
	received := sent.Add(2 * time.Second)
	projected, deadline, err := validateManagedTargetIdentity(identity, raw, sent, received, time.Minute)
	if err != nil || !deadline.Equal(sent.Add(14*time.Minute)) || !projected.ExpiresAt.Equal(sent.Add(15*time.Minute)) {
		t.Fatalf("round-trip uncertainty was not subtracted from the remaining lifetime: %v", err)
	}
}

func TestRepositoryLeaseManagedTargetUsesOnlyVerifiedTime(t *testing.T) {
	for _, tc := range []struct {
		name, proof, wantCode string
		offset                time.Duration
		insecure              bool
	}{
		{"verified slow Agent", "valid", "", -90 * time.Second, false},
		{"verified fast Agent", "valid", "", 90 * time.Second, false},
		{"insecure TLS slow Agent", "valid", "", -90 * time.Second, true},
		{"insecure TLS fast Agent", "valid", "", 90 * time.Second, true},
		{"verified Agent beyond threshold", "valid", "AGENT_CLOCK_SKEW", -145 * time.Second, false},
		{"insecure TLS Agent beyond threshold", "valid", "AGENT_CLOCK_SKEW", 145 * time.Second, true},
		{"old control plane", "unsigned", "AGENT_TIME_REFERENCE_UNVERIFIED", -90 * time.Second, false},
		{"configured key file cannot be read", "no-key", "AGENT_TIME_REFERENCE_UNVERIFIED", 0, true},
		{"single-node no key with untrusted time", "compat-time", "", 0, true},
		{"single-node no key and legacy EE", "compat-legacy", "", 0, true},
		{"single-node no key preserves expiry checks", "compat-expired", "REPOSITORY_CREDENTIAL_INVALID", 0, true},
		{"single-node slow clock cannot use an expired identity", "compat-expired", "REPOSITORY_CREDENTIAL_INVALID", -90 * time.Second, true},
		{"single-node slow clock cannot use an expired lease", "compat-expired-lease", "REPOSITORY_CREDENTIAL_INVALID", -90 * time.Second, true},
		{"single-node fast Agent can explain shorter local lifetime", "compat-fast", "REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE", 90 * time.Second, true},
		{"single-node incomplete response is not a lifetime discrepancy", "compat-incomplete", "REPOSITORY_CREDENTIAL_INVALID", -90 * time.Second, true},
		{"single-node long credential alone", "compat-long-credential", "REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE", 0, true},
		{"single-node long lease alone", "compat-long-lease", "REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE", 0, true},
		{"single-node slow Agent can proceed with a fresh grant", "compat-legacy", "", -90 * time.Second, true},
		{"single-node fast Agent can proceed with a fresh grant", "compat-legacy", "", 90 * time.Second, true},
		{"single-node large lifetime discrepancy still fails and can be retried after clock sync", "compat-retry", "REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE", -145 * time.Second, true},
		{"single-node no key does not diagnose an untrusted offset", "compat-time", "REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE", -145 * time.Second, true},
		{"single-node no key with explicit authorization denial", "compat-denied", "REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED", 0, true},
		{"verified HTTPS without an extra key tolerates slow Agent", "compat-tls", "", -90 * time.Second, false},
		{"verified HTTPS without an extra key blocks large skew", "compat-tls", "AGENT_CLOCK_SKEW", 145 * time.Second, false},
		{"verified HTTPS with legacy EE still supports synchronized Agent", "compat-legacy", "", 0, false},
		{"tampered response", "tampered", "AGENT_TIME_REFERENCE_UNVERIFIED", 0, true},
		{"replayed response", "replay", "AGENT_TIME_REFERENCE_UNVERIFIED", 0, true},
		{"expired credential on slow Agent", "expired", "REPOSITORY_CREDENTIAL_EXPIRED", -90 * time.Second, true},
		{"authenticated lease expiry", "lease-expired", "REPOSITORY_EXECUTION_LEASE_EXPIRED", -145 * time.Second, true},
		{"unsigned lease expiry", "unsigned-expiry", "AGENT_TIME_REFERENCE_UNVERIFIED", 0, true},
		{"authorization failure precedes clock and key", "denied", "REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED", -145 * time.Second, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			withProof := !strings.HasPrefix(tc.proof, "compat-")
			t.Setenv(repositoryTimeKeyFileEnv, "")
			t.Setenv("HFL_INSECURE_TLS", "0")
			if tc.insecure {
				t.Setenv("HFL_INSECURE_TLS", "1")
			}
			public, private, err := ed25519.GenerateKey(nil)
			if err != nil {
				t.Fatal(err)
			}
			server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				nonce := r.Header.Get(repositoryTimeNonceHeader)
				if r.URL.Path != testRepositoryLeasePath || withProof && len(nonce) != 64 || !withProof && nonce != "" {
					t.Error("unexpected lease path or nonce for the selected trust mode")
				}
				if tc.proof == "denied" || tc.proof == "compat-denied" {
					w.WriteHeader(http.StatusForbidden)
					return
				}
				serverNow := time.Now().UTC()
				payload := map[string]any{
					"access_key_id": "test-access", "secret_access_key": "test-secret", "session_token": "test-session",
					"expires_at": serverNow.Add(15 * time.Minute), "lease_expires_at": serverNow.Add(30 * time.Minute), "server_time": serverNow,
				}
				status := http.StatusOK
				switch tc.proof {
				case "expired", "compat-expired":
					payload["expires_at"] = serverNow.Add(-time.Second)
				case "compat-expired-lease":
					payload["lease_expires_at"] = serverNow.Add(-time.Second)
				case "compat-fast":
					payload["expires_at"] = serverNow.Add(100 * time.Second)
				case "compat-incomplete":
					delete(payload, "session_token")
				case "compat-long-credential":
					payload["expires_at"] = serverNow.Add(18 * time.Minute)
				case "compat-long-lease":
					payload["lease_expires_at"] = serverNow.Add(33 * time.Minute)
				case "compat-time":
					payload["server_time"] = serverNow.Add(-10 * time.Minute)
					w.Header().Set(repositoryTimeProofHeader, "not-a-trusted-proof")
				case "compat-legacy":
					delete(payload, "server_time")
				}
				if tc.proof == "lease-expired" || tc.proof == "unsigned-expiry" {
					status = http.StatusGone
					payload = map[string]any{"code": "REPOSITORY_EXECUTION_LEASE_EXPIRED", "server_time": serverNow}
				}
				body, _ := json.Marshal(payload)
				if tc.proof == "replay" {
					nonce = strings.Repeat("0", 64)
				}
				if withProof && tc.proof != "unsigned" && tc.proof != "unsigned-expiry" {
					message := fmt.Sprintf("hfl-managed-storage-lease-time-v1\n%s\n%s\n%d\n%s", r.URL.Path, nonce, status, body)
					w.Header().Set(repositoryTimeProofHeader, base64.RawURLEncoding.EncodeToString(ed25519.Sign(private, []byte(message))))
				}
				if tc.proof == "tampered" {
					body = append(body, ' ')
				}
				w.WriteHeader(status)
				_, _ = w.Write(body)
			}))
			defer server.Close()
			engine := New(staticConfigProvider{cfg: &model.AgentConfig{
				DataDir: t.TempDir(), APIBaseURL: server.URL, NodeID: "42", NodeToken: "test-node", OrgKey: "test-org",
			}})
			timing := defaultRepositoryLeaseTiming(time.Hour)
			if !tc.insecure {
				timing.transport = server.Client().Transport
			}
			if withProof {
				keyFile := filepath.Join(t.TempDir(), "trusted-public.pem")
				if tc.proof != "no-key" && tc.proof != "denied" {
					der, err := x509.MarshalPKIXPublicKey(public)
					if err != nil {
						t.Fatal(err)
					}
					if err := os.WriteFile(keyFile, pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der}), 0600); err != nil {
						t.Fatal(err)
					}
				}
				t.Setenv(repositoryTimeKeyFileEnv, keyFile)
			}
			timing.now = func() time.Time { return time.Now().Add(tc.offset) }
			var tlsVerified bool
			ctx := httptrace.WithClientTrace(context.Background(), &httptrace.ClientTrace{
				GotConn: func(conn httptrace.GotConnInfo) {
					if c, ok := conn.Conn.(interface{ ConnectionState() tls.ConnectionState }); ok {
						tlsVerified = len(c.ConnectionState().VerifiedChains) != 0
					}
				},
			})
			ctx, cleanup, err := engine.startRepositoryCredentialLeaseWithTiming(ctx, &repositoryCredentialLease{
				Path: testRepositoryLeasePath, Token: "test-grant", managedTargetValidation: true,
			}, timing)
			if tlsVerified == tc.insecure {
				t.Fatalf("unexpected TLS verification state: %v", tlsVerified)
			}
			if tc.wantCode != "" {
				if err == nil || managedTargetCredentialErrorCode(err) != tc.wantCode || repositoryCredentialFile(ctx) != "" {
					t.Fatalf("expected %s and no published credentials, got %v", tc.wantCode, err)
				}
				if tc.wantCode == "REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE" {
					result := repositoryCredentialFailure(err, nil)
					if result.Result["clock_offset_seconds"] != nil || result.Result["clock_limit_seconds"] != nil {
						t.Fatal("an unverified lifetime discrepancy must not report a clock measurement")
					}
					if tc.proof == "compat-retry" || tc.proof == "compat-fast" {
						seconds, ok := result.Result[clockEstimateField].(int64)
						expected := int64(tc.offset / time.Second)
						if !ok || seconds < expected-2 || seconds > expected+2 {
							t.Fatalf("expected a diagnostic estimate near %d seconds: %v", expected, result.Result)
						}
					} else if result.Result[clockEstimateField] != nil {
						t.Fatal("an inconsistent controller response must not supply an estimate")
					}
				}
				if tc.proof != "compat-retry" {
					return
				}
				// A retry after synchronizing needs neither a key nor a
				// change to the TLS mode. It uses a fresh task and grant.
				timing.now = time.Now
				ctx, cleanup, err = engine.startRepositoryCredentialLeaseWithTiming(context.Background(), &repositoryCredentialLease{
					Path: testRepositoryLeasePath, Token: "test-retry-grant", managedTargetValidation: true,
				}, timing)
			}
			if err != nil {
				t.Fatal(err)
			}
			defer cleanup()
			file, err := os.ReadFile(repositoryCredentialFile(ctx))
			if err != nil {
				t.Fatal(err)
			}
			var identity temporaryS3Identity
			if err = json.Unmarshal(file, &identity); err != nil {
				t.Fatal(err)
			}
			left := identity.ExpiresAt.Sub(timing.now())
			if tc.proof == "compat-legacy" && tc.offset != 0 {
				// Only the local acceptance bounds change; the timestamp handed to S3 is unchanged.
				left += tc.offset
			}
			if left < 14*time.Minute || left > 15*time.Minute || strings.Contains(string(file), "server_time") {
				t.Fatalf("unexpected task-local credential lifetime %s", left)
			}
		})
	}
}

func TestManagedBackupTargetSingleNodeRetriesAfterStorageTimeRejection(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("fake Kopia shell script is Unix-only")
	}
	t.Setenv("HFL_INSECURE_TLS", "1")
	t.Setenv(repositoryTimeKeyFileEnv, "")
	var redemptions, storageRequests atomic.Int32
	var acceptStorageRequests, denyRedemption atomic.Bool
	var controllerOffset atomic.Int64
	controllerOffset.Store(-91)
	controller := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != testRepositoryLeasePath || r.Header.Get(repositoryTimeNonceHeader) != "" {
			t.Error("single-node validation did not use the ordinary redemption endpoint")
		}
		redemptions.Add(1)
		if denyRedemption.Load() {
			w.WriteHeader(http.StatusForbidden)
			return
		}
		now := time.Now().UTC().Add(time.Duration(controllerOffset.Load()) * time.Second)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"access_key_id": "test-access", "secret_access_key": "test-secret",
			"session_token": "test-session", "expires_at": now.Add(15 * time.Minute),
			"lease_expires_at": now.Add(30 * time.Minute), "server_time": now,
		})
	}))
	defer controller.Close()

	marker := map[string]any{
		"deployment_uuid": "deployment-1", "repository_uuid": "repository-42",
		"location_digest": "location-42", "format_version": 1,
		"signature": "signature-42", "marker_path": repositoryOwnershipMarkerPath,
	}
	storage := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		storageRequests.Add(1)
		if r.Method != http.MethodGet || !strings.HasPrefix(r.URL.Path, "/test-bucket/") ||
			!strings.HasSuffix(r.URL.Path, repositoryOwnershipMarkerPath) ||
			r.Header.Get("X-Amz-Security-Token") != "test-session" {
			t.Error("expected a signed ownership read using the redeemed S3 identity")
		}
		if !acceptStorageRequests.Load() {
			w.Header().Set("Content-Type", "application/xml")
			w.WriteHeader(http.StatusForbidden)
			_, _ = fmt.Fprint(w, `<Error><Code>RequestTimeTooSkewed</Code><Message>Request time rejected</Message></Error>`)
			return
		}
		_ = json.NewEncoder(w).Encode(marker)
	}))
	defer storage.Close()

	root := t.TempDir()
	bin := filepath.Join(root, "kopia")
	if err := os.WriteFile(bin, []byte("#!/bin/sh\necho --credentials-file\nexit 0\n"), 0700); err != nil {
		t.Fatal(err)
	}
	e := New(staticConfigProvider{cfg: &model.AgentConfig{
		DataDir: filepath.Join(root, "data"), KopiaPath: bin, APIBaseURL: controller.URL,
		NodeID: "42", NodeToken: "test-node", OrgKey: "test-org",
	}})
	validate := func(taskID string) Result {
		return e.Run(context.Background(), Command{
			ID: taskID, Kind: "repo.status", Payload: map[string]any{
				"probe": "backup_target_validation", "health_only": true,
				"repository": map[string]any{
					"id": 42, "type": "s3", "bucket": "test-bucket", "endpoint": storage.URL,
					"ownership": marker, "kopia_password": "test-password",
					"credential_mode": "repository_temporary_identity_v1",
					"credential_lease": map[string]any{
						"path": testRepositoryLeasePath, "token": "test-grant-" + taskID,
						"expires_at": time.Now().Add(time.Duration(controllerOffset.Load())*time.Second + 30*time.Minute).Format(time.RFC3339Nano),
					},
				},
			},
		}, nil)
	}
	first := validate("first")
	if first.Status != "failed" || first.Result["error_code"] != s3RequestTimeRejectedCode ||
		first.Result["clock_offset_seconds"] != nil || storageRequests.Load() == 0 {
		t.Fatalf("expected an explicit storage rejection, not a controller skew diagnosis: %s", first.Error)
	}
	if offset, ok := first.Result[clockEstimateField].(int64); !ok || offset < 89 || offset > 93 {
		t.Fatalf("expected a diagnostic estimate of about 91 seconds ahead: %v", first.Result[clockEstimateField])
	}
	acceptStorageRequests.Store(true)
	controllerOffset.Store(0)
	second := validate("retry")
	if second.Status != "success" || second.Result["ownership_verified"] != true || redemptions.Load() != 2 {
		t.Fatalf("expected retry to redeem a fresh grant and validate the same repository: %s", second.Error)
	}
	// If the provider accepts the request, the Agent must not stop at the old
	// lifetime check when its wall clock is 91 seconds behind the controller.
	controllerOffset.Store(91)
	before := storageRequests.Load()
	slow := validate("slow-agent")
	if slow.Status != "success" || slow.Result["ownership_verified"] != true || storageRequests.Load() <= before {
		t.Fatalf("slow Agent did not reach and validate against storage: %s", slow.Error)
	}

	// The dispatched lease appears locally expired when the Agent is an hour
	// ahead. Allow controller redemption for diagnosis, but no S3 access.
	controllerOffset.Store(-3600)
	before = storageRequests.Load()
	redeemedBefore := redemptions.Load()
	fast := validate("one-hour-fast")
	if fast.Status != "failed" || fast.Result["error_code"] != "REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE" ||
		fast.Result["clock_offset_seconds"] != nil || storageRequests.Load() != before || redemptions.Load() != redeemedBefore+1 {
		t.Fatalf("expected a pre-S3 lifetime failure after redemption: %s (%#v)", fast.Error, fast.Result)
	}
	if offset, ok := fast.Result[clockEstimateField].(int64); !ok || offset < 3598 || offset > 3602 {
		t.Fatalf("expected a diagnostic estimate near one hour ahead: %v", fast.Result[clockEstimateField])
	}

	// A controller-denied or actually expired grant must not expose an offset
	// or reach S3, even when the local startup deadline was not applied.
	denyRedemption.Store(true)
	denied := validate("one-hour-fast-denied")
	if denied.Status != "failed" || denied.Result["error_code"] != "REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED" ||
		denied.Result[clockEstimateField] != nil || storageRequests.Load() != before || redemptions.Load() != redeemedBefore+2 {
		t.Fatalf("controller denial did not stop validation: %s (%#v)", denied.Error, denied.Result)
	}
	denyRedemption.Store(false)
	controllerOffset.Store(0)
	if synced := validate("one-hour-fast-corrected"); synced.Status != "success" {
		t.Fatalf("expected validation to work after synchronizing: %s", synced.Error)
	}
}

func TestRepositoryLeaseDoesNotDropVerifiedHTTPSTimeDuringProbe(t *testing.T) {
	t.Setenv("HFL_INSECURE_TLS", "0")
	t.Setenv(repositoryTimeKeyFileEnv, "")
	var requests atomic.Int32
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		now := time.Now().UTC()
		payload := map[string]any{
			"access_key_id": "test-access", "secret_access_key": "test-secret", "session_token": "test-session",
			"expires_at": now.Add(15 * time.Minute), "lease_expires_at": now.Add(30 * time.Minute),
		}
		if requests.Add(1) == 1 {
			payload["server_time"] = now
		}
		_ = json.NewEncoder(w).Encode(payload)
	}))
	defer server.Close()
	e := New(staticConfigProvider{cfg: &model.AgentConfig{
		DataDir: t.TempDir(), APIBaseURL: server.URL, NodeID: "42", NodeToken: "test-node", OrgKey: "test-org",
	}})
	timing := defaultRepositoryLeaseTiming(20 * time.Millisecond)
	timing.transport = server.Client().Transport
	ctx, cleanup, err := e.startRepositoryCredentialLeaseWithTiming(context.Background(), &repositoryCredentialLease{
		Path: testRepositoryLeasePath, Token: "test-grant", managedTargetValidation: true,
	}, timing)
	if err != nil {
		t.Fatal(err)
	}
	defer cleanup()
	select {
	case <-ctx.Done():
		if !errors.Is(context.Cause(ctx), errRepositoryTimeReference) {
			t.Fatalf("unexpected cancellation: %v", context.Cause(ctx))
		}
	case <-time.After(3 * time.Second):
		t.Fatal("probe kept running after losing the trusted time source")
	}
}
