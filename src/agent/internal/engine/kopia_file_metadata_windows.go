package engine

import (
	"os"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

func kopiaFileMetadata(path string, _ os.FileInfo) kopiaFileIdentity {
	// Capture both the file ID and the change time from the open handle.
	// os.Stat can defer Windows file ID lookup until os.SameFile.
	f, err := os.Open(path)
	if err != nil {
		return kopiaFileIdentity{}
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() {
		return kopiaFileIdentity{}
	}
	id := kopiaFileIdentity{info: info}

	// FILE_BASIC_INFO: its ChangeTime is independent of LastWriteTime.
	var basic struct {
		CreationTime   int64
		LastAccessTime int64
		LastWriteTime  int64
		ChangeTime     int64
		FileAttributes uint32
		_              uint32
	}
	if err := windows.GetFileInformationByHandleEx(windows.Handle(f.Fd()), windows.FileBasicInfo,
		(*byte)(unsafe.Pointer(&basic)), uint32(unsafe.Sizeof(basic))); err == nil && basic.ChangeTime > 0 {
		stamp := windows.Filetime{LowDateTime: uint32(basic.ChangeTime), HighDateTime: uint32(basic.ChangeTime >> 32)}
		id.changeTime = time.Unix(0, stamp.Nanoseconds())
	}
	return id
}
