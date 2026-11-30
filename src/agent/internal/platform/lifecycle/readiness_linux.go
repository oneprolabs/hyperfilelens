//go:build linux

package lifecycle

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"github.com/google/uuid"
)

type linuxReadinessIdentity struct {
	bootID     string
	startTicks uint64
	binary     string
}

func populateReadinessIdentity(ctx context.Context, r *Ready) error {
	id, err := readLinuxReadinessIdentity(ctx, "/proc", r.PID)
	if err != nil {
		return err
	}
	r.Version = 2
	r.BootID, r.StartTicks, r.Binary = id.bootID, id.startTicks, id.binary
	return nil
}

func checkReadinessIdentity(ctx context.Context, r Ready) error {
	if r.Version == 1 {
		return checkLegacyReadinessIdentity(ctx, r)
	}
	if r.Version != 2 {
		return fmt.Errorf("unsupported Agent readiness schema")
	}
	if r.BootID == "" || r.StartTicks == 0 || r.Binary == "" {
		return fmt.Errorf("Agent readiness is missing its process instance identity")
	}
	id, err := readLinuxReadinessIdentity(ctx, "/proc", r.PID)
	if err != nil {
		return err
	}
	if r.BootID != id.bootID || r.StartTicks != id.startTicks || r.Binary != id.binary {
		return fmt.Errorf("Agent readiness belongs to a different process instance")
	}
	return nil
}

// Use the native procfs, not a configurable HOST_PROC alias. Unlike an epoch
// timestamp derived from btime, start ticks do not change when the clock moves.
// The boot ID also prevents accepting a stale record after a host reboot.
func readLinuxReadinessIdentity(ctx context.Context, procRoot string, pid int32) (linuxReadinessIdentity, error) {
	var id linuxReadinessIdentity
	if err := ctx.Err(); err != nil {
		return id, err
	}
	boot, err := os.ReadFile(filepath.Join(procRoot, "sys/kernel/random/boot_id"))
	if err != nil {
		return id, fmt.Errorf("read system boot identity: %w", err)
	}
	id.bootID = strings.TrimSpace(string(boot))
	parsed, err := uuid.Parse(id.bootID)
	if err != nil || parsed == uuid.Nil || parsed.String() != id.bootID {
		return id, fmt.Errorf("invalid system boot identity")
	}
	dir := filepath.Join(procRoot, strconv.FormatInt(int64(pid), 10))
	stat, err := os.ReadFile(filepath.Join(dir, "stat"))
	if err != nil {
		return id, fmt.Errorf("read process start ticks: %w", err)
	}
	id.startTicks, err = parseLinuxStartTicks(string(stat), pid)
	if err != nil {
		return id, err
	}
	binary, err := os.Readlink(filepath.Join(dir, "exe"))
	if err != nil {
		return id, fmt.Errorf("read process executable: %w", err)
	}
	id.binary = filepath.Clean(binary)
	// Bind the executable and start ticks to the same process instance even if
	// the PID exits and is reused between the procfs reads.
	stat, err = os.ReadFile(filepath.Join(dir, "stat"))
	if err != nil {
		return id, fmt.Errorf("recheck process start ticks: %w", err)
	}
	again, err := parseLinuxStartTicks(string(stat), pid)
	if err != nil {
		return id, err
	}
	if again != id.startTicks {
		return id, fmt.Errorf("process instance changed while checking readiness")
	}
	return id, ctx.Err()
}

func parseLinuxStartTicks(stat string, pid int32) (uint64, error) {
	// comm (field 2) may contain spaces and closing parentheses. Only fields
	// following its final ')' can be split on whitespace.
	end := strings.LastIndexByte(stat, ')')
	if pid <= 0 || !strings.HasPrefix(stat, fmt.Sprintf("%d (", pid)) || end < 0 {
		return 0, fmt.Errorf("invalid process stat identity")
	}
	fields := strings.Fields(stat[end+1:])
	if len(fields) < 20 {
		return 0, fmt.Errorf("process stat is missing start ticks")
	}
	ticks, err := strconv.ParseUint(fields[19], 10, 64)
	if err != nil || ticks == 0 {
		return 0, fmt.Errorf("invalid process start ticks")
	}
	return ticks, nil
}
