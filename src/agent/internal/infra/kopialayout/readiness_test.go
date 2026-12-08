package kopialayout

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func committedCache(t *testing.T, root, path string) []byte {
	t.Helper()
	a := ActiveRoot{Path: path, Generation: 3, ParentIdentity: "device-before-restart:123"}
	if err := saveJSON(root, managementPath(root, "active"), a); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(managementPath(root, "active"))
	if err != nil {
		t.Fatal(err)
	}
	return raw
}

func TestConfiguredCacheReusesPathWithoutHistoricalIdentityOrOwnership(t *testing.T) {
	root := t.TempDir()
	cache := filepath.Join(t.TempDir(), ".hyperfilelens-cache-test")
	before := committedCache(t, root, cache)
	if err := os.MkdirAll(cache, 0o700); err != nil {
		t.Fatal(err)
	}
	for _, marker := range []string{"", `"another-installation"`} {
		if marker != "" {
			if err := os.WriteFile(filepath.Join(cache, ownerFile), []byte(marker), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		extra := filepath.Join(cache, "extra-file")
		if err := os.WriteFile(extra, []byte("retain until an explicit cache operation"), 0o600); err != nil {
			t.Fatal(err)
		}
		active, err := CheckWritableRoot(t.Context(), root)
		if err != nil || active.Path != cache {
			t.Fatalf("configured cache rejected: %+v, %v", active, err)
		}
		if _, err := os.Stat(extra); err != nil {
			t.Fatal("startup removed existing cache content", err)
		}
	}
	after, _ := os.ReadFile(managementPath(root, "active"))
	if string(before) != string(after) {
		t.Fatal("cache availability check rewrote committed configuration")
	}
	probes, _ := filepath.Glob(filepath.Join(cache, ".hfl-cache-probe-*"))
	if len(probes) != 0 {
		t.Fatalf("probe files leaked: %v", probes)
	}
}

func TestConfiguredCacheRecursivelyRecreatesMissingParentsAndRuntimeRemoval(t *testing.T) {
	root := t.TempDir()
	parent := filepath.Join(t.TempDir(), "missing", "parent")
	cache := filepath.Join(parent, ".hyperfilelens-cache-test")
	before := committedCache(t, root, cache)
	for i := 0; i < 2; i++ {
		var wg sync.WaitGroup
		for j := 0; j < 8; j++ {
			wg.Add(1)
			go func() {
				defer wg.Done()
				if a, err := CheckWritableRoot(t.Context(), root); err != nil || a.Path != cache {
					t.Errorf("concurrent recreation: %+v, %v", a, err)
				}
			}()
		}
		wg.Wait()
		if err := os.RemoveAll(parent); err != nil {
			t.Fatal(err)
		}
	}
	after, _ := os.ReadFile(managementPath(root, "active"))
	if string(before) != string(after) {
		t.Fatal("recreation changed the configured path")
	}
	if _, err := os.Stat(filepath.Join(root, "cache")); !os.IsNotExist(err) {
		t.Fatal("created an implicit fallback cache")
	}
}

func TestConfiguredCacheReportsFileConflictPermissionsAndCorruptState(t *testing.T) {
	for _, name := range []string{"file-conflict", "permission-denied", "corrupt-manifest"} {
		t.Run(name, func(t *testing.T) {
			root := t.TempDir()
			parent := filepath.Join(t.TempDir(), "parent")
			cache := filepath.Join(parent, "cache")
			committedCache(t, root, cache)
			switch name {
			case "file-conflict":
				if err := os.WriteFile(parent, []byte("do not overwrite"), 0o600); err != nil {
					t.Fatal(err)
				}
			case "permission-denied":
				if runtime.GOOS == "windows" || os.Geteuid() == 0 {
					t.Skip("requires a non-root Unix executing account")
				}
				if err := os.MkdirAll(cache, 0o700); err != nil {
					t.Fatal(err)
				}
				if err := os.Chmod(cache, 0o500); err != nil {
					t.Fatal(err)
				}
				defer os.Chmod(cache, 0o700)
			case "corrupt-manifest":
				if err := os.WriteFile(managementPath(root, "active"), []byte("not JSON"), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			if _, err := CheckWritableRoot(t.Context(), root); err == nil {
				t.Fatal("accepted an unusable cache")
			}
			if _, err := os.Stat(filepath.Join(root, "cache")); !os.IsNotExist(err) {
				t.Fatal("created default cache after configured-path failure")
			}
		})
	}
}

func waitReadiness(t *testing.T, p *Preparation, state string) Readiness {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		if got := p.Snapshot(); got.State == state {
			return got
		}
		time.Sleep(time.Millisecond)
	}
	t.Fatalf("cache readiness did not become %q: %+v", state, p.Snapshot())
	return Readiness{}
}

func TestPreparationTimeoutDoesNotBlockSnapshotsOrAccumulateWorkers(t *testing.T) {
	root := t.TempDir()
	blocked := make(chan struct{})
	defer close(blocked)
	var calls atomic.Int32
	p := startPreparation(t.Context(), root, func(context.Context) (string, error) {
		calls.Add(1)
		<-blocked // Model an OS call that ignores context cancellation.
		return "", nil
	}, 10*time.Millisecond, time.Millisecond)
	defer p.Stop()
	state := waitReadiness(t, p, "unavailable")
	if !strings.Contains(state.Error, "timed out") {
		t.Fatalf("timeout cause missing: %+v", state)
	}
	time.Sleep(25 * time.Millisecond)
	for i := 0; i < 100; i++ {
		if _, ok := CurrentReadiness(root); !ok {
			t.Fatal("lost in-memory readiness while filesystem is blocked")
		}
	}
	if calls.Load() != 1 {
		t.Fatalf("spawned %d stuck filesystem workers", calls.Load())
	}
}

func TestPreparationRecoversWithoutRestartAndKeepsTaskAdmissionClosedUntilReady(t *testing.T) {
	root := t.TempDir()
	var restored atomic.Bool
	p := startPreparation(t.Context(), root, func(context.Context) (string, error) {
		if !restored.Load() {
			return "/configured/cache", errors.New("read-only file system")
		}
		return "/configured/cache", nil
	}, time.Second, time.Hour)
	defer p.Stop()
	waitReadiness(t, p, "unavailable")
	if err := RequireReady(root); err == nil || !strings.Contains(err.Error(), "read-only") {
		t.Fatalf("task lost the actual cache failure: %v", err)
	}
	restored.Store(true)
	if err := CheckReady(t.Context(), root); err != nil {
		t.Fatal("task preflight did not attempt immediate cache recovery", err)
	}
	waitReadiness(t, p, "ready")
	if err := RequireReady(root); err != nil {
		t.Fatal("did not reopen admission after recovery", err)
	}
}

func TestConcurrentTaskChecksShareOneBoundedFilesystemWorker(t *testing.T) {
	root := t.TempDir()
	blocked := make(chan struct{})
	defer close(blocked)
	var calls atomic.Int32
	p := startPreparation(t.Context(), root, func(context.Context) (string, error) {
		if calls.Add(1) > 1 {
			<-blocked
		}
		return "/configured/cache", nil
	}, 15*time.Millisecond, time.Hour)
	defer p.Stop()
	waitReadiness(t, p, "ready")
	var wg sync.WaitGroup
	for i := 0; i < 16; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if err := CheckReady(t.Context(), root); err == nil {
				t.Error("task accepted a stalled cache check")
			}
		}()
	}
	done := make(chan struct{})
	go func() { wg.Wait(); close(done) }()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("stalled filesystem blocked task preflights")
	}
	if calls.Load() != 2 {
		t.Fatalf("concurrent tasks spawned %d filesystem workers", calls.Load())
	}
}

func TestDamagedCommittedSelectionNeverFallsBackToDefault(t *testing.T) {
	for _, raw := range []string{`{"generation":3}`, `{"path":"/configured/cache"}`, `null`, `{}`} {
		t.Run(raw, func(t *testing.T) {
			root := t.TempDir()
			if err := privateDir(root, filepath.Dir(managementPath(root, "active"))); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(managementPath(root, "active"), []byte(raw), 0o600); err != nil {
				t.Fatal(err)
			}
			if _, err := CheckWritableRoot(t.Context(), root); err == nil {
				t.Fatal("damaged manifest silently selected a cache path")
			}
			if _, err := os.Stat(filepath.Join(root, "cache")); !os.IsNotExist(err) {
				t.Fatal("created fallback cache for damaged committed configuration")
			}
		})
	}
	root := t.TempDir()
	if err := saveJSON(root, managementPath(root, "relocation-status"), map[string]any{"stage": "completed", "destination": filepath.Join(t.TempDir(), "cache")}); err != nil {
		t.Fatal(err)
	}
	if _, err := CheckWritableRoot(t.Context(), root); err == nil {
		t.Fatal("lost committed selection silently selected the default cache")
	}
	if _, err := os.Stat(filepath.Join(root, "cache")); !os.IsNotExist(err) {
		t.Fatal("created fallback cache after loss of a committed manifest")
	}
}
