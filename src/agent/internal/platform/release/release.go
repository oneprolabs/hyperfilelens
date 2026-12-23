package release

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"runtime"
	"strconv"
	"strings"
	"time"

	"hyperfilelens/agent/internal/model"
	"hyperfilelens/agent/internal/platform/hostinfo"
	"hyperfilelens/agent/internal/platform/tlsclient"
)

const (
	releaseRequestTimeout   = 45 * time.Second
	releaseResponseLimit    = 64 * 1024
	releaseMaxAttempts      = 5
	releaseRetryDelay       = 5 * time.Second
	preflightMaxAttempts    = 3
	preflightRetryDelay     = 2 * time.Second
	preflightMaxWait        = 8 * time.Second
	preflightAttemptTimeout = 8 * time.Second
	preflightTimeout        = 30 * time.Second
	releaseErrorBodyLimit   = 2 * 1024
)

// ReleaseHTTPError retains a status and retry hint, never a response body or signed URL.
type ReleaseHTTPError struct {
	StatusCode int
	Status     string
	RetryAfter time.Duration
	Detail     string
}

func (err *ReleaseHTTPError) Error() string {
	message := "release API HTTP " + err.Status
	if err.Detail != "" {
		message += ": " + err.Detail
	}
	return message
}

// RetryHook is called immediately before a release API retry starts.
type RetryHook func(attempt, maxAttempts int, err error)

// Artifact describes the package selected for this host and role.
type Artifact struct {
	DownloadURL   string
	Version       string
	DownloadSize  uint64
	RequiredSpace uint64
}

// FetchDownloadURL resolves a signed agent package URL from the enrollment release API.
func FetchDownloadURL(ctx context.Context, cfg *model.AgentConfig) (downloadURL, version string, err error) {
	artifact, err := FetchArtifact(ctx, cfg)
	return artifact.DownloadURL, artifact.Version, err
}

// FetchArtifact returns signed download and capacity metadata for preflight.
func FetchArtifact(ctx context.Context, cfg *model.AgentConfig) (Artifact, error) {
	return fetchArtifactOnce(ctx, cfg)
}

// FetchArtifactWithRetry resolves release metadata for preflight, retrying
// only transient control-plane failures a bounded number of times.
func FetchArtifactWithRetry(
	ctx context.Context,
	cfg *model.AgentConfig,
	onRetry RetryHook,
) (Artifact, error) {
	preflightCtx, cancel := context.WithTimeout(ctx, preflightTimeout)
	defer cancel()
	return fetchArtifactWithAttemptTimeout(
		preflightCtx,
		cfg,
		onRetry,
		preflightMaxAttempts,
		preflightRetryDelay,
		preflightMaxWait,
		preflightAttemptTimeout,
	)
}

// FetchDownloadURLWithRetry resolves a release URL, retrying transient console errors.
func FetchDownloadURLWithRetry(ctx context.Context, cfg *model.AgentConfig, onRetry RetryHook) (downloadURL, version string, err error) {
	artifact, err := fetchArtifactWithRetry(
		ctx,
		cfg,
		onRetry,
		releaseMaxAttempts,
		releaseRetryDelay,
		0,
	)
	if err != nil {
		return "", "", err
	}
	return artifact.DownloadURL, artifact.Version, nil
}

func fetchArtifactWithRetry(
	ctx context.Context,
	cfg *model.AgentConfig,
	onRetry RetryHook,
	maxAttempts int,
	retryDelay time.Duration,
	maxRetryWait time.Duration,
) (Artifact, error) {
	return fetchArtifactWithAttemptTimeout(
		ctx,
		cfg,
		onRetry,
		maxAttempts,
		retryDelay,
		maxRetryWait,
		0,
	)
}

func fetchArtifactWithAttemptTimeout(
	ctx context.Context,
	cfg *model.AgentConfig,
	onRetry RetryHook,
	maxAttempts int,
	retryDelay time.Duration,
	maxRetryWait time.Duration,
	attemptTimeout time.Duration,
) (Artifact, error) {
	var lastErr error
	for attempt := 1; attempt <= maxAttempts; attempt++ {
		attemptCtx := ctx
		cancel := func() {}
		if attemptTimeout > 0 {
			attemptCtx, cancel = context.WithTimeout(ctx, attemptTimeout)
		}
		artifact, err := fetchArtifactOnce(attemptCtx, cfg)
		cancel()
		if err == nil {
			return artifact, nil
		}
		lastErr = err
		if attempt >= maxAttempts || !IsRetryableReleaseError(err) {
			return Artifact{}, err
		}
		delay := retryDelay
		if maxRetryWait > 0 {
			delay = preflightRetryWait(err, retryDelay, maxRetryWait)
		}
		if !retryDelayFits(ctx, delay, attemptTimeout) {
			return Artifact{}, err
		}
		select {
		case <-ctx.Done():
			if errors.Is(ctx.Err(), context.Canceled) {
				return Artifact{}, ctx.Err()
			}
			return Artifact{}, lastErr
		case <-time.After(delay):
		}
		if onRetry != nil {
			onRetry(attempt, maxAttempts, err)
		}
	}
	return Artifact{}, lastErr
}

func retryDelayFits(ctx context.Context, delay, attemptTimeout time.Duration) bool {
	deadline, ok := ctx.Deadline()
	if !ok {
		return true
	}
	required := delay
	if attemptTimeout > 0 {
		required += attemptTimeout
	}
	return time.Until(deadline) >= required
}

func preflightRetryWait(err error, fallback, maxWait time.Duration) time.Duration {
	var httpErr *ReleaseHTTPError
	if errors.As(err, &httpErr) && httpErr.RetryAfter > 0 {
		return min(httpErr.RetryAfter, maxWait)
	}
	return fallback
}

func releaseRetryAfter(value string) time.Duration {
	seconds, err := strconv.ParseInt(strings.TrimSpace(value), 10, 64)
	if err == nil && seconds > 0 {
		return time.Duration(min(seconds, int64(preflightMaxWait/time.Second))) * time.Second
	}
	if retryAt, err := http.ParseTime(value); err == nil {
		return min(max(time.Until(retryAt), 0), preflightMaxWait)
	}
	return 0
}

func fetchArtifactOnce(ctx context.Context, cfg *model.AgentConfig) (Artifact, error) {
	base := strings.TrimRight(strings.TrimSpace(cfg.APIBaseURL), "/")
	if base == "" {
		return Artifact{}, fmt.Errorf("HFL_API_BASE not configured")
	}
	if strings.TrimSpace(cfg.OrgKey) == "" || strings.TrimSpace(cfg.NodeToken) == "" {
		return Artifact{}, fmt.Errorf("HFL_ORG_KEY and HFL_NODE_TOKEN required for artifact download")
	}
	platform := runtime.GOOS
	arch := "amd64"
	if runtime.GOARCH == "arm64" {
		arch = "arm64"
	}
	osVersion := ""
	if platform == "linux" {
		osVersion = strings.TrimSpace(hostinfo.Collect(ctx).OSVersion)
	}
	q := releaseQueryValues(cfg, platform, arch, base, osVersion)
	reqURL := base + "/api/v1/node/enrollment/agent/release?" + q.Encode()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, reqURL, nil)
	if err != nil {
		return Artifact{}, errors.New("release API request is invalid")
	}
	client := &http.Client{Timeout: releaseRequestTimeout}
	if tlsclient.InsecureTLSEnabled() {
		client.Transport = tlsclient.Transport()
	}
	resp, err := client.Do(req)
	if err != nil {
		return Artifact{}, fmt.Errorf(
			"release API request failed: %w",
			sanitizeReleaseRequestError(err),
		)
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		// Only fixed, known API errors may augment a status. Never surface
		// upstream HTML, tracebacks, or arbitrary JSON in installation logs.
		return Artifact{}, &ReleaseHTTPError{
			StatusCode: resp.StatusCode,
			Status:     fmt.Sprintf("%d %s", resp.StatusCode, http.StatusText(resp.StatusCode)),
			RetryAfter: releaseRetryAfter(resp.Header.Get("Retry-After")),
			Detail:     trustedReleaseDetail(resp),
		}
	}
	body, readErr := io.ReadAll(io.LimitReader(resp.Body, releaseResponseLimit+1))
	if readErr != nil {
		return Artifact{}, fmt.Errorf("release API response read failed: %w", readErr)
	}
	if len(body) > releaseResponseLimit {
		return Artifact{}, fmt.Errorf(
			"release API response exceeds %d bytes",
			releaseResponseLimit,
		)
	}
	var parsed map[string]any
	if err := json.Unmarshal(body, &parsed); err != nil {
		return Artifact{}, err
	}
	data := parsed
	if nested, ok := parsed["data"].(map[string]any); ok {
		data = nested
	}
	dl, _ := data["download_url"].(string)
	ver, _ := data["version"].(string)
	if dl == "" {
		return Artifact{}, fmt.Errorf("release API missing download_url")
	}
	return Artifact{
		DownloadURL:   dl,
		Version:       ver,
		DownloadSize:  uint64Number(data["download_size"]),
		RequiredSpace: uint64Number(data["required_space"]),
	}, nil
}

func trustedReleaseDetail(resp *http.Response) string {
	switch resp.StatusCode {
	case http.StatusBadRequest, http.StatusUnauthorized, http.StatusForbidden,
		http.StatusNotFound, http.StatusConflict, http.StatusServiceUnavailable:
	default:
		return ""
	}
	if !strings.Contains(strings.ToLower(resp.Header.Get("Content-Type")), "application/json") {
		return ""
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, releaseErrorBodyLimit+1))
	if err != nil || len(body) > releaseErrorBodyLimit {
		return ""
	}
	var payload struct {
		Error string `json:"error"`
	}
	if json.Unmarshal(body, &payload) != nil {
		return ""
	}
	switch resp.StatusCode {
	case http.StatusBadRequest:
		switch payload.Error {
		case "invalid platform",
			"invalid arch",
			"gateway/proxy supports Ubuntu 20.04, 22.04, or 24.04",
			"org/role/token required":
			return payload.Error
		}
	case http.StatusUnauthorized:
		if payload.Error == "invalid enrollment token" {
			return payload.Error
		}
	case http.StatusNotFound:
		if payload.Error == "organization not found" {
			return payload.Error
		}
	case http.StatusConflict:
		if payload.Error == "platform does not match enrollment token" {
			return payload.Error
		}
	case http.StatusServiceUnavailable:
		if payload.Error == "agent release artifact is unavailable" {
			return payload.Error
		}
	}
	return ""
}

func sanitizeReleaseRequestError(err error) error {
	var urlErr *url.Error
	if errors.As(err, &urlErr) && urlErr.Err != nil {
		return urlErr.Err
	}
	return err
}

func uint64Number(value any) uint64 {
	switch number := value.(type) {
	case float64:
		if number > 0 {
			return uint64(number)
		}
	case json.Number:
		parsed, _ := number.Int64()
		if parsed > 0 {
			return uint64(parsed)
		}
	}
	return 0
}

func releaseQueryValues(
	cfg *model.AgentConfig,
	platform string,
	arch string,
	apiBase string,
	osVersion string,
) url.Values {
	q := url.Values{
		"org":      {cfg.OrgKey},
		"role":     {string(cfg.Role)},
		"token":    {cfg.NodeToken},
		"platform": {platform},
		"arch":     {arch},
		"api_base": {apiBase},
	}
	if platform == "linux" && strings.TrimSpace(osVersion) != "" {
		q.Set("os_version", strings.TrimSpace(osVersion))
	}
	return q
}

// IsRetryableReleaseError reports whether FetchDownloadURLWithRetry should try again.
func IsRetryableReleaseError(err error) bool {
	if err == nil {
		return false
	}
	var httpErr *ReleaseHTTPError
	if errors.As(err, &httpErr) {
		switch httpErr.StatusCode {
		case http.StatusTooManyRequests,
			http.StatusInternalServerError,
			http.StatusBadGateway,
			http.StatusServiceUnavailable,
			http.StatusGatewayTimeout:
			return true
		default:
			return false
		}
	}
	if errors.Is(err, context.DeadlineExceeded) {
		return true
	}
	var netErr net.Error
	if errors.As(err, &netErr) && netErr.Timeout() {
		return true
	}
	msg := strings.ToLower(err.Error())
	switch {
	case strings.Contains(msg, "500 internal server error"),
		strings.Contains(msg, "502 bad gateway"),
		strings.Contains(msg, "503 service unavailable"),
		strings.Contains(msg, "504 gateway timeout"),
		strings.Contains(msg, "504 gateway time-out"),
		strings.Contains(msg, "429 too many requests"),
		strings.Contains(msg, "connection reset"),
		strings.Contains(msg, "connection refused"),
		strings.Contains(msg, "i/o timeout"),
		strings.Contains(msg, "context deadline exceeded"):
		return true
	default:
		return false
	}
}
