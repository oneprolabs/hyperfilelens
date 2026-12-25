package engine

import (
	"context"
	"crypto/ed25519"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/rand/v2"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"

	"hyperfilelens/agent/internal/infra/kopialayout"
	"hyperfilelens/agent/internal/platform/tlsclient"
)

type s3CredentialFileContextKey struct{}

type temporaryS3Identity struct {
	AccessKeyID     string    `json:"access_key_id"`
	SecretAccessKey string    `json:"secret_access_key"`
	SessionToken    string    `json:"session_token"`
	ExpiresAt       time.Time `json:"expires_at"`
	LeaseExpiresAt  time.Time `json:"lease_expires_at,omitempty"`
}

type repositoryCredentialLease struct {
	Path                    string
	Token                   string
	ExpiresAt               time.Time
	managedTargetValidation bool
}

var repositoryCredentialLeasePath = regexp.MustCompile(`^/api/v1/subscription/managed-storage/leases/[a-f0-9-]{36}/$`)

func parseRepositoryCredentialLease(raw any) (*repositoryCredentialLease, error) {
	if raw == nil {
		return nil, nil
	}
	values, ok := raw.(map[string]any)
	if !ok {
		return nil, fmt.Errorf("invalid repository credential lease")
	}
	lease := &repositoryCredentialLease{
		Path: stringValue(values["path"]), Token: stringValue(values["token"]),
	}
	expiry, err := time.Parse(time.RFC3339Nano, stringValue(values["expires_at"]))
	lease.ExpiresAt = expiry
	if !repositoryCredentialLeasePath.MatchString(lease.Path) || lease.Token == "" || err != nil {
		return nil, fmt.Errorf("invalid repository credential lease")
	}
	return lease, nil
}

var (
	errRepositoryCredentialAuthorization = errors.New("temporary storage credential authorization failed")
	errRepositoryLifetimeOutOfRange      = errors.New("storage credential or execution lease lifetime is outside the expected range using the execution Agent clock")
	errRepositoryCredentialRefresh       = errors.New("temporary storage credential refresh failed before the safety deadline")
	errRepositoryUserStorageLimit        = errors.New("the repository owner's backup storage limit has been reached; review Resource Usage or contact your administrator")
	errRepositoryPersonalStorageLimit    = errors.New("the personal backup storage limit has been reached")
)

const (
	repositoryUserStorageLimitCode     = "USER_BACKUP_STORAGE_LIMIT_REACHED"
	repositoryPersonalStorageLimitCode = "SUBSCRIPTION.QUOTA_EXCEEDED"
)

type repositoryPersonalStorageLimit struct {
	meta map[string]any
}

func (e repositoryPersonalStorageLimit) Error() string {
	return errRepositoryPersonalStorageLimit.Error()
}

func (e repositoryPersonalStorageLimit) Unwrap() error {
	return errRepositoryPersonalStorageLimit
}

func quotaMetaInt64(value any) (int64, bool) {
	switch typed := value.(type) {
	case float64:
		asInt := int64(typed)
		if typed < 0 || float64(asInt) != typed {
			return 0, false
		}
		return asInt, true
	case json.Number:
		parsed, err := typed.Int64()
		if err != nil || parsed < 0 {
			return 0, false
		}
		return parsed, true
	default:
		return 0, false
	}
}

func personalStorageQuotaMeta(raw json.RawMessage) map[string]any {
	meta := map[string]any{
		"scope":      "personal_subscription",
		"quota_type": "max_storage_bytes",
	}
	var values map[string]any
	if len(raw) == 0 || json.Unmarshal(raw, &values) != nil {
		return meta
	}
	for _, key := range []string{"used", "limit", "user_id"} {
		if number, ok := quotaMetaInt64(values[key]); ok {
			meta[key] = number
		}
	}
	if upgrade, ok := values["upgrade_available"].(bool); ok {
		meta["upgrade_available"] = upgrade
	}
	return meta
}

// Only recognize the exact control-plane quota contract. Never return remote
// titles, diagnostics, or response bodies in task results or logs.
func repositoryCredentialDenial(body io.Reader) error {
	type problem struct {
		Code string          `json:"code"`
		Meta json.RawMessage `json:"meta"`
	}
	var envelope struct {
		Data problem `json:"data"`
	}
	decoder := json.NewDecoder(io.LimitReader(body, 65537))
	if decoder.Decode(&envelope) != nil || decoder.Decode(new(any)) != io.EOF ||
		envelope.Data.Code != "SUBSCRIPTION.QUOTA_EXCEEDED" {
		return credentialRefreshError{}
	}
	var meta struct {
		Scope     string `json:"scope"`
		QuotaType string `json:"quota_type"`
	}
	if len(envelope.Data.Meta) == 0 || json.Unmarshal(envelope.Data.Meta, &meta) != nil ||
		meta.QuotaType != "max_storage_bytes" {
		return credentialRefreshError{}
	}
	switch meta.Scope {
	case "organization_user":
		return errRepositoryUserStorageLimit
	case "personal_subscription":
		return repositoryPersonalStorageLimit{meta: personalStorageQuotaMeta(envelope.Data.Meta)}
	default:
		return credentialRefreshError{}
	}
}

func repositoryCredentialErrorCode(err error) string {
	var skew repositoryClockSkewError
	switch {
	case errors.As(err, &skew):
		return "AGENT_CLOCK_SKEW"
	case errors.Is(err, errRepositoryTimeReference), errors.Is(err, errRepositoryClockUncertain):
		return "AGENT_TIME_REFERENCE_UNVERIFIED"
	case errors.Is(err, errRepositoryIdentityExpired):
		return "REPOSITORY_CREDENTIAL_EXPIRED"
	case errors.Is(err, errRepositoryLeaseExpired):
		return "REPOSITORY_EXECUTION_LEASE_EXPIRED"
	case errors.Is(err, errRepositoryLifetimeInsufficient):
		return "REPOSITORY_CREDENTIAL_EXPIRING"
	case errors.Is(err, errRepositoryLifetimeOutOfRange):
		return "REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE"
	case errors.Is(err, errRepositoryIdentityInvalid):
		return "REPOSITORY_CREDENTIAL_INVALID"
	case errors.Is(err, errRepositoryUserStorageLimit):
		return repositoryUserStorageLimitCode
	case errors.Is(err, errRepositoryPersonalStorageLimit):
		return repositoryPersonalStorageLimitCode
	default:
		return ""
	}
}

func managedTargetCredentialErrorCode(err error) string {
	var denied credentialRefreshError
	if errors.Is(err, errRepositoryCredentialAuthorization) || errors.As(err, &denied) && !denied.retryable {
		return "REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED"
	}
	return repositoryCredentialErrorCode(err)
}

func repositoryCredentialFailure(err error, result map[string]any) Result {
	return repositoryCredentialFailureWithCode(err, result, repositoryCredentialErrorCode(err))
}

func repositoryCredentialFailureWithCode(err error, result map[string]any, code string) Result {
	if code != "" {
		if result == nil {
			result = make(map[string]any)
		}
		result["error_code"] = code
		var skew repositoryClockSkewError
		if errors.As(err, &skew) {
			result["clock_offset_seconds"] = int64(skew.minimumOffset / time.Second)
			result["clock_limit_seconds"] = int64(managedTargetClockLimit / time.Second)
		}
		var diagnostic repositoryLifetimeDiagnostic
		if errors.As(err, &diagnostic) {
			result[clockEstimateField] = diagnostic.estimate.seconds
		}
		var personalLimit repositoryPersonalStorageLimit
		if errors.As(err, &personalLimit) && len(personalLimit.meta) > 0 {
			result["error_meta"] = personalLimit.meta
		}
	}
	return Result{Status: "failed", Result: result, Error: err.Error()}
}

type credentialRefreshError struct {
	retryable bool
}

func (e credentialRefreshError) Error() string {
	if e.retryable {
		return "temporary storage credential service is unavailable"
	}
	return errRepositoryCredentialAuthorization.Error()
}

// Internal timings, not user-tunable security switches. Tests can advance the
// clock without waiting days or shortening real cloud credential lifetimes.
type repositoryLeaseTiming struct {
	poll, retryMin, retryMax, safetyMargin, initialWindow time.Duration
	now                                                   func() time.Time
	transport                                             http.RoundTripper
}

func defaultRepositoryLeaseTiming(interval time.Duration) repositoryLeaseTiming {
	return repositoryLeaseTiming{
		poll: interval, retryMin: time.Second, retryMax: 15 * time.Second,
		safetyMargin: time.Minute, initialWindow: 2 * time.Minute, now: time.Now,
	}
}

func (t repositoryLeaseTiming) delay(failures int) time.Duration {
	delay := t.poll
	if failures > 0 {
		delay = t.retryMin
		for i := 1; i < failures && delay < t.retryMax; i++ {
			delay = min(delay*2, t.retryMax)
		}
	}
	return time.Duration(float64(delay) * (0.9 + rand.Float64()*0.2))
}

func waitRepositoryCredentialRetry(ctx context.Context, delay time.Duration) bool {
	timer := time.NewTimer(delay)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-timer.C:
		return true
	}
}

func repositoryCredentialFile(ctx context.Context) string {
	path, _ := ctx.Value(s3CredentialFileContextKey{}).(string)
	return path
}

// startRepositoryCredentialLease owns one task-local file and cancels execution
// if reauthorization/renewal fails. Credentials are never put into a command
// line, progress report, or persisted Kopia configuration.
func (e *Engine) startRepositoryCredentialLease(
	ctx context.Context, lease *repositoryCredentialLease,
) (context.Context, func(), error) {
	return e.startRepositoryCredentialLeaseWithInterval(ctx, lease, 30*time.Second)
}

func (e *Engine) startRepositoryCredentialLeaseWithInterval(
	ctx context.Context, lease *repositoryCredentialLease, interval time.Duration,
) (context.Context, func(), error) {
	return e.startRepositoryCredentialLeaseWithTiming(ctx, lease, defaultRepositoryLeaseTiming(interval))
}

func (e *Engine) startRepositoryCredentialLeaseWithTiming(
	ctx context.Context, lease *repositoryCredentialLease, timing repositoryLeaseTiming,
) (context.Context, func(), error) {
	if lease == nil {
		return ctx, func() {}, nil
	}
	base, err := url.Parse(e.current().APIBaseURL)
	if err != nil || base.Host == "" || base.User != nil || base.RawQuery != "" || base.Fragment != "" {
		return ctx, nil, fmt.Errorf("invalid control-plane URL for credential renewal")
	}
	var proofKeyFile string
	if lease.managedTargetValidation {
		proofKeyFile = os.Getenv(repositoryTimeKeyFileEnv)
	}
	requireProof := proofKeyFile != ""
	insecureTLS := tlsclient.InsecureTLSEnabled()
	mayUseTLSReference := lease.managedTargetValidation && !insecureTLS && base.Scheme == "https"
	singleNodeTiming := lease.managedTargetValidation && insecureTLS && !requireProof && base.Scheme == "https"
	if base.Scheme != "https" {
		if requireProof {
			return ctx, nil, errRepositoryTimeReference
		}
		ip := net.ParseIP(base.Hostname())
		if base.Scheme != "http" || (base.Hostname() != "localhost" && (ip == nil || !ip.IsLoopback())) {
			return ctx, nil, fmt.Errorf("credential renewal requires HTTPS")
		}
	}
	// The signed task contains a relative path only; the destination is always
	// this Agent's configured control plane. Never follow a redirect with secrets.
	base.Path, base.RawPath = lease.Path, ""
	client := &http.Client{
		Timeout: 20 * time.Second,
		CheckRedirect: func(_ *http.Request, _ []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
	if timing.transport != nil {
		client.Transport = timing.transport
	} else if insecureTLS {
		client.Transport = tlsclient.Transport()
	}
	var proofKey ed25519.PublicKey
	taskCtx, cancel := context.WithCancelCause(ctx)
	installationRoot := agentDataDir(e.current())
	root := filepath.Join(kopialayout.RuntimeDir(installationRoot), "storage-identities")
	if err := kopialayout.PreparePrivateRuntimeDir(installationRoot, root); err != nil {
		cancel(nil)
		return ctx, nil, fmt.Errorf("cannot prepare temporary storage credentials")
	}
	dir, err := os.MkdirTemp(root, "lease-")
	if err != nil {
		cancel(nil)
		return ctx, nil, fmt.Errorf("cannot prepare temporary storage credentials")
	}
	path := filepath.Join(dir, "identity.json")
	started := timing.now()
	deadline := started.Add(timing.initialWindow)
	legacyDeadline := deadline
	if !lease.ExpiresAt.IsZero() {
		// Keep the original behavior for legacy responses. This absolute time
		// cannot be applied to a clock-skew-aware startup before redemption.
		legacyDeadline = minTime(deadline, lease.ExpiresAt.Add(-timing.safetyMargin))
	}
	if lease.managedTargetValidation {
		// Capture the existing startup cutoff on the monotonic clock as well.
		legacyDeadline = started.Add(legacyDeadline.Sub(started))
	}
	// For a single-node backup target probe, the controller must get a
	// chance to authorize the redemption on its own clock. An Agent far
	// ahead would otherwise reject the lease before it can get a time sample.
	// This only allows the bounded redemption request, not access to storage.
	if !requireProof && !mayUseTLSReference && !singleNodeTiming {
		deadline = legacyDeadline
	}
	var firstIdentityPublished, usedTrustedTime bool
	var initialClockEstimate managedTargetClockEstimate
	fetchOnce := func() error {
		sent := timing.now()
		remaining := deadline.Sub(sent)
		if remaining <= 0 {
			return errRepositoryCredentialRefresh
		}
		requestCtx, requestCancel := context.WithTimeout(taskCtx, min(remaining, 20*time.Second))
		defer requestCancel()
		req, err := http.NewRequestWithContext(requestCtx, http.MethodPost, base.String(), nil)
		if err != nil {
			return fmt.Errorf("cannot request temporary storage credentials")
		}
		req.Header.Set("Authorization", "Bearer "+lease.Token)
		req.Header.Set("Accept", "application/json")
		var nonce string
		if requireProof {
			var err error
			nonce, err = newRepositoryTimeNonce()
			if err != nil {
				return err
			}
			req.Header.Set(repositoryTimeNonceHeader, nonce)
		}
		// Read current enrollment material on each attempt so credential rotation
		// does not require restarting a multi-day Kopia process.
		cfg := e.current()
		if cfg.NodeID == "" || cfg.NodeToken == "" || cfg.OrgKey == "" {
			return errRepositoryCredentialAuthorization
		}
		req.Header.Set("X-Node-ID", cfg.NodeID)
		req.Header.Set("X-Node-Token", cfg.NodeToken)
		req.Header.Set("X-Org-Key", cfg.OrgKey)
		response, err := client.Do(req)
		if err != nil {
			return credentialRefreshError{retryable: true}
		}
		defer response.Body.Close()
		status := response.StatusCode
		if status != http.StatusOK && !(requireProof && status == http.StatusGone) {
			if requireProof && status == http.StatusServiceUnavailable &&
				response.Header.Get(repositoryTimeProofHeader) == "unavailable" {
				return errRepositoryTimeReference
			}
			if response.StatusCode == http.StatusForbidden {
				return repositoryCredentialDenial(response.Body)
			}
			if lease.managedTargetValidation && status != http.StatusUnauthorized && status != http.StatusTooManyRequests &&
				status != http.StatusRequestTimeout && status < 500 {
				return errRepositoryIdentityInvalid
			}
			// Do not include the response body or authorization in an error.
			return credentialRefreshError{retryable: status == http.StatusRequestTimeout ||
				status == http.StatusTooManyRequests || status >= 500 && status <= 599}
		}
		var payload struct {
			temporaryS3Identity
			ServerTime json.RawMessage `json:"server_time"`
		}
		var now time.Time
		if requireProof {
			const maxLeaseResponse = 65536
			body, err := io.ReadAll(io.LimitReader(response.Body, maxLeaseResponse+1))
			now = timing.now()
			if err != nil {
				return credentialRefreshError{retryable: true}
			}
			if len(body) > maxLeaseResponse {
				return errRepositoryIdentityInvalid
			}
			if len(proofKey) == 0 {
				proofKey, err = loadRepositoryTimeKey(proofKeyFile)
				if err != nil {
					return err
				}
			}
			if !verifyRepositoryTimeProof(proofKey, lease.Path, nonce, response.Header.Get(repositoryTimeProofHeader), status, body) {
				return errRepositoryTimeReference
			}
			if status == http.StatusGone {
				var denial struct {
					Code string `json:"code"`
				}
				if json.Unmarshal(body, &denial) == nil && denial.Code == "REPOSITORY_EXECUTION_LEASE_EXPIRED" {
					return errRepositoryLeaseExpired
				}
				return errRepositoryIdentityInvalid
			}
			if err := json.Unmarshal(body, &payload); err != nil {
				return errRepositoryIdentityInvalid
			}
		} else {
			decoder := json.NewDecoder(io.LimitReader(response.Body, 65537))
			if err := decoder.Decode(&payload); err != nil || decoder.Decode(new(any)) != io.EOF {
				if lease.managedTargetValidation {
					return errRepositoryIdentityInvalid
				}
				return fmt.Errorf("invalid temporary storage credential response")
			}
			now = timing.now()
		}
		// A response that arrived after the previous safety deadline cannot
		// revive an execution which should already have stopped.
		if !now.Before(deadline) {
			return errRepositoryCredentialRefresh
		}
		identity := payload.temporaryS3Identity
		var nextDeadline time.Time
		// Preserve the single-node compatibility mode. An unverified HTTPS
		// peer cannot supply a time reference even if it returns server_time.
		// Once configured, detached verification must always succeed; the
		// legacy path is selected by configuration, not by a missing proof.
		trustedTime := requireProof || mayUseTLSReference && len(payload.ServerTime) != 0 &&
			response.TLS != nil && len(response.TLS.VerifiedChains) != 0
		if trustedTime {
			var err error
			identity, nextDeadline, err = validateManagedTargetIdentity(identity, payload.ServerTime, sent, now, timing.safetyMargin)
			if err != nil {
				return err
			}
		} else {
			if usedTrustedTime {
				return errRepositoryTimeReference
			}
			if !singleNodeTiming && !firstIdentityPublished && !now.Before(legacyDeadline) {
				return errRepositoryCredentialRefresh
			}
			complete := identity.AccessKeyID != "" && identity.SecretAccessKey != "" && identity.SessionToken != "" &&
				!identity.ExpiresAt.IsZero() && !identity.LeaseExpiresAt.IsZero()
			credentialCap, leaseCap := maxRepositoryCredentialLifetime, maxRepositoryLeaseLifetime
			credentialMargin, leaseMargin := time.Minute, timing.safetyMargin
			if singleNodeTiming {
				credentialCap, leaseCap = maxSingleNodeCredentialLifetime, maxSingleNodeLeaseLifetime
				// Allow an apparently long lifetime on a slow local clock, but
				// charge the entire uncertainty against the validity window. Do
				// not shift the expiry or consult the unsigned time estimate.
				credentialMargin += managedTargetClockLimit
				leaseMargin += managedTargetClockLimit
			}
			lifetimeTooShort := !now.Add(credentialMargin).Before(identity.ExpiresAt) || !now.Add(leaseMargin).Before(identity.LeaseExpiresAt)
			lifetimeTooLong := identity.ExpiresAt.After(now.Add(credentialCap)) || identity.LeaseExpiresAt.After(now.Add(leaseCap))
			var estimate managedTargetClockEstimate
			if lease.managedTargetValidation && complete {
				estimate = estimateManagedTargetClock(identity, payload.ServerTime, sent, now, timing.safetyMargin)
			}
			if !complete || lifetimeTooShort || lifetimeTooLong {
				if !lease.managedTargetValidation {
					return fmt.Errorf("temporary storage credentials expired or incomplete")
				}
				if complete && (lifetimeTooLong && !lifetimeTooShort && estimate.seconds < 0 ||
					lifetimeTooShort && !lifetimeTooLong && estimate.seconds > 0) {
					return repositoryLifetimeDiagnostic{error: errRepositoryLifetimeOutOfRange, estimate: estimate}
				}
				if complete && lifetimeTooLong && !lifetimeTooShort {
					return errRepositoryLifetimeOutOfRange
				}
				return errRepositoryIdentityInvalid
			}
			if !firstIdentityPublished {
				initialClockEstimate = estimate
			}
			if singleNodeTiming {
				nextDeadline = minTime(identity.ExpiresAt.Add(-credentialMargin), identity.LeaseExpiresAt.Add(-leaseMargin))
			} else {
				nextDeadline = minTime(identity.ExpiresAt, identity.LeaseExpiresAt).Add(-timing.safetyMargin)
			}
			if lease.managedTargetValidation {
				nextDeadline = now.Add(nextDeadline.Sub(now))
			}
		}
		if err := publishTemporaryS3Identity(installationRoot, path, identity); err != nil {
			return err
		}
		if current := timing.now(); lease.managedTargetValidation && (!current.Before(deadline) || !current.Before(nextDeadline)) {
			return errRepositoryCredentialRefresh
		}
		deadline = nextDeadline
		firstIdentityPublished, usedTrustedTime = true, trustedTime
		return nil
	}
	fetch := func() error {
		err := fetchOnce()
		if errors.Is(err, errRepositoryClockUncertain) && timing.now().Before(deadline) {
			return fetchOnce()
		}
		return err
	}
	// Start-up outages get the same bounded retry treatment, but no workload
	// starts before the first authenticated, complete identity is available.
	for failures := 0; ; {
		err := fetch()
		if err == nil {
			break
		}
		var refreshErr credentialRefreshError
		if !errors.As(err, &refreshErr) || !refreshErr.retryable || !timing.now().Before(deadline) {
			cancel(nil)
			_ = os.RemoveAll(dir)
			return ctx, nil, err
		}
		failures++
		if !waitRepositoryCredentialRetry(taskCtx, min(timing.delay(failures), deadline.Sub(timing.now()))) {
			cancel(nil)
			_ = os.RemoveAll(dir)
			return ctx, nil, taskCtx.Err()
		}
	}
	credentialCtx := context.WithValue(taskCtx, s3CredentialFileContextKey{}, path)
	if initialClockEstimate.seconds != 0 {
		credentialCtx = context.WithValue(credentialCtx, managedTargetClockEstimateKey{}, initialClockEstimate)
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		failures := 0
		for {
			if !waitRepositoryCredentialRetry(taskCtx, min(timing.delay(failures), deadline.Sub(timing.now()))) {
				return
			}
			err := fetch()
			if err == nil {
				failures = 0
				continue
			}
			var refreshErr credentialRefreshError
			if errors.As(err, &refreshErr) && refreshErr.retryable && timing.now().Before(deadline) {
				failures++
				continue
			}
			// Explicit denials and malformed identities fail closed; transient
			// failures are tolerated only while both known grants remain safe.
			_ = os.Remove(path)
			cause := errRepositoryCredentialAuthorization
			if errors.Is(err, errRepositoryCredentialRefresh) || errors.As(err, &refreshErr) && refreshErr.retryable {
				cause = errRepositoryCredentialRefresh
			} else if errors.Is(err, errRepositoryUserStorageLimit) {
				cause = errRepositoryUserStorageLimit
			} else if errors.Is(err, errRepositoryPersonalStorageLimit) {
				cause = err
			}
			if lease.managedTargetValidation && managedTargetCredentialErrorCode(err) != "" {
				cause = err
			}
			cancel(cause)
			return
		}
	}()
	cleanup := func() {
		cancel(nil)
		<-done
		_ = os.RemoveAll(dir)
	}
	return credentialCtx, cleanup, nil
}

func minTime(a, b time.Time) time.Time {
	if a.Before(b) {
		return a
	}
	return b
}

func publishTemporaryS3Identity(root, path string, identity temporaryS3Identity) error {
	data, err := json.Marshal(identity)
	if err != nil {
		return fmt.Errorf("cannot encode temporary storage credentials")
	}
	if err := kopialayout.WritePrivateRuntimeFile(root, path, data); err != nil {
		return fmt.Errorf("cannot publish temporary storage credentials")
	}
	return nil
}

// The cleanup/ownership client also uses the live identity, not a static copy
// taken before a potentially long operation.
type fileS3CredentialsProvider struct{ path string }

func (p fileS3CredentialsProvider) Retrieve(context.Context) (aws.Credentials, error) {
	file, err := os.Open(p.path)
	if err != nil {
		return aws.Credentials{}, fmt.Errorf("temporary storage credentials unavailable")
	}
	defer file.Close()
	var identity temporaryS3Identity
	decoder := json.NewDecoder(io.LimitReader(file, 65537))
	if err := decoder.Decode(&identity); err != nil || decoder.Decode(new(any)) != io.EOF ||
		identity.AccessKeyID == "" || identity.SecretAccessKey == "" || identity.SessionToken == "" ||
		!time.Now().Add(5*time.Second).Before(identity.ExpiresAt) {
		return aws.Credentials{}, fmt.Errorf("temporary storage credentials expired or incomplete")
	}
	return aws.Credentials{
		AccessKeyID: identity.AccessKeyID, SecretAccessKey: identity.SecretAccessKey,
		SessionToken: identity.SessionToken, CanExpire: true, Expires: identity.ExpiresAt,
		Source: "repository-credential-lease",
	}, nil
}
