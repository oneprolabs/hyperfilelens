package engine

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/url"
	"os/exec"
	"strings"
	"time"

	"hyperfilelens/agent/internal/platform/tlsclient"
	"hyperfilelens/agent/internal/writebudget"
)

type writeBudgetContextKey struct{}
type writeBudgetReadOnlyContextKey struct{}
type writeBudgetRunnerContextKey struct{}

func repositoryWriteBudgetEnv(ctx context.Context, env map[string]string) map[string]string {
	if broker, ok := ctx.Value(writeBudgetContextKey{}).(*writebudget.Broker); ok {
		return broker.Env(env)
	}
	result := make(map[string]string, len(env))
	for k, v := range env {
		if !strings.HasPrefix(k, "HFL_WRITE_BUDGET_") {
			result[k] = v
		}
	}
	// process.Run merges with os.Environ: explicit empties also clear inherited
	// coordinator addresses, rather than merely deleting map entries.
	result["HFL_WRITE_BUDGET_URL"] = ""
	result["HFL_WRITE_BUDGET_TOKEN"] = ""
	result["HFL_WRITE_BUDGET_READ_ONLY"] = ""
	if ctx.Value(writeBudgetReadOnlyContextKey{}) == true {
		result["HFL_WRITE_BUDGET_READ_ONLY"] = "1"
		result["KOPIA_DISABLE_REPOSITORY_LOG"] = "true"
	}
	return result
}

var (
	errWriteBudgetProbeFailed  = errors.New("repository write budget capability check failed")
	errWriteBudgetProbeTimeout = errors.New("repository write budget capability check timed out")
)

func probeRepositoryWriteBudget(ctx context.Context, binary string, timeout time.Duration) error {
	probeCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	started := time.Now()
	output, err := exec.CommandContext(probeCtx, binary, "--help").CombinedOutput()
	if ctx.Err() != nil {
		return ctx.Err()
	}
	// An unsuccessful invocation provides no evidence about capabilities.
	// Do not expose CLI output: startup diagnostics can contain private data.
	if errors.Is(probeCtx.Err(), context.DeadlineExceeded) {
		slog.WarnContext(ctx, "kopia_write_budget_probe_timed_out", "elapsed", time.Since(started))
		return errWriteBudgetProbeTimeout
	}
	if err != nil {
		var exit *exec.ExitError
		exitCode := -1
		if errors.As(err, &exit) {
			exitCode = exit.ExitCode()
		}
		slog.WarnContext(ctx, "kopia_write_budget_probe_failed", "elapsed", time.Since(started), "exit_code", exitCode)
		return errWriteBudgetProbeFailed
	}
	if !bytes.Contains(output, []byte("hfl-write-budget-v1")) {
		return errors.New("AGENT_UPGRADE_REQUIRED")
	}
	return nil
}

// One endpoint is issued at authenticated task delivery. The URL destination
// always comes from this Agent's configuration, never a task-supplied host.
func (e *Engine) startRepositoryWriteBudget(ctx context.Context, raw any) (context.Context, *writebudget.Broker, func(), error) {
	if raw == nil {
		return ctx, nil, func() {}, nil
	}
	binary, err := e.kopiaBin(ctx)
	if err != nil {
		if ctx.Err() != nil {
			return ctx, nil, nil, ctx.Err()
		}
		slog.WarnContext(ctx, "kopia_write_budget_probe_binary_unavailable")
		return ctx, nil, nil, errWriteBudgetProbeFailed
	}
	if err := probeRepositoryWriteBudget(ctx, binary, 15*time.Second); err != nil {
		return ctx, nil, nil, err
	}
	values, ok := raw.(map[string]any)
	if !ok {
		return ctx, nil, nil, errors.New("invalid repository write budget")
	}
	if values["read_only"] == true {
		return context.WithValue(ctx, writeBudgetReadOnlyContextKey{}, true), nil, func() {}, nil
	}
	path, token := stringValue(values["path"]), stringValue(values["token"])
	if !strings.HasPrefix(path, "/api/v1/storage/write-budgets/") || !strings.HasSuffix(path, "/") ||
		len(path) != len("/api/v1/storage/write-budgets/")+37 || len(token) != 64 {
		return ctx, nil, nil, errors.New("invalid repository write budget")
	}
	base, err := url.Parse(e.current().APIBaseURL)
	if err != nil || base.Host == "" || base.User != nil || base.RawQuery != "" || base.Fragment != "" {
		return ctx, nil, nil, errors.New("invalid control-plane URL")
	}
	ip := net.ParseIP(base.Hostname())
	if base.Scheme != "https" && !(base.Scheme == "http" && (base.Hostname() == "localhost" || ip != nil && ip.IsLoopback())) {
		return ctx, nil, nil, errors.New("write budget requires HTTPS")
	}
	base.Path, base.RawPath = path, ""
	runner := make([]byte, 16)
	if _, err := rand.Read(runner); err != nil {
		return ctx, nil, nil, err
	}
	// UUID text, used only as a single-use process incarnation, not authority.
	hexID := hex.EncodeToString(runner)
	runnerID := hexID[:8] + "-" + hexID[8:12] + "-" + hexID[12:16] + "-" + hexID[16:20] + "-" + hexID[20:]
	client := &http.Client{Timeout: 20 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	if tlsclient.InsecureTLSEnabled() {
		client.Transport = tlsclient.Transport()
	}
	call := func(callCtx context.Context, data map[string]any) (map[string]any, error) {
		data["runner_id"] = runnerID
		body, _ := json.Marshal(data)
		// Retry an unknown response with exactly the same sequence/payload.
		for attempt := 0; attempt < 2; attempt++ {
			req, err := http.NewRequestWithContext(callCtx, "POST", base.String(), bytes.NewReader(body))
			if err != nil {
				return nil, err
			}
			cfg := e.current()
			req.Header.Set("Authorization", "Bearer "+token)
			req.Header.Set("Content-Type", "application/json")
			req.Header.Set("X-Node-ID", cfg.NodeID)
			req.Header.Set("X-Node-Token", cfg.NodeToken)
			req.Header.Set("X-Org-Key", cfg.OrgKey)
			response, err := client.Do(req)
			if err != nil {
				if callCtx.Err() != nil {
					break
				}
				continue
			}
			var result map[string]any
			decoder := json.NewDecoder(io.LimitReader(response.Body, 65537))
			decoder.UseNumber()
			decodeErr := decoder.Decode(&result)
			_ = response.Body.Close()
			if response.StatusCode == 200 && decodeErr == nil {
				return result, nil
			}
			if response.StatusCode == 403 || response.StatusCode == 409 {
				code := stringValue(result["code"])
				switch code {
				case "STORAGE.WRITE_BUDGET_EXCEEDED":
					return nil, writeBudgetExceeded{scope: stringValue(result["limit_scope"])}
				case "STORAGE.WRITE_BUDGET_RESERVED", "STORAGE.WRITE_BUDGET_RECONCILING",
					"STORAGE.WRITE_BUDGET_EXECUTION_CLOSED", "STORAGE.WRITE_BUDGET_UNAUTHORIZED", "STORAGE.WRITE_BUDGET_UNSETTLED":
					return nil, errors.New(code)
				}
				return nil, errors.New("STORAGE.WRITE_BUDGET_EXECUTION_CLOSED")
			}
		}
		return nil, errors.New("STORAGE.WRITE_BUDGET_UNAVAILABLE")
	}
	if _, err := call(ctx, map[string]any{"action": "start"}); err != nil {
		return ctx, nil, nil, err
	}
	broker, err := writebudget.Start(func(callCtx context.Context, sequence, minimum int64, control bool) (int64, error) {
		result, err := call(callCtx, map[string]any{"action": "reserve", "sequence": sequence, "minimum_bytes": minimum, "control_write": control})
		if err != nil {
			return 0, err
		}
		n, ok := result["granted_bytes"].(json.Number)
		if !ok {
			return 0, errors.New("STORAGE.WRITE_BUDGET_UNAVAILABLE")
		}
		amount, err := n.Int64()
		if err != nil {
			return 0, errors.New("STORAGE.WRITE_BUDGET_UNAVAILABLE")
		}
		return amount, nil
	})
	if err != nil {
		return ctx, nil, nil, err
	}
	closeExecution := func() {
		consumed, uncertain := broker.Close()
		settleCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
		defer cancel()
		_, _ = call(settleCtx, map[string]any{"action": "settle", "consumed_bytes": consumed, "uncertain": uncertain})
		// Failure retains the full server-side grant. No local-only refund.
	}
	ctx = context.WithValue(ctx, writeBudgetRunnerContextKey{}, runnerID)
	return context.WithValue(ctx, writeBudgetContextKey{}, broker), broker, closeExecution, nil
}

type writeBudgetExceeded struct{ scope string }

func (writeBudgetExceeded) Error() string { return "STORAGE.WRITE_BUDGET_EXCEEDED" }

func writeBudgetFailure(err error, result map[string]any) Result {
	if result == nil {
		result = map[string]any{}
	}
	result["error_code"] = err.Error()
	message := "Repository write capacity could not be authorized. Try again later."
	switch err.Error() {
	case "STORAGE.WRITE_BUDGET_EXCEEDED":
		message = "The repository or its owner's storage limit has been reached. Free space or increase the limit before retrying."
		var exceeded writeBudgetExceeded
		if errors.As(err, &exceeded) {
			switch exceeded.scope {
			case "repository":
				message = "The repository's configured storage limit has been reached. Review the repository settings or free space before retrying."
			case "repository_owner":
				message = "The repository owner's storage limit has been reached. Review the owner's storage usage before retrying."
			case "repository_and_owner":
				message = "Both the repository's configured storage limit and its owner's storage limit have been reached. Review both limits before retrying."
			}
		}
	case "STORAGE.WRITE_BUDGET_RESERVED":
		message = "Storage capacity is reserved by other tasks. Wait for them to finish, then retry."
	case "STORAGE.WRITE_BUDGET_RECONCILING":
		message = "Repository usage is being reconciled. Try again after current tasks finish."
	case "STORAGE.WRITE_BUDGET_UNSETTLED":
		message = "Previous repository writes remain unconfirmed. Contact your administrator to reconcile storage usage."
	case "STORAGE.WRITE_BUDGET_EXECUTION_CLOSED", "STORAGE.WRITE_BUDGET_UNAUTHORIZED":
		message = "Repository write authorization is no longer active."
	case errWriteBudgetProbeTimeout.Error():
		result["error_code"] = "STORAGE.WRITE_BUDGET_UNAVAILABLE"
		message = "The Kopia capability check for repository write budgets timed out. Retry the operation."
	case errWriteBudgetProbeFailed.Error():
		result["error_code"] = "STORAGE.WRITE_BUDGET_UNAVAILABLE"
		message = "Could not verify Kopia support for repository write budgets. Check that the Agent can run Kopia, then retry."
	case "AGENT_UPGRADE_REQUIRED":
		message = "Upgrade Kopia to support repository write budgets."
	}
	return Result{Status: "failed", Result: result, Error: message}
}
