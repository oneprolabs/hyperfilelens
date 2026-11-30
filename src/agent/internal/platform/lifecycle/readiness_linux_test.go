//go:build linux

package lifecycle

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

func fixtureLinuxStat(pid int32, comm, ticks string) string {
	fields := make([]string, 20)
	for i := range fields {
		fields[i] = "0"
	}
	fields[0], fields[19] = "S", ticks
	return fmt.Sprintf("%d (%s) %s\n", pid, comm, strings.Join(fields, " "))
}

func TestParseLinuxStartTicks(t *testing.T) {
	for _, tc := range []struct {
		name, stat string
		pid        int32
		want       uint64
	}{
		{"normal", fixtureLinuxStat(42, "hfl-agent", "12345"), 42, 12345},
		{"parentheses and spaces", fixtureLinuxStat(42, "agent (worker) )", "12345"), 42, 12345},
		{"maximum ticks", fixtureLinuxStat(42, "agent", "18446744073709551615"), 42, ^uint64(0)},
		{"wrong PID", fixtureLinuxStat(43, "agent", "12345"), 42, 0},
		{"invalid PID", fixtureLinuxStat(0, "agent", "12345"), 0, 0},
		{"missing comm", "42 S 1 2", 42, 0},
		{"truncated", "42 (agent) S 1 2", 42, 0},
		{"zero", fixtureLinuxStat(42, "agent", "0"), 42, 0},
		{"negative", fixtureLinuxStat(42, "agent", "-1"), 42, 0},
		{"non-numeric", fixtureLinuxStat(42, "agent", "unknown"), 42, 0},
		{"overflow", fixtureLinuxStat(42, "agent", "18446744073709551616"), 42, 0},
	} {
		t.Run(tc.name, func(t *testing.T) {
			got, err := parseLinuxStartTicks(tc.stat, tc.pid)
			if tc.want == 0 {
				if err == nil {
					t.Fatalf("accepted invalid stat: %q", tc.stat)
				}
			} else if err != nil || got != tc.want {
				t.Fatalf("ticks = %d, %v; want %d", got, err, tc.want)
			}
		})
	}
}

func TestLinuxReadinessIdentityDoesNotDependOnBootTime(t *testing.T) {
	proc := t.TempDir()
	write := func(relative, text string) {
		t.Helper()
		path := filepath.Join(proc, relative)
		if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(text), 0600); err != nil {
			t.Fatal(err)
		}
	}
	write("sys/kernel/random/boot_id", "b4f08303-c7d1-4152-adc3-2b24e477f169\n")
	write("42/stat", fixtureLinuxStat(42, "agent (worker)", "12345"))
	if err := os.Symlink("/opt/example/bin/agent", filepath.Join(proc, "42/exe")); err != nil {
		t.Fatal(err)
	}
	write("stat", "btime 1795379620\n")
	first, err := readLinuxReadinessIdentity(t.Context(), proc, 42)
	if err != nil {
		t.Fatal(err)
	}
	for _, btime := range []string{"1795379619", "1795379700"} {
		write("stat", "btime "+btime+"\n")
		next, err := readLinuxReadinessIdentity(t.Context(), proc, 42)
		if err != nil || next != first {
			t.Fatalf("clock change altered identity: %+v vs %+v: %v", first, next, err)
		}
	}
	write("42/stat", fixtureLinuxStat(42, "agent (worker)", "12346"))
	next, err := readLinuxReadinessIdentity(t.Context(), proc, 42)
	if err != nil || next.startTicks == first.startTicks {
		t.Fatalf("PID reuse was not distinguished: %+v, %v", next, err)
	}
	write("sys/kernel/random/boot_id", "71b53a33-e355-405e-913e-f5e861f2abda\n")
	next, err = readLinuxReadinessIdentity(t.Context(), proc, 42)
	if err != nil || next.bootID == first.bootID {
		t.Fatalf("reboot was not distinguished: %+v, %v", next, err)
	}
	for _, boot := range []string{"", "invalid", "00000000-0000-0000-0000-000000000000"} {
		write("sys/kernel/random/boot_id", boot)
		if _, err := readLinuxReadinessIdentity(t.Context(), proc, 42); err == nil {
			t.Fatalf("accepted boot identity %q", boot)
		}
	}
	if err := os.Remove(filepath.Join(proc, "sys/kernel/random/boot_id")); err != nil {
		t.Fatal(err)
	}
	if _, err := readLinuxReadinessIdentity(t.Context(), proc, 42); err == nil {
		t.Fatal("accepted missing boot identity")
	}
}

func TestLinuxReadinessRejectsIncompleteOrChangedIdentity(t *testing.T) {
	root := t.TempDir()
	if err := Publish(t.Context(), root, "test", "commit"); err != nil {
		t.Fatal(err)
	}
	var original Ready
	if err := Read(root, readyFile, &original); err != nil {
		t.Fatal(err)
	}
	if original.Version != 2 || original.BootID == "" || original.StartTicks == 0 {
		t.Fatalf("missing native identity: %+v", original)
	}
	for _, tc := range []struct {
		name   string
		mutate func(*Ready)
	}{
		{"missing boot", func(r *Ready) { r.BootID = "" }},
		{"different boot", func(r *Ready) { r.BootID = "71b53a33-e355-405e-913e-f5e861f2abda" }},
		{"missing ticks", func(r *Ready) { r.StartTicks = 0 }},
		{"different ticks", func(r *Ready) { r.StartTicks++ }},
		{"missing binary", func(r *Ready) { r.Binary = "" }},
		{"different binary", func(r *Ready) { r.Binary += "-different" }},
		{"different PID", func(r *Ready) { r.PID++ }},
		{"different commit", func(r *Ready) { r.Commit += "-different" }},
		{"different root", func(r *Ready) { r.Root += "-different" }},
		{"unknown schema", func(r *Ready) { r.Version = 99 }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := original
			tc.mutate(&r)
			if err := Write(root, readyFile, r); err != nil {
				t.Fatal(err)
			}
			if err := Check(t.Context(), root, int32(os.Getpid()), "test", "commit"); err == nil {
				t.Fatal("accepted invalid readiness")
			}
		})
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if _, err := readLinuxReadinessIdentity(ctx, "/proc", int32(os.Getpid())); err == nil {
		t.Fatal("ignored cancellation")
	}
}

func TestLinuxReadinessAcceptsLegacyWithoutRewriting(t *testing.T) {
	root := t.TempDir()
	pid := int32(os.Getpid())
	start, binary, err := identity(t.Context(), pid)
	if err != nil {
		t.Fatal(err)
	}
	r := Ready{Version: 1, Root: root, PID: pid, ProcessStart: start, Binary: binary, AgentVersion: "test", Commit: "commit"}
	if err := Write(root, readyFile, r); err != nil {
		t.Fatal(err)
	}
	if err := Check(t.Context(), root, pid, "test", "commit"); err != nil {
		t.Fatal(err)
	}
	var after Ready
	if err := Read(root, readyFile, &after); err != nil || after != r {
		t.Fatalf("legacy record changed: %+v, %v", after, err)
	}
	r.ProcessStart--
	if err := Write(root, readyFile, r); err != nil {
		t.Fatal(err)
	}
	if err := Check(t.Context(), root, pid, "test", "commit"); err == nil {
		t.Fatal("legacy PID identity check was weakened")
	}
}

func TestLinuxReadinessRejectsUnsafeOrCorruptRecord(t *testing.T) {
	for _, mode := range []string{"writable record", "writable directory", "symlink", "corrupt JSON"} {
		t.Run(mode, func(t *testing.T) {
			root := t.TempDir()
			if err := Publish(t.Context(), root, "test", "commit"); err != nil {
				t.Fatal(err)
			}
			path := filepath.Join(root, readyFile)
			var err error
			switch mode {
			case "writable record":
				err = os.Chmod(path, 0666)
			case "writable directory":
				err = os.Chmod(filepath.Dir(path), 0777)
			case "symlink":
				outside := filepath.Join(t.TempDir(), "ready.json")
				if err = os.Rename(path, outside); err == nil {
					err = os.Symlink(outside, path)
				}
			case "corrupt JSON":
				err = os.WriteFile(path, []byte("{"), 0600)
			}
			if err != nil {
				t.Fatal(err)
			}
			if err := Check(t.Context(), root, int32(os.Getpid()), "test", "commit"); err == nil {
				t.Fatal("accepted unsafe or corrupt readiness")
			}
		})
	}
}

func TestLinuxReadinessAcrossProcesses(t *testing.T) {
	const envKey = "HFL_TEST_READINESS_ROOT"
	if root := os.Getenv(envKey); root != "" {
		pid, err := strconv.ParseInt(os.Getenv("HFL_TEST_READINESS_PID"), 10, 32)
		if err != nil {
			t.Fatal(err)
		}
		if err := Check(t.Context(), root, int32(pid), "test", "commit"); err != nil {
			t.Fatal(err)
		}
		return
	}
	root := t.TempDir()
	if err := Publish(t.Context(), root, "test", "commit"); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(os.Args[0], "-test.run=^TestLinuxReadinessAcrossProcesses$")
	cmd.Env = append(os.Environ(), envKey+"="+root, "HFL_TEST_READINESS_PID="+strconv.Itoa(os.Getpid()))
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("cross-process readiness failed: %s: %v", out, err)
	}
}
