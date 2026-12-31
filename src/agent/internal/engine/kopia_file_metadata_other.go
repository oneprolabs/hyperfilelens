//go:build !linux && !darwin && !windows

package engine

import "os"

func kopiaFileMetadata(_ string, info os.FileInfo) kopiaFileIdentity {
	// No platform-specific change stamp: probe every time instead of caching.
	return kopiaFileIdentity{info: info}
}
