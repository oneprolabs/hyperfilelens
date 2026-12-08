package app

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"runtime"
	"strings"

	"github.com/gorilla/websocket"
	"path/filepath"
	"testing"
	"time"

	"hyperfilelens/agent/internal/infra/config"
	"hyperfilelens/agent/internal/infra/kopialayout"
	"hyperfilelens/agent/internal/model"
)

func TestAgentAndProxyStartupSurviveCachePreparationFailures(t *testing.T) {
	for _, role := range []model.Role{model.RoleAgent, model.RoleProxy} {
		for _, failure := range []string{"file-conflict", "corrupt-manifest", "layout-migration", "relocation-recovery"} {
			t.Run(string(role)+"/"+failure, func(t *testing.T) {
				root := t.TempDir()
				t.Setenv("HFL_AGENT_HOME", "")
				t.Setenv("HFL_INSTALLATION_MODE", "system")
				t.Setenv("HFL_WSS_URL", "")
				bin, err := os.Executable()
				if err != nil {
					t.Fatal(err)
				}
				store, err := config.NewStore(t.Context(), config.LoadOptions{Overrides: config.Overrides{DataDir: root, KopiaPath: bin, Role: role}})
				if err != nil {
					t.Fatal(err)
				}
				write := func(path string, data []byte) {
					t.Helper()
					if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
						t.Fatal(err)
					}
					if err := os.WriteFile(path, data, 0o600); err != nil {
						t.Fatal(err)
					}
				}
				parent := filepath.Join(root, "configured-parent")
				manifest := filepath.Join(root, "data", "kopia", "cache-management", "active.json")
				raw, _ := json.Marshal(kopialayout.ActiveRoot{Path: filepath.Join(parent, "cache"), Generation: 1, ParentIdentity: "old-device"})
				switch failure {
				case "file-conflict":
					write(parent, []byte("retain"))
				case "corrupt-manifest":
					raw = []byte("invalid manifest")
				case "layout-migration":
					write(kopialayout.StatePath(root), []byte("invalid migration"))
				case "relocation-recovery":
					write(kopialayout.StatePath(root), []byte(`{"version":1,"status":"completed","entries":{}}`))
					write(filepath.Join(filepath.Dir(manifest), "relocation.json"), []byte("invalid relocation"))
				}
				write(manifest, raw)
				if err := Setup(t.Context(), store.Current()); err != nil {
					t.Fatal("cache failure blocked environment setup", err)
				}
				ctx, cancel := context.WithCancel(t.Context())
				defer cancel()
				a := New(store)
				if err := a.Startup(ctx); err != nil {
					t.Fatal("cache failure blocked service startup", err)
				}
				defer a.Shutdown(context.Background())
				deadline := time.Now().Add(3 * time.Second)
				for a.cachePreparation.Snapshot().State != "unavailable" && time.Now().Before(deadline) {
					time.Sleep(time.Millisecond)
				}
				cache := a.heartbeatPayload()["cache_status"].(map[string]any)
				readiness := cache["readiness"].(kopialayout.Readiness)
				if readiness.State != "unavailable" || readiness.Error == "" || a.db == nil || a.wire == nil {
					t.Fatalf("service lost its control plane or concrete cache failure: %+v", readiness)
				}
				after, _ := os.ReadFile(manifest)
				if string(after) != string(raw) {
					t.Fatal("startup changed the configured cache path")
				}
			})
		}
	}
}

// Exercise a real control connection, not just Startup returning nil. The fake
// peer and cache are isolated; no development node or enrollment is touched.
func TestAgentAndProxyConnectAndReportCacheFailure(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("uses an inert Unix true executable as a Kopia fixture")
	}
	for _, role := range []model.Role{model.RoleAgent, model.RoleProxy} {
		t.Run(string(role), func(t *testing.T) {
			root := t.TempDir()
			bin, err := exec.LookPath("true")
			if err != nil {
				t.Fatal(err)
			}
			t.Setenv("HFL_AGENT_HOME", "")
			t.Setenv("HFL_INSTALLATION_MODE", "system")
			observed := make(chan map[string]any, 1)
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != "/ws/node/agent/" {
					http.NotFound(w, r)
					return
				}
				upgrader := websocket.Upgrader{}
				conn, err := upgrader.Upgrade(w, r, nil)
				if err != nil {
					return
				}
				defer conn.Close()
				_ = conn.SetReadDeadline(time.Now().Add(10 * time.Second))
				for {
					var frame struct {
						Type    string         `json:"type"`
						Payload map[string]any `json:"payload"`
					}
					if err := conn.ReadJSON(&frame); err != nil {
						return
					}
					if frame.Type == "heartbeat" && frame.Payload["cache_status"] != nil {
						select {
						case observed <- frame.Payload:
						default:
						}
					}
				}
			}))
			defer server.Close()
			cache := filepath.Join(root, "cache")
			if err := os.WriteFile(cache, []byte("not a directory"), 0o600); err != nil {
				t.Fatal(err)
			}
			store, err := config.NewStore(t.Context(), config.LoadOptions{Overrides: config.Overrides{
				DataDir: root, KopiaPath: bin, Role: role,
				NodeID: "42", NodeToken: "hfln_isolated_test_fixture",
				WSSURL: "ws" + strings.TrimPrefix(server.URL, "http") + "/ws/node/agent/", APIBaseURL: server.URL,
			}})
			if err != nil {
				t.Fatal(err)
			}
			ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
			defer cancel()
			done := make(chan error, 1)
			go func() { done <- New(store).Run(ctx) }()
			select {
			case payload := <-observed:
				status := payload["cache_status"].(map[string]any)["readiness"].(map[string]any)
				if status["state"] != "unavailable" && status["state"] != "preparing" {
					t.Fatalf("control plane lost cache readiness: %#v", status)
				}
			case err := <-done:
				t.Fatalf("Agent exited instead of connecting: %v", err)
			case <-ctx.Done():
				t.Fatal("Agent did not connect and report cache failure", ctx.Err())
			}
			cancel()
			select {
			case <-done:
			case <-time.After(3 * time.Second):
				t.Fatal("Agent shutdown was blocked by cache failure")
			}
		})
	}
}
