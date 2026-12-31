package engine

import (
	"context"
	"errors"
	"log/slog"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

const (
	kopiaWriteBudgetProbeTimeout = 30 * time.Second
	// An overwrite in the same filesystem clock tick may keep the same
	// change time. Do not retain a probe started with very recent metadata.
	kopiaFileChangeQuietPeriod = 2 * time.Second
)

const (
	probeExecutableUnavailable kopiaWriteBudgetProbeError = "executable_unavailable"
	probeStartFailed           kopiaWriteBudgetProbeError = "start_failed"
	probeExitFailed            kopiaWriteBudgetProbeError = "exit_failed"
	probeTimedOut              kopiaWriteBudgetProbeError = "timeout"
	probeBinaryChanged         kopiaWriteBudgetProbeError = "binary_changed"
)

type kopiaWriteBudgetProbeError string

func (e kopiaWriteBudgetProbeError) Error() string {
	if e == probeTimedOut {
		return "STORAGE.WRITE_BUDGET_PROBE_TIMEOUT"
	}
	return "STORAGE.WRITE_BUDGET_PROBE_FAILED"
}

func (e kopiaWriteBudgetProbeError) message() string {
	switch e {
	case probeTimedOut:
		return "Kopia took too long to verify repository write budget support. Try again later."
	case probeExecutableUnavailable, probeStartFailed:
		return "Kopia could not be started to verify repository write budget support. Check the Agent logs and try again."
	case probeBinaryChanged:
		return "Kopia changed during the repository write budget check. Try again once the installation is stable."
	default:
		return "Kopia failed to verify repository write budget support. Check the Agent logs and try again."
	}
}

var errKopiaWriteBudgetUnsupported = errors.New("AGENT_UPGRADE_REQUIRED")

type writeBudgetKopiaBinaryKey struct{}

type kopiaWriteBudgetBinary struct {
	path     string
	identity kopiaFileIdentity
}

type kopiaFileIdentity struct {
	info       os.FileInfo
	changeTime time.Time
}

func kopiaBinaryIdentity(path string) kopiaFileIdentity {
	info, err := os.Stat(path)
	if err != nil || !info.Mode().IsRegular() {
		return kopiaFileIdentity{}
	}
	return kopiaFileMetadata(path, info)
}

func (id kopiaFileIdentity) hasChangeTime() bool {
	return id.info != nil && !id.changeTime.IsZero()
}

func (id kopiaFileIdentity) reusableAt(now time.Time) bool {
	return id.hasChangeTime() && now.Sub(id.changeTime) >= kopiaFileChangeQuietPeriod
}

func (id kopiaFileIdentity) matches(other kopiaFileIdentity) bool {
	a, b := id.info, other.info
	return a != nil && b != nil && a.Size() == b.Size() && a.Mode() == b.Mode() &&
		a.ModTime().Equal(b.ModTime()) && os.SameFile(a, b) &&
		(id.changeTime.IsZero() || id.changeTime.Equal(other.changeTime))
}

func (b kopiaWriteBudgetBinary) changed() bool {
	return b.identity.info != nil && !b.identity.matches(kopiaBinaryIdentity(b.path))
}

type kopiaWriteBudgetProbe struct {
	binary      kopiaWriteBudgetBinary
	ctx         context.Context
	started     time.Time
	done        chan struct{}
	cancel      context.CancelFunc
	waiters     int
	err         error
	reusable    bool
	timeoutOnce sync.Once
}

func (p *kopiaWriteBudgetProbe) timeout() error {
	p.timeoutOnce.Do(func() { reportKopiaWriteBudgetProbeFailure(p.started, probeTimedOut) })
	return probeTimedOut
}

type kopiaWriteBudgetProbeCache struct {
	mu      sync.Mutex
	current *kopiaWriteBudgetProbe // At most the current executable's successful result is retained.
	help    func(context.Context, string) (string, error)
	wallNow func() time.Time // Optional clock for filesystem timestamp comparisons in tests.
}

// WebSocket tasks use a new Engine per command, so the probe must be shared
// across Engines. It contains no repository or budget authorization state.
var writeBudgetCapabilities = kopiaWriteBudgetProbeCache{help: kopiaWriteBudgetHelp}

func (c *kopiaWriteBudgetProbeCache) check(ctx context.Context, path string) (kopiaWriteBudgetBinary, error) {
	started := time.Now()
	if err := ctx.Err(); err != nil {
		return kopiaWriteBudgetBinary{}, err
	}
	absolute, err := filepath.Abs(path)
	if err != nil {
		return kopiaWriteBudgetBinary{}, reportKopiaWriteBudgetProbeFailure(started, probeExecutableUnavailable)
	}
	bin := kopiaWriteBudgetBinary{path: absolute, identity: kopiaBinaryIdentity(absolute)}
	if err := ctx.Err(); err != nil {
		return kopiaWriteBudgetBinary{}, err
	}

	c.mu.Lock()
	entry := c.current
	if entry == nil || entry.binary.path != bin.path ||
		!entry.binary.identity.hasChangeTime() || !entry.binary.identity.matches(bin.identity) {
		// A shared probe is owned by its active callers, not by whichever
		// task first reached it. Each caller can still leave on its own deadline.
		now := time.Now
		if c.wallNow != nil {
			now = c.wallNow
		}
		probeCtx, cancel := context.WithTimeout(context.Background(), kopiaWriteBudgetProbeTimeout)
		entry = &kopiaWriteBudgetProbe{
			binary: bin, ctx: probeCtx, started: time.Now(), done: make(chan struct{}), cancel: cancel,
			reusable: bin.identity.reusableAt(now()),
		}
		c.current = entry
		go c.run(entry)
	}
	entry.waiters++
	c.mu.Unlock()
	defer c.release(entry)

	select {
	case <-ctx.Done():
		return kopiaWriteBudgetBinary{}, ctx.Err()
	case <-entry.ctx.Done():
		// CommandContext cannot interrupt every part of process startup or
		// cleanup. The caller does not have to wait for the subprocess to exit.
		if err := ctx.Err(); err != nil {
			return kopiaWriteBudgetBinary{}, err
		}
		select {
		case <-entry.done: // Normal completion publishes the result before canceling entry.ctx.
		default:
			return kopiaWriteBudgetBinary{}, entry.timeout()
		}
	case <-entry.done:
	}
	if err := ctx.Err(); err != nil {
		return kopiaWriteBudgetBinary{}, err
	}
	if entry.err != nil {
		return kopiaWriteBudgetBinary{}, entry.err
	}
	if bin.changed() {
		return kopiaWriteBudgetBinary{}, reportKopiaWriteBudgetProbeFailure(started, probeBinaryChanged)
	}
	return bin, ctx.Err()
}

func (c *kopiaWriteBudgetProbeCache) release(entry *kopiaWriteBudgetProbe) {
	c.mu.Lock()
	defer c.mu.Unlock()
	entry.waiters--
	if entry.waiters == 0 && entry.cancel != nil {
		// Keep a timed-out flight registered until it actually exits, so new
		// callers do not pile up more stuck starts for the same executable.
		if errors.Is(entry.ctx.Err(), context.DeadlineExceeded) {
			return
		}
		entry.cancel()
		if c.current == entry {
			c.current = nil
		}
	}
}

func (c *kopiaWriteBudgetProbeCache) run(entry *kopiaWriteBudgetProbe) {
	ctx, bin := entry.ctx, entry.binary
	output, err := c.help(ctx, bin.path)
	changed := err == nil && ctx.Err() == nil && bin.changed()
	switch {
	case errors.Is(ctx.Err(), context.DeadlineExceeded):
		err = entry.timeout()
	case ctx.Err() != nil:
		err = ctx.Err()
	case err != nil:
		var exit *exec.ExitError
		if errors.As(err, &exit) || errors.Is(err, exec.ErrWaitDelay) {
			err = reportKopiaWriteBudgetProbeFailure(entry.started, probeExitFailed)
		} else {
			err = reportKopiaWriteBudgetProbeFailure(entry.started, probeStartFailed)
		}
	case changed:
		err = reportKopiaWriteBudgetProbeFailure(entry.started, probeBinaryChanged)
	case !strings.Contains(output, "hfl-write-budget-v1"):
		err = errKopiaWriteBudgetUnsupported
	}

	c.mu.Lock()
	defer c.mu.Unlock()
	entry.err = err
	if c.current == entry && (err != nil || !entry.reusable) {
		c.current = nil
	}
	close(entry.done)
	entry.cancel()
	entry.cancel = nil
}

func kopiaWriteBudgetHelp(ctx context.Context, path string) (string, error) {
	cmd := exec.CommandContext(ctx, path, "--help")
	// Do not wait indefinitely for inherited stdout/stderr pipes after killing Kopia.
	cmd.WaitDelay = time.Second
	output, err := cmd.CombinedOutput()
	return string(output), err
}

func reportKopiaWriteBudgetProbeFailure(started time.Time, reason kopiaWriteBudgetProbeError) error {
	// Do not report command output, paths or raw execution errors.
	slog.Warn("Kopia write budget capability check failed", "reason", string(reason), "duration_ms", time.Since(started).Milliseconds())
	return reason
}
