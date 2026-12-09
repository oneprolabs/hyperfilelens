package engine

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"hyperfilelens/agent/internal/model"
)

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
	if !errors.Is(err, errRepositoryTimeReference) {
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
		name                                 string
		offset                               time.Duration
		withServerTime, verifyTLS, usePolicy bool
		wantCode                             string
		wantLegacyFailure                    bool
	}{
		{"verified slow Agent", -90 * time.Second, true, true, true, "", false},
		{"verified fast Agent", 90 * time.Second, true, true, true, "", false},
		{"verified beyond threshold", -130 * time.Second, true, true, true, "AGENT_CLOCK_SKEW", false},
		{"old control plane", -90 * time.Second, false, true, true, "", true},
		{"unverified control plane", -90 * time.Second, true, false, true, "", true},
		{"other commands use old policy", -90 * time.Second, true, true, false, "", true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv("HFL_INSECURE_TLS", "0")
			handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				serverNow := time.Now().UTC()
				payload := map[string]any{
					"access_key_id": "test-access", "secret_access_key": "test-secret", "session_token": "test-session",
					"expires_at": serverNow.Add(15 * time.Minute), "lease_expires_at": serverNow.Add(30 * time.Minute),
				}
				if tc.withServerTime {
					payload["server_time"] = serverNow
				}
				_ = json.NewEncoder(w).Encode(payload)
			})
			var server *httptest.Server
			if tc.verifyTLS {
				server = httptest.NewTLSServer(handler)
			} else {
				server = httptest.NewServer(handler)
			}
			defer server.Close()
			engine := New(staticConfigProvider{cfg: &model.AgentConfig{
				DataDir: t.TempDir(), APIBaseURL: server.URL, NodeID: "42", NodeToken: "test-node", OrgKey: "test-org",
			}})
			timing := defaultRepositoryLeaseTiming(time.Hour)
			timing.transport = server.Client().Transport
			timing.now = func() time.Time { return time.Now().Add(tc.offset) }
			ctx, cleanup, err := engine.startRepositoryCredentialLeaseWithTiming(context.Background(), &repositoryCredentialLease{
				Path: testRepositoryLeasePath, Token: "test-grant", checkControlClock: tc.usePolicy,
			}, timing)
			if tc.wantLegacyFailure {
				if err == nil || !strings.Contains(err.Error(), "temporary storage credentials expired or incomplete") {
					t.Fatalf("expected legacy failure, got %v", err)
				}
				return
			}
			if tc.wantCode != "" {
				if err == nil || repositoryCredentialFailure(err, nil).Result["error_code"] != tc.wantCode {
					t.Fatalf("expected %s, got %v", tc.wantCode, err)
				}
				return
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
			if left := identity.ExpiresAt.Sub(timing.now()); left < 14*time.Minute || left > 15*time.Minute || strings.Contains(string(file), "server_time") {
				t.Fatalf("unexpected task-local credential lifetime %s", left)
			}
		})
	}
}
