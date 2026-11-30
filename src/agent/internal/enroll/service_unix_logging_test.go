//go:build !windows

package enroll

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestCapturedServiceDiagnosticsReachInstallLog(t *testing.T) {
	path := filepath.Join(t.TempDir(), "logs", "install.log")
	useTestInstallLogPath(t, path)
	finish := StartCommandLogging()
	defer finish()
	commitInstallLog()
	output := "[WARN] local health check: process identity did not match\n" +
		"[FAIL] The previous installation could not be verified.\n" +
		"[ OK ] removed /tmp/private-upgrade\n"
	cmd := exec.Command("sh", "-c", "printf '%s' \"$1\"; exit 70", "fixture", output)
	err := runQuietServiceCommand(cmd)
	if err == nil {
		t.Fatal("service command failure was lost")
	}
	if !strings.Contains(err.Error(), "previous installation could not be verified") ||
		strings.Contains(err.Error(), "removed /tmp") {
		t.Fatalf("incorrect failure summary: %v", err)
	}
	finish()
	content, readErr := os.ReadFile(path)
	if readErr != nil {
		t.Fatal(readErr)
	}
	for _, detail := range strings.Split(strings.TrimSpace(output), "\n") {
		if !strings.Contains(string(content), detail) {
			t.Fatalf("missing service diagnostic %q: %s", detail, content)
		}
	}
}
