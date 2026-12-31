package engine

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"
)

func writeBudgetTestBinary(t *testing.T, dir string) string {
	t.Helper()
	bin := filepath.Join(dir, "kopia")
	if err := os.WriteFile(bin, []byte("binary-identity"), 0700); err != nil {
		t.Fatal(err)
	}
	return bin
}

func TestKopiaWriteBudgetProbeTimeout(t *testing.T) {
	for _, tc := range []struct {
		name   string
		delay  time.Duration
		parent time.Duration
		want   error
	}{
		{"slow supported Kopia", 19 * time.Second, time.Minute, nil},
		{"local timeout", time.Minute, time.Minute, probeTimedOut},
		{"parent deadline", 19 * time.Second, 5 * time.Second, context.DeadlineExceeded},
	} {
		t.Run(tc.name, func(t *testing.T) {
			bin := writeBudgetTestBinary(t, t.TempDir())
			synctest.Test(t, func(t *testing.T) {
				cache := kopiaWriteBudgetProbeCache{help: func(ctx context.Context, _ string) (string, error) {
					timer := time.NewTimer(tc.delay)
					defer timer.Stop()
					select {
					case <-timer.C:
						return "hfl-write-budget-v1", nil
					case <-ctx.Done():
						return "", ctx.Err()
					}
				}}
				ctx, cancel := context.WithTimeout(context.Background(), tc.parent)
				defer cancel()
				started := time.Now()
				_, err := cache.check(ctx, bin)
				if !errors.Is(err, tc.want) {
					t.Fatalf("probe returned %v, want %v", err, tc.want)
				}
				if elapsed, want := time.Since(started), min(tc.delay, tc.parent, 30*time.Second); elapsed != want {
					t.Fatalf("probe took %s, want %s", elapsed, want)
				}
				if errors.Is(err, probeTimedOut) {
					out := writeBudgetFailure(err, nil)
					if out.Status != "failed" || out.Result["error_code"] != "STORAGE.WRITE_BUDGET_UNAVAILABLE" ||
						out.Result["probe_failure"] != "timeout" || !strings.Contains(out.Error, "timed out") {
						t.Fatalf("unexpected timeout result: %#v", out)
					}
				}
			})
		})
	}
}

func TestKopiaWriteBudgetProbeStopsWaitingForBlockedCommand(t *testing.T) {
	bin := writeBudgetTestBinary(t, t.TempDir())
	synctest.Test(t, func(t *testing.T) {
		var calls atomic.Int32
		unblock := make(chan struct{})
		release := sync.OnceFunc(func() { close(unblock) })
		defer release()
		cache := kopiaWriteBudgetProbeCache{help: func(context.Context, string) (string, error) {
			if calls.Add(1) == 1 {
				// Simulate a process start that does not respond to cancellation.
				<-unblock
			}
			return "hfl-write-budget-v1", nil
		}}
		ctx := context.Background()
		started := time.Now()
		if _, err := cache.check(ctx, bin); !errors.Is(err, probeTimedOut) || time.Since(started) != 30*time.Second {
			t.Fatalf("blocked probe returned %v after %s, want timeout at 30s", err, time.Since(started))
		}
		started = time.Now()
		if _, err := cache.check(ctx, bin); !errors.Is(err, probeTimedOut) || time.Since(started) != 0 || calls.Load() != 1 {
			t.Fatalf("second caller = %v after %s with %d probes; want immediate timeout without a duplicate start", err, time.Since(started), calls.Load())
		}
		release()
		synctest.Wait()
		if _, err := cache.check(ctx, bin); err != nil || calls.Load() != 2 {
			t.Fatalf("new caller = %v with %d probes; late completion must not populate the cache", err, calls.Load())
		}
	})
}

func TestKopiaWriteBudgetProbeCachesOnlyPositiveEvidence(t *testing.T) {
	for _, tc := range []struct {
		name   string
		output string
		runErr error
		want   error
	}{
		{"start failed", "", errors.New("private configuration"), probeStartFailed},
		{"nonzero exit despite marker", "hfl-write-budget-v1 private configuration", &exec.ExitError{}, probeExitFailed},
		{"successful but unsupported", "upstream help", nil, errKopiaWriteBudgetUnsupported},
	} {
		t.Run(tc.name, func(t *testing.T) {
			bin := writeBudgetTestBinary(t, t.TempDir())
			calls := 0
			cache := kopiaWriteBudgetProbeCache{wallNow: settledKopiaWallTime, help: func(_ context.Context, _ string) (string, error) {
				calls++
				if calls == 1 {
					return tc.output, tc.runErr
				}
				return "hfl-write-budget-v1", nil
			}}
			_, err := cache.check(t.Context(), bin)
			if !errors.Is(err, tc.want) || strings.Contains(err.Error(), "private configuration") {
				t.Fatalf("probe error = %v, want %v without subprocess detail", err, tc.want)
			}
			for range 2 {
				if _, err := cache.check(t.Context(), bin); err != nil {
					t.Fatal(err)
				}
			}
			if calls != 2 {
				t.Fatalf("probes = %d, want one failed and one successful", calls)
			}
		})
	}
}

func settledKopiaWallTime() time.Time {
	return time.Now().Add(kopiaFileChangeQuietPeriod)
}

func TestKopiaWriteBudgetProbeSharedAcrossCancelingCallers(t *testing.T) {
	bin := writeBudgetTestBinary(t, t.TempDir())
	synctest.Test(t, func(t *testing.T) {
		calls := 0
		finishProbe := make(chan struct{})
		cache := kopiaWriteBudgetProbeCache{help: func(ctx context.Context, _ string) (string, error) {
			calls++
			select {
			case <-finishProbe:
				return "hfl-write-budget-v1", nil
			case <-ctx.Done():
				return "", ctx.Err()
			}
		}}
		leader, cancelLeader := context.WithCancel(context.Background())
		defer cancelLeader()
		waiter, cancelWaiter := context.WithCancel(context.Background())
		defer cancelWaiter()
		run := func(ctx context.Context) <-chan error {
			done := make(chan error, 1)
			go func() {
				_, err := cache.check(ctx, bin)
				done <- err
			}()
			synctest.Wait()
			return done
		}
		first, second, third := run(leader), run(waiter), run(context.Background())
		cancelLeader()
		cancelWaiter()
		if err := <-first; !errors.Is(err, context.Canceled) {
			t.Fatalf("first caller did not cancel: %v", err)
		}
		if err := <-second; !errors.Is(err, context.Canceled) {
			t.Fatalf("second caller did not cancel: %v", err)
		}
		close(finishProbe)
		if err := <-third; err != nil || calls != 1 {
			t.Fatalf("third caller = %v with %d probes; want one successful probe", err, calls)
		}
	})
}

func TestKopiaWriteBudgetProbeStopsWhenLastCallerCancels(t *testing.T) {
	bin := writeBudgetTestBinary(t, t.TempDir())
	synctest.Test(t, func(t *testing.T) {
		stopped := make(chan struct{})
		calls := 0
		cache := kopiaWriteBudgetProbeCache{help: func(ctx context.Context, _ string) (string, error) {
			calls++
			if calls == 1 {
				<-ctx.Done()
				close(stopped)
				return "", ctx.Err()
			}
			return "hfl-write-budget-v1", nil
		}}
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		result := make(chan error, 1)
		go func() {
			_, err := cache.check(ctx, bin)
			result <- err
		}()
		synctest.Wait()
		cancel()
		if err := <-result; !errors.Is(err, context.Canceled) {
			t.Fatalf("first caller did not cancel: %v", err)
		}
		synctest.Wait()
		select {
		case <-stopped:
		default:
			t.Fatal("probe continued after the last caller canceled")
		}
		if _, err := cache.check(context.Background(), bin); err != nil || calls != 2 {
			t.Fatalf("new caller = %v with %d probes; want a fresh successful probe", err, calls)
		}
	})
}

func TestKopiaWriteBudgetProbeInvalidatesReplacementAndPathChange(t *testing.T) {
	dir := t.TempDir()
	bin := writeBudgetTestBinary(t, dir)
	other := writeBudgetTestBinary(t, t.TempDir())
	calls := 0
	cache := kopiaWriteBudgetProbeCache{wallNow: settledKopiaWallTime, help: func(_ context.Context, _ string) (string, error) {
		calls++
		return "hfl-write-budget-v1", nil
	}}
	for i, path := range []string{bin, other, bin} {
		if _, err := cache.check(t.Context(), path); err != nil || calls != i+1 {
			t.Fatalf("probe for path switch %d: %v, calls = %d", i, err, calls)
		}
	}
	// Preserve size and timestamp across the replacement. A Windows identity
	// read lazily from the path, or a size/mtime-only cache, would miss it.
	replaceWriteBudgetTestBinary(t, bin)
	if _, err := cache.check(t.Context(), bin); err != nil || calls != 4 {
		t.Fatalf("probe after replacement: %v, calls = %d", err, calls)
	}
}

func TestKopiaWriteBudgetProbeInvalidatesInPlaceOverwrite(t *testing.T) {
	bin := writeBudgetTestBinary(t, t.TempDir())
	before := kopiaBinaryIdentity(bin)
	if !before.hasChangeTime() {
		t.Skip("filesystem does not expose a change timestamp")
	}
	calls := 0
	cache := kopiaWriteBudgetProbeCache{wallNow: settledKopiaWallTime, help: func(context.Context, string) (string, error) {
		calls++
		if calls == 1 {
			return "hfl-write-budget-v1", nil
		}
		return "upstream help", nil
	}}
	if _, err := cache.check(t.Context(), bin); err != nil {
		t.Fatal(err)
	}
	if _, err := cache.check(t.Context(), bin); err != nil || calls != 1 {
		t.Fatalf("settled binary = %v with %d probes, want a cache hit before overwrite", err, calls)
	}
	// Allow for the filesystem clock's granularity, then overwrite the
	// same file, preserving every field compared before adding ChangeTime.
	time.Sleep(35 * time.Millisecond)
	if err := os.WriteFile(bin, []byte("newer-execution"), 0700); err != nil {
		t.Fatal(err)
	}
	mtime := before.info.ModTime()
	if err := os.Chtimes(bin, mtime, mtime); err != nil {
		t.Fatal(err)
	}
	after := kopiaBinaryIdentity(bin)
	if after.info == nil || after.info.Size() != before.info.Size() || after.info.Mode() != before.info.Mode() ||
		!after.info.ModTime().Equal(mtime) || !os.SameFile(before.info, after.info) {
		t.Fatal("test fixture must preserve size, mode, mtime, and file ID")
	}
	if _, err := cache.check(t.Context(), bin); !errors.Is(err, errKopiaWriteBudgetUnsupported) || calls != 2 {
		t.Fatalf("overwritten binary = %v with %d probes; want fresh evidence", err, calls)
	}
}

func TestKopiaWriteBudgetProbeDoesNotRetainRecentFileEvidence(t *testing.T) {
	bin := writeBudgetTestBinary(t, t.TempDir())
	id := kopiaBinaryIdentity(bin)
	if !id.hasChangeTime() {
		t.Skip("filesystem does not expose a change timestamp")
	}
	calls := 0
	now := id.changeTime
	cache := kopiaWriteBudgetProbeCache{
		wallNow: func() time.Time { return now },
		help: func(context.Context, string) (string, error) {
			calls++
			return "hfl-write-budget-v1", nil
		},
	}
	if _, err := cache.check(t.Context(), bin); err != nil {
		t.Fatal(err)
	}
	now = now.Add(kopiaFileChangeQuietPeriod)
	if _, err := cache.check(t.Context(), bin); err != nil || calls != 2 {
		t.Fatalf("young file evidence was reused later: %v, probes = %d", err, calls)
	}
	if _, err := cache.check(t.Context(), bin); err != nil || calls != 2 {
		t.Fatalf("settled file evidence was not reused: %v, probes = %d", err, calls)
	}
}

func TestKopiaWriteBudgetProbeRejectsReplacementInFlight(t *testing.T) {
	bin := writeBudgetTestBinary(t, t.TempDir())
	synctest.Test(t, func(t *testing.T) {
		entered, finish := make(chan struct{}), make(chan struct{})
		release := sync.OnceFunc(func() { close(finish) })
		defer release()
		cache := kopiaWriteBudgetProbeCache{help: func(_ context.Context, _ string) (string, error) {
			close(entered)
			<-finish
			return "hfl-write-budget-v1", nil
		}}
		result := make(chan error, 1)
		go func() {
			_, err := cache.check(context.Background(), bin)
			result <- err
		}()
		<-entered
		replaceWriteBudgetTestBinary(t, bin)
		// The old process advertised the flag, not the new executable.
		release()
		if err := <-result; !errors.Is(err, probeBinaryChanged) {
			t.Fatalf("in-flight replacement = %v, want binary changed", err)
		}
		cache.help = func(_ context.Context, _ string) (string, error) { return "upstream help", nil }
		if _, err := cache.check(t.Context(), bin); !errors.Is(err, errKopiaWriteBudgetUnsupported) {
			t.Fatalf("replacement relied on old capability: %v", err)
		}
	})
}

func replaceWriteBudgetTestBinary(t *testing.T, bin string) {
	t.Helper()
	info, err := os.Stat(bin)
	if err != nil {
		t.Fatal(err)
	}
	// Use a separate pathname on the same filesystem for atomic replacement.
	replacement := bin + ".new"
	if err := os.WriteFile(replacement, []byte("newer-execution"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Chtimes(replacement, info.ModTime(), info.ModTime()); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(replacement, bin); err != nil {
		t.Fatal(err)
	}
}
