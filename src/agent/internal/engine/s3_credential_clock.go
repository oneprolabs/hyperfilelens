package engine

import (
	"encoding/json"
	"errors"
	"math"
	"time"

	"github.com/aws/smithy-go"
)

const (
	managedTargetClockLimit   = 120 * time.Second
	s3RequestTimeRejectedCode = "S3_REQUEST_TIME_REJECTED"
)

func isManagedBackupTargetProbe(spec repositorySpec, p Payload) bool {
	return spec.CredentialLease != nil && spec.Type == "s3" && stringValue(p.Extra["probe"]) == "backup_target_validation"
}

func isS3RequestTimeRejection(err error) bool {
	var apiError smithy.APIError
	return errors.As(err, &apiError) && apiError.ErrorCode() == "RequestTimeTooSkewed"
}

var (
	errRepositoryTimeReference        = errors.New("could not verify control-plane time for storage credentials")
	errRepositoryClockUncertain       = errors.New("network delay overlaps the execution Agent clock limit")
	errRepositoryIdentityExpired      = errors.New("temporary storage credentials have expired")
	errRepositoryLeaseExpired         = errors.New("storage execution lease has expired")
	errRepositoryLifetimeInsufficient = errors.New("temporary storage credentials or execution lease are too close to expiry")
	errRepositoryIdentityInvalid      = errors.New("temporary storage credential response has missing fields or an invalid lifetime")
)

type repositoryClockSkewError struct{ minimumOffset time.Duration }

func (repositoryClockSkewError) Error() string {
	return "execution Agent system time differs too much from the control plane"
}

const (
	maxRepositoryCredentialLifetime = 960 * time.Second
	maxRepositoryLeaseLifetime      = 31 * time.Minute
	// The controller issues a 15-minute identity and a 30-minute lease. In
	// single-node mode, bound their apparent lifetimes on the Agent clock.
	maxSingleNodeCredentialLifetime = 15*time.Minute + managedTargetClockLimit
	maxSingleNodeLeaseLifetime      = 30*time.Minute + managedTargetClockLimit
	maxClockEstimateRoundTrip       = 4 * time.Second
	minClockEstimateOffset          = 5 * time.Second
	maxClockEstimateOffset          = 24 * time.Hour
	maxClockEstimateAge             = 30 * time.Second
	clockEstimateField              = "clock_offset_estimate_seconds"
)

type managedTargetClockEstimateKey struct{}

type managedTargetClockEstimate struct {
	seconds int64
	at      time.Time
}

type repositoryLifetimeDiagnostic struct {
	error
	estimate managedTargetClockEstimate
}

func (e repositoryLifetimeDiagnostic) Unwrap() error { return e.error }

// Keep a bound on the sample that also detects a wall-clock adjustment during it.
func repositoryTimeSampleElapsed(sent, received time.Time) (time.Duration, bool) {
	elapsed := received.Sub(sent)
	wallElapsed := received.Round(0).Sub(sent.Round(0))
	ok := elapsed >= 0 && wallElapsed >= 0 && wallElapsed-elapsed <= 100*time.Millisecond && elapsed-wallElapsed <= 100*time.Millisecond
	return max(elapsed, wallElapsed), ok
}

func managedTargetUsableLifetime(identity temporaryS3Identity, serverTime time.Time, uncertainty, safetyMargin time.Duration) (time.Duration, error) {
	if identity.AccessKeyID == "" || identity.SecretAccessKey == "" || identity.SessionToken == "" ||
		identity.ExpiresAt.IsZero() || identity.LeaseExpiresAt.IsZero() {
		return 0, errRepositoryIdentityInvalid
	}
	if !identity.ExpiresAt.After(serverTime) {
		return 0, errRepositoryIdentityExpired
	}
	if !identity.LeaseExpiresAt.After(serverTime) {
		return 0, errRepositoryLeaseExpired
	}
	if identity.ExpiresAt.After(serverTime.Add(maxRepositoryCredentialLifetime)) || identity.LeaseExpiresAt.After(serverTime.Add(maxRepositoryLeaseLifetime)) {
		return 0, errRepositoryIdentityInvalid
	}
	controlNowUpper := serverTime.Add(uncertainty)
	usableFor := min(identity.ExpiresAt.Sub(controlNowUpper), identity.LeaseExpiresAt.Sub(controlNowUpper))
	if usableFor <= safetyMargin || !identity.ExpiresAt.After(controlNowUpper.Add(time.Minute)) {
		return 0, errRepositoryLifetimeInsufficient
	}
	return usableFor, nil
}

// A single-node response may be unauthenticated at the transport layer. This
// estimate is diagnostic only: never use it for grant checks or to block S3.
func estimateManagedTargetClock(identity temporaryS3Identity, rawServerTime json.RawMessage, sent, received time.Time, safetyMargin time.Duration) managedTargetClockEstimate {
	var serverTime time.Time
	if json.Unmarshal(rawServerTime, &serverTime) != nil || serverTime.IsZero() {
		return managedTargetClockEstimate{}
	}
	elapsed, ok := repositoryTimeSampleElapsed(sent, received)
	if !ok || elapsed > maxClockEstimateRoundTrip {
		return managedTargetClockEstimate{}
	}
	upper := received.Sub(serverTime)
	// Bound before subtracting to avoid duration overflow for malformed times.
	if upper < -maxClockEstimateOffset || upper > maxClockEstimateOffset {
		return managedTargetClockEstimate{}
	}
	lower := upper - elapsed
	if lower < -maxClockEstimateOffset || lower < minClockEstimateOffset && upper > -minClockEstimateOffset {
		return managedTargetClockEstimate{}
	}
	// Only report a plausible clock discrepancy, not a malformed or expired
	// response even on the time claimed by the server. This is not authorization.
	if _, err := managedTargetUsableLifetime(identity, serverTime, elapsed, safetyMargin); err != nil {
		return managedTargetClockEstimate{}
	}
	return managedTargetClockEstimate{seconds: int64(math.Round((upper - elapsed/2).Seconds())), at: received}
}

// A timestamp created during the request must fall between send and receive.
// Use the entire possible offset interval, not an assumed symmetric RTT. For
// expiry use the latest possible control-plane time at receipt.
func validateManagedTargetIdentity(
	identity temporaryS3Identity, rawServerTime json.RawMessage,
	sent, received time.Time, safetyMargin time.Duration,
) (temporaryS3Identity, time.Time, error) {
	var serverTime time.Time
	if json.Unmarshal(rawServerTime, &serverTime) != nil || serverTime.IsZero() {
		return identity, time.Time{}, errRepositoryTimeReference
	}
	uncertainty, ok := repositoryTimeSampleElapsed(sent, received)
	if !ok {
		return identity, time.Time{}, errRepositoryTimeReference
	}
	usableFor, err := managedTargetUsableLifetime(identity, serverTime, uncertainty, safetyMargin)
	if err != nil {
		return identity, time.Time{}, err
	}

	lowerOffset := received.Round(0).Add(-uncertainty).Sub(serverTime)
	upperOffset := received.Sub(serverTime)
	if lowerOffset >= managedTargetClockLimit {
		return identity, time.Time{}, repositoryClockSkewError{minimumOffset: lowerOffset}
	}
	if upperOffset <= -managedTargetClockLimit {
		return identity, time.Time{}, repositoryClockSkewError{minimumOffset: upperOffset}
	}
	if lowerOffset <= -managedTargetClockLimit || upperOffset >= managedTargetClockLimit {
		return identity, time.Time{}, errRepositoryClockUncertain
	}

	// Existing Kopia and SDK readers expect a task-local wall-clock expiration.
	// Translate only the already verified remaining lifetime, never the upstream
	// grant. The Agent owns the earlier monotonic safety cutoff and removes the
	// file/cancels the process, even if the local wall clock moves afterwards.
	localExpiry := received.Add(usableFor)
	identity.ExpiresAt = localExpiry
	identity.LeaseExpiresAt = time.Time{}
	return identity, localExpiry.Add(-safetyMargin), nil
}
