package kopialayout

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"sync"
	"time"
)

// Readiness is independent of cache-policy application and Agent connectivity.
// It contains no credentials, private journals, or directory inventories.
type Readiness struct {
	State     string    `json:"state"`
	Path      string    `json:"path,omitempty"`
	CheckedAt time.Time `json:"checked_at"`
	Error     string    `json:"error,omitempty"`
}

// CheckWritableRoot uses the executing account, not permission bits. The probe
// never truncates existing files or changes the committed cache configuration.
func CheckWritableRoot(ctx context.Context, root string) (a ActiveRoot, err error) {
	if err = ctx.Err(); err != nil {
		return a, err
	}
	a, err = EnsureActiveRoot(root)
	if err != nil {
		return a, err
	}
	probe, err := os.CreateTemp(a.Path, ".hfl-cache-probe-*")
	if err != nil {
		return a, fmt.Errorf("write configured cache %q: %w", a.Path, err)
	}
	defer func() {
		_ = probe.Close()
		if cleanupErr := os.Remove(probe.Name()); err == nil && cleanupErr != nil {
			err = fmt.Errorf("remove cache probe in %q: %w", a.Path, cleanupErr)
		}
	}()
	if _, err = probe.WriteString("HyperFileLens cache readiness\n"); err != nil {
		return a, err
	}
	if err = probe.Sync(); err != nil {
		return a, err
	}
	if _, err = probe.Seek(0, io.SeekStart); err != nil {
		return a, err
	}
	var data []byte
	data, err = io.ReadAll(probe)
	if err == nil && string(data) != "HyperFileLens cache readiness\n" {
		err = errors.New("cache read/write probe contents changed")
	}
	if err == nil {
		err = ctx.Err()
	}
	return a, err
}

// Preparation serializes retries. A timed-out filesystem syscall may not be
// interruptible: keep at most ONE in-flight worker rather than leaking a worker
// on every retry. Heartbeats read only the in-memory snapshot.
type Preparation struct {
	mu       sync.RWMutex
	snapshot Readiness
	cancel   context.CancelFunc
	stopped  chan struct{}
	refresh  chan struct{}
	updated  chan struct{}
	timeout  time.Duration
}

var preparations sync.Map

func StartPreparation(ctx context.Context, root string, prepare func(context.Context) (string, error)) *Preparation {
	return startPreparation(ctx, root, prepare, 10*time.Second, 30*time.Second)
}

func startPreparation(ctx context.Context, root string, prepare func(context.Context) (string, error), timeout, interval time.Duration) *Preparation {
	ctx, cancel := context.WithCancel(ctx)
	active, _ := ReadActiveRoot(root)
	p := &Preparation{snapshot: Readiness{State: "preparing", Path: active.Path, CheckedAt: time.Now().UTC()}, cancel: cancel, stopped: make(chan struct{}), refresh: make(chan struct{}, 1), updated: make(chan struct{}), timeout: timeout}
	preparations.Store(filepath.Clean(root), p)
	go func() {
		defer close(p.stopped)
		defer preparations.CompareAndDelete(filepath.Clean(root), p)
		for {
			checkCtx, cancel := context.WithTimeout(ctx, timeout)
			done := make(chan Readiness, 1)
			go func() {
				path, err := prepare(checkCtx)
				state := Readiness{State: "ready", Path: path, CheckedAt: time.Now().UTC()}
				if err != nil {
					state.State, state.Error = "unavailable", err.Error()
				}
				done <- state
			}()
			select {
			case state := <-done:
				p.store(state)
			case <-checkCtx.Done():
				previous := p.Snapshot()
				p.store(Readiness{State: "unavailable", Path: previous.Path, CheckedAt: time.Now().UTC(), Error: "Configured cache preparation timed out; check filesystem availability and account permissions."})
				// Do not start another worker while this call is stuck.
				select {
				case <-done:
				case <-ctx.Done():
					cancel()
					return
				}
			}
			cancel()
			timer := time.NewTimer(interval)
			select {
			case <-ctx.Done():
				timer.Stop()
				return
			case <-timer.C:
			case <-p.refresh:
				timer.Stop()
			}
		}
	}()
	return p
}

// Stop cancels the coordinator without waiting indefinitely for a stuck
// filesystem syscall. At most its one existing worker may still be unwinding.
func (p *Preparation) Stop() {
	p.cancel()
	<-p.stopped
}

func (p *Preparation) Snapshot() Readiness {
	p.mu.RLock()
	defer p.mu.RUnlock()
	return p.snapshot
}

func (p *Preparation) store(state Readiness) {
	p.mu.Lock()
	changed := p.snapshot.State != state.State || p.snapshot.Error != state.Error
	p.snapshot = state
	close(p.updated)
	p.updated = make(chan struct{})
	p.mu.Unlock()
	// Logging must not hold the snapshot lock used by heartbeat generation.
	if changed {
		if state.Error != "" {
			slog.Warn("configured cache unavailable; Agent remains online", "cache_path", state.Path, "err", state.Error)
		} else {
			slog.Info("configured cache readiness changed", "cache_path", state.Path, "state", state.State)
		}
	}
}

// CurrentReadiness does not access the filesystem. CLI-only operations without
// a service preparation loop retain their existing synchronous migration path.
func CurrentReadiness(root string) (Readiness, bool) {
	if value, ok := preparations.Load(filepath.Clean(root)); ok {
		return value.(*Preparation).Snapshot(), true
	}
	return Readiness{}, false
}

func RequireReady(root string) error {
	state, managed := CurrentReadiness(root)
	if managed && state.State != "ready" {
		if state.Error != "" {
			return errors.New(state.Error)
		}
		return errors.New("configured cache is still being prepared; retry after cache recovery completes")
	}
	return nil
}

// CheckReady coalesces task preflights into the service's one preparation
// worker. A filesystem that stalls during a backup preflight cannot accumulate
// an uninterruptible syscall for every queued backup or block task delivery.
func CheckReady(ctx context.Context, root string) error {
	if value, ok := preparations.Load(filepath.Clean(root)); ok {
		p := value.(*Preparation)
		p.mu.RLock()
		updated := p.updated
		p.mu.RUnlock()
		select {
		case p.refresh <- struct{}{}:
		default:
		}
		timer := time.NewTimer(p.timeout)
		defer timer.Stop()
		select {
		case <-updated:
			return RequireReady(root)
		case <-ctx.Done():
			return ctx.Err()
		case <-p.stopped:
			return errors.New("cache preparation stopped")
		case <-timer.C:
			return errors.New("configured cache read/write check timed out; check filesystem availability and account permissions")
		}
	}
	// CLI-only callers do not have a service loop. Their one check is bounded
	// as well; the service path above never creates a per-task probe worker.
	checkCtx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	done := make(chan error, 1)
	go func() {
		release, err := AcquireUsage(checkCtx, root)
		if err != nil {
			done <- err
			return
		}
		defer release()
		_, err = CheckWritableRoot(checkCtx, root)
		done <- err
	}()
	select {
	case err := <-done:
		return err
	case <-checkCtx.Done():
		return fmt.Errorf("configured cache read/write check did not complete: %w", checkCtx.Err())
	}
}
