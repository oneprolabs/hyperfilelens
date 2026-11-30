package enroll

import (
	"os/exec"
	"strings"
	"testing"
)

func TestRunStreamingCommandReturnsCapturedFailureDetail(t *testing.T) {
	t.Parallel()
	cmd := exec.Command("sh", "-c", "printf 'visible output\\n'; printf 'install detail\\n' >&2; exit 7")
	err := runStreamingCommand(cmd, "fixture install")
	if err == nil {
		t.Fatal("runStreamingCommand returned nil for a failing command")
	}
	if !strings.Contains(err.Error(), "install detail") {
		t.Fatalf("error %q does not contain captured stderr detail", err)
	}
}

func TestExtractLogDetailRemovesProgressMarker(t *testing.T) {
	if got := extractLogDetail("  [FAIL] Host package manager is not healthy.\n"); got != "Host package manager is not healthy." {
		t.Fatalf("extractLogDetail() = %q", got)
	}
}

func TestExtractLogDetailPrefersFailuresOverCleanup(t *testing.T) {
	for _, tc := range []struct {
		name, output, want string
	}{
		{"cleanup after failure", "[FAIL] Local health verification failed.\n[ OK  ] removed /tmp/upgrade\n", "Local health verification failed."},
		{"rollback failure", "[FAIL] Startup failed.\n[FAIL] Previous installation could not be verified.\n[ OK ] removed /tmp/upgrade\n", "Previous installation could not be verified."},
		{"warning", "[WARN ] Readiness identity did not match.\n[ OK ] removed /tmp/upgrade\n", "Readiness identity did not match."},
		{"plain stderr", "[WARN] Retrying.\nerror: process does not exist\n[ OK ] removed /tmp/upgrade\n", "error: process does not exist"},
		{"only success", "[INFO ] Starting.\n[....] Waiting.\n[ OK ] removed /tmp/upgrade\n[SKIP] Nothing to do.\n", ""},
		{"plain fallback", "visible output\ninstall detail\n", "install detail"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if got := extractLogDetail(tc.output); got != tc.want {
				t.Fatalf("detail = %q, want %q", got, tc.want)
			}
		})
	}
}

func TestRunStreamingCommandReturnsSuccess(t *testing.T) {
	t.Parallel()
	cmd := exec.Command("sh", "-c", "printf 'streamed success\\n'")
	if err := runStreamingCommand(cmd, "fixture install"); err != nil {
		t.Fatalf("runStreamingCommand returned %v", err)
	}
}

func TestRunStreamingCommandDoesNotInheritConsoleInput(t *testing.T) {
	t.Parallel()
	cmd := exec.Command("sh", "-c", "if read value; then exit 1; fi")
	if err := runStreamingCommand(cmd, "non-interactive fixture"); err != nil {
		t.Fatalf("runStreamingCommand unexpectedly inherited input: %v", err)
	}
}
