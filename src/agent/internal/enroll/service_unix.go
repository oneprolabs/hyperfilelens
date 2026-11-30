//go:build !windows

package enroll

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"

	"hyperfilelens/agent/internal/model"
	"hyperfilelens/agent/internal/platform/install"
	"hyperfilelens/agent/internal/platform/vfs"
)

// StartInstalledService enables and starts the platform service after enrollment.
func StartInstalledService(ctx context.Context) error {
	if runtime.GOOS == "darwin" {
		action := enrollmentServiceAction(isServiceMayHaveProcess(serviceState(ctx)), false)
		if err := startUnixScript(ctx, action); err != nil {
			return err
		}
		return verifyRunningAgentMatchesInstall(ctx)
	}
	return startSystemd(ctx)
}

// RestartInstalledService reloads the persisted Agent runtime environment.
func RestartInstalledService(ctx context.Context) error {
	return startUnixScript(ctx, "restart")
}

func startUnixScript(ctx context.Context, command string) error {
	script := filepath.Join(install.DefaultInstallDir(), "install.sh")
	cmd := exec.CommandContext(ctx, script, command)
	return runQuietServiceCommand(cmd)
}

func runQuietServiceCommand(cmd *exec.Cmd) error {
	out, err := cmd.CombinedOutput()
	// This command is intentionally quiet on the terminal, but its health and
	// rollback diagnostics must reach the log referenced by commandError.
	writeCommandLogOnly(string(out))
	if err != nil {
		return commandError("start service", err, out)
	}
	return nil
}

func startSystemd(ctx context.Context) error {
	if _, err := exec.LookPath("systemctl"); err != nil {
		return fmt.Errorf("systemctl not found")
	}
	// Rebind and repair can start from an older inactive installation without
	// running the bundle installer again. Recreate the user unit here so a stale
	// or previously invalid definition cannot survive into the start attempt.
	if err := ensureUserSystemdUnit(); err != nil {
		return fmt.Errorf("repair current-user systemd unit: %w", err)
	}
	// A bundle upgrade intentionally stages with --no-restart so enrollment can
	// refresh credentials before the new Agent reconnects. Route that one start
	// through the lifecycle script: it performs the local health check and only
	// then commits the retained rollback transaction.
	statePath := install.LifecycleUpgradeStatePath(vfs.DefaultAgentDataDir())
	if _, err := os.Stat(statePath); err == nil {
		if err := startUnixScript(ctx, "start"); err != nil {
			return err
		}
		return verifyRunningAgentMatchesInstall(ctx)
	} else if !os.IsNotExist(err) {
		return fmt.Errorf("inspect pending upgrade state: %w", err)
	}
	action := enrollmentServiceAction(isServiceMayHaveProcess(serviceState(ctx)), false)
	for _, args := range [][]string{
		{"daemon-reload"},
		{"enable", "hyperfilelens-agent.service"},
		{action, "hyperfilelens-agent.service"},
	} {
		if installIsUserLevel() {
			args = append([]string{"--user"}, args...)
		}
		cmd := exec.CommandContext(ctx, "systemctl", args...)
		if out, err := cmd.CombinedOutput(); err != nil {
			return fmt.Errorf("systemctl %s: %w (%s)", strings.Join(args, " "), err, strings.TrimSpace(string(out)))
		}
	}
	activeArgs := []string{"is-active", "hyperfilelens-agent.service"}
	if installIsUserLevel() {
		activeArgs = append([]string{"--user"}, activeArgs...)
	}
	active, _ := exec.CommandContext(ctx, "systemctl", activeArgs...).Output()
	if strings.TrimSpace(string(active)) != "active" {
		return fmt.Errorf("service not active after %s", action)
	}
	return verifyRunningAgentMatchesInstall(ctx)
}

func isServiceMayHaveProcess(service string) bool {
	switch strings.ToLower(strings.TrimSpace(service)) {
	case "active", "activating", "deactivating", "running", "loaded":
		return true
	default:
		return false
	}
}

func installIsUserLevel() bool {
	// Current-user and Linux user-continuous modes use a per-user service
	// manager. Account-scoped continuous mode uses a system unit with
	// User=selected.
	mode := strings.TrimSpace(os.Getenv("HFL_INSTALLATION_MODE"))
	return mode == string(model.InstallationModeUser) || mode == string(model.InstallationModeUserContinuous)
}
