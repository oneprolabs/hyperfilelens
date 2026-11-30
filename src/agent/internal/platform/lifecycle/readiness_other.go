//go:build !linux

package lifecycle

import "context"

func populateReadinessIdentity(ctx context.Context, r *Ready) error {
	start, binary, err := identity(ctx, r.PID)
	if err != nil {
		return err
	}
	r.Version, r.ProcessStart, r.Binary = 1, start, binary
	return nil
}

func checkReadinessIdentity(ctx context.Context, r Ready) error {
	return checkLegacyReadinessIdentity(ctx, r)
}
