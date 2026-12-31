package engine

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"

	"hyperfilelens/agent/internal/model"
)

func TestRepositoryWriteBudgetUsesConfiguredPlaneAndSettles(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("shell fixture")
	}
	bin := filepath.Join(t.TempDir(), "kopia")
	if err := os.WriteFile(bin, []byte("#!/bin/sh\necho hfl-write-budget-v1\n"), 0700); err != nil {
		t.Fatal(err)
	}
	const path = "/api/v1/storage/write-budgets/550e8400-e29b-41d4-a716-446655440000/"
	var mu sync.Mutex
	var actions []string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != path || r.Header.Get("X-Node-Token") != "node-secret" || r.Header.Get("Authorization") != "Bearer "+strings.Repeat("a", 64) {
			t.Error("authority or endpoint mismatch")
			w.WriteHeader(403)
			return
		}
		var body map[string]any
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Error(err)
		}
		mu.Lock()
		actions = append(actions, stringValue(body["action"]))
		mu.Unlock()
		_ = json.NewEncoder(w).Encode(map[string]any{"started": true, "settled": true, "sequence": 1, "granted_bytes": 128})
	}))
	defer server.Close()
	e := New(staticConfigProvider{cfg: &model.AgentConfig{KopiaPath: bin, APIBaseURL: server.URL, NodeID: "42", NodeToken: "node-secret", OrgKey: "tenant"}})
	ctx, broker, closeExecution, err := e.startRepositoryWriteBudget(context.Background(), map[string]any{"path": path, "token": strings.Repeat("a", 64)})
	if err != nil {
		t.Fatal(err)
	}
	if repositoryWriteBudgetEnv(ctx, nil)["HFL_WRITE_BUDGET_TOKEN"] == "" || broker == nil {
		t.Fatal("budget missing from process environment")
	}
	closeExecution()
	mu.Lock()
	defer mu.Unlock()
	if len(actions) != 2 || actions[0] != "start" || actions[1] != "settle" {
		t.Fatalf("unexpected actions: %v", actions)
	}
}

func TestRepositoryWriteBudgetDoesNotInheritForeignEnvironment(t *testing.T) {
	env := repositoryWriteBudgetEnv(context.Background(), map[string]string{
		"HFL_WRITE_BUDGET_URL": "http://foreign", "HFL_WRITE_BUDGET_TOKEN": "foreign", "OTHER": "value",
	})
	if env["HFL_WRITE_BUDGET_URL"] != "" || env["HFL_WRITE_BUDGET_TOKEN"] != "" || env["OTHER"] != "value" {
		t.Fatal("inherited quota coordinator was trusted")
	}
}

func TestRepositoryWriteBudgetReadOnlyDoesNotContactControlPlane(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("shell fixture")
	}
	bin := filepath.Join(t.TempDir(), "kopia")
	if err := os.WriteFile(bin, []byte("#!/bin/sh\necho hfl-write-budget-v1\n"), 0700); err != nil {
		t.Fatal(err)
	}
	e := New(staticConfigProvider{cfg: &model.AgentConfig{KopiaPath: bin}})
	ctx, broker, closeExecution, err := e.startRepositoryWriteBudget(context.Background(), map[string]any{"read_only": true})
	if err != nil {
		t.Fatal(err)
	}
	defer closeExecution()
	env := repositoryWriteBudgetEnv(ctx, nil)
	if broker != nil || env["HFL_WRITE_BUDGET_READ_ONLY"] != "1" || env["KOPIA_DISABLE_REPOSITORY_LOG"] != "true" {
		t.Fatal("restore acquired write capacity or retained repository log writes")
	}
}

func TestRepositoryWriteBudgetTerminalResultContainsClosureReceipt(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("shell fixture")
	}
	bin := filepath.Join(t.TempDir(), "kopia")
	if err := os.WriteFile(bin, []byte("#!/bin/sh\necho hfl-write-budget-v1\n"), 0700); err != nil {
		t.Fatal(err)
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		if body["action"] == "settle" {
			// Simulate an unavailable settlement endpoint. The ordinary task
			// result protocol must still carry the positive closure evidence.
			w.WriteHeader(503)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]bool{"started": true})
	}))
	defer server.Close()
	e := New(staticConfigProvider{cfg: &model.AgentConfig{
		KopiaPath: bin, APIBaseURL: server.URL, NodeID: "42", NodeToken: "test", OrgKey: "tenant",
	}})
	out := e.Run(context.Background(), Command{ID: "test", Kind: "agent.ping", Payload: map[string]any{
		"write_budget": map[string]any{
			"path":  "/api/v1/storage/write-budgets/550e8400-e29b-41d4-a716-446655440000/",
			"token": strings.Repeat("a", 64),
		},
	}}, nil)
	receipt, ok := out.Result["repository_write_budget"].(map[string]any)
	if !ok || receipt["consumed_bytes"] != int64(0) || receipt["uncertain"] != false || receipt["runner_id"] == "" {
		t.Fatalf("missing closure receipt after settlement outage: %#v", out)
	}
}

func TestRepositoryWriteBudgetProbeRejectsFailedOrUnsupportedKopia(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("shell fixture")
	}
	for _, tc := range []struct {
		name, script, code, message string
	}{
		{"failed", "echo 'hfl-write-budget-v1 private diagnostic' >&2; exit 1", "STORAGE.WRITE_BUDGET_UNAVAILABLE", "Could not verify Kopia support"},
		{"unsupported", "echo 'another help flag'", "AGENT_UPGRADE_REQUIRED", "Upgrade Kopia"},
		{"missing", "", "STORAGE.WRITE_BUDGET_UNAVAILABLE", "Could not verify Kopia support"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			bin := filepath.Join(t.TempDir(), "kopia")
			if tc.script != "" {
				if err := os.WriteFile(bin, []byte("#!/bin/sh\n"+tc.script+"\n"), 0700); err != nil {
					t.Fatal(err)
				}
			}
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				t.Error("repository budget was requested without positive capability evidence")
				w.WriteHeader(http.StatusForbidden)
			}))
			defer server.Close()
			e := New(staticConfigProvider{cfg: &model.AgentConfig{KopiaPath: bin, APIBaseURL: server.URL}})
			out := e.Run(t.Context(), Command{ID: "test", Kind: "agent.ping", Payload: map[string]any{
				"write_budget": map[string]any{
					"path":  "/api/v1/storage/write-budgets/550e8400-e29b-41d4-a716-446655440000/",
					"token": strings.Repeat("a", 64),
				},
			}}, nil)
			if out.Status != "failed" || out.Result["error_code"] != tc.code || !strings.Contains(out.Error, tc.message) || strings.Contains(out.Error, "private diagnostic") {
				t.Fatalf("unexpected probe failure: %#v", out)
			}
		})
	}
}

func TestRepositoryWriteBudgetProbeTimeoutIsNotAnUpgrade(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("shell fixture")
	}
	bin := filepath.Join(t.TempDir(), "kopia")
	if err := os.WriteFile(bin, []byte("#!/bin/sh\necho 'hfl-write-budget-v1'\nexec sleep 30\n"), 0700); err != nil {
		t.Fatal(err)
	}
	err := probeRepositoryWriteBudget(t.Context(), bin, 100*time.Millisecond)
	if !errors.Is(err, errWriteBudgetProbeTimeout) {
		t.Fatalf("expected capability check timeout, got %v", err)
	}
	out := writeBudgetFailure(err, nil)
	if out.Status != "failed" || out.Result["error_code"] != "STORAGE.WRITE_BUDGET_UNAVAILABLE" || !strings.Contains(out.Error, "timed out") {
		t.Fatalf("unexpected timeout result: %#v", out)
	}
}
