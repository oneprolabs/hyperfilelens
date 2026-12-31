package engine

import (
	"os"
	"syscall"
	"time"
)

func kopiaFileMetadata(_ string, info os.FileInfo) kopiaFileIdentity {
	id := kopiaFileIdentity{info: info}
	if stat, ok := info.Sys().(*syscall.Stat_t); ok && (stat.Ctimespec.Sec != 0 || stat.Ctimespec.Nsec != 0) {
		id.changeTime = time.Unix(stat.Ctimespec.Unix())
	}
	return id
}
