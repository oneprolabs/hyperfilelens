package engine

import (
	"encoding/json"
	"errors"
	"time"
)

const managedTargetClockLimit = 120 * time.Second

var (
	errRepositoryTimeReference        = errors.New("could not verify control-plane time for storage credentials")
	errRepositoryIdentityExpired      = errors.New("temporary storage credentials have expired")
	errRepositoryLeaseExpired         = errors.New("storage execution lease has expired")
	errRepositoryLifetimeInsufficient = errors.New("temporary storage credentials or execution lease are too close to expiry")
	errRepositoryIdentityInvalid      = errors.New("temporary storage credential response has missing fields or an invalid lifetime")
)

type repositoryClockSkewError struct{ minimumOffset time.Duration }

func (repositoryClockSkewError) Error() string {
	return "execution Agent system time differs too much from the control plane"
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
	elapsed := received.Sub(sent)
	wallElapsed := received.Round(0).Sub(sent.Round(0))
	if elapsed < 0 || wallElapsed < 0 || wallElapsed-elapsed > 100*time.Millisecond || elapsed-wallElapsed > 100*time.Millisecond {
		return identity, time.Time{}, errRepositoryTimeReference
	}
	if identity.AccessKeyID == "" || identity.SecretAccessKey == "" || identity.SessionToken == "" ||
		identity.ExpiresAt.IsZero() || identity.LeaseExpiresAt.IsZero() {
		return identity, time.Time{}, errRepositoryIdentityInvalid
	}
	if !identity.ExpiresAt.After(serverTime) {
		return identity, time.Time{}, errRepositoryIdentityExpired
	}
	if !identity.LeaseExpiresAt.After(serverTime) {
		return identity, time.Time{}, errRepositoryLeaseExpired
	}
	if identity.ExpiresAt.After(serverTime.Add(960*time.Second)) || identity.LeaseExpiresAt.After(serverTime.Add(31*time.Minute)) {
		return identity, time.Time{}, errRepositoryIdentityInvalid
	}
	// Both wall readings bound the original timestamp. The greater elapsed
	// reading is conservative when translating the validity to a local cutoff.
	controlNowUpper := serverTime.Add(max(elapsed, wallElapsed))
	usableFor := min(identity.ExpiresAt.Sub(controlNowUpper), identity.LeaseExpiresAt.Sub(controlNowUpper))
	if usableFor <= safetyMargin || !identity.ExpiresAt.After(controlNowUpper.Add(time.Minute)) {
		return identity, time.Time{}, errRepositoryLifetimeInsufficient
	}

	lowerOffset, upperOffset := sent.Sub(serverTime), received.Sub(serverTime)
	if lowerOffset >= managedTargetClockLimit {
		return identity, time.Time{}, repositoryClockSkewError{minimumOffset: lowerOffset}
	}
	if upperOffset <= -managedTargetClockLimit {
		return identity, time.Time{}, repositoryClockSkewError{minimumOffset: upperOffset}
	}
	if lowerOffset <= -managedTargetClockLimit || upperOffset >= managedTargetClockLimit {
		return identity, time.Time{}, errRepositoryTimeReference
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
