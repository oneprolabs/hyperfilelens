// Package writebudget enforces byte capacity, independently of optional pacing.
package writebudget

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"sync"
	"time"
)

const MaxObjectBytes int64 = 1<<53 - 1

type Grant func(context.Context, int64, int64, bool) (int64, error)

type operation struct {
	bytes   int64
	control bool
	done    bool
}

// Broker is shared by every Kopia process in one execution. No balance survives
// an Agent restart; the control plane refuses a new runner for the old grant.
type Broker struct {
	mu         sync.Mutex
	listener   net.Listener
	server     *http.Server
	token      string
	grant      Grant
	sequence   int64
	balance    [2]int64
	consumed   int64
	operations map[string]operation
	uncertain  bool
	closed     bool
	failure    error
}

func Start(grant Grant) (*Broker, error) {
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return nil, err
	}
	secret := make([]byte, 32)
	if _, err := rand.Read(secret); err != nil {
		_ = listener.Close()
		return nil, err
	}
	b := &Broker{listener: listener, token: hex.EncodeToString(secret), grant: grant, operations: map[string]operation{}}
	b.server = &http.Server{Handler: b, ReadHeaderTimeout: time.Second, ReadTimeout: 5 * time.Second, WriteTimeout: 25 * time.Second, MaxHeaderBytes: 4096}
	go func() { _ = b.server.Serve(listener) }()
	return b, nil
}

func (b *Broker) Env(env map[string]string) map[string]string {
	result := make(map[string]string, len(env)+2)
	for k, v := range env {
		result[k] = v
	}
	result["HFL_WRITE_BUDGET_URL"] = "http://" + b.listener.Addr().String()
	result["HFL_WRITE_BUDGET_TOKEN"] = b.token
	result["HFL_WRITE_BUDGET_READ_ONLY"] = ""
	return result
}

func (b *Broker) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != "POST" || (r.URL.Path != "/reserve" && r.URL.Path != "/finish") ||
		subtle.ConstantTimeCompare([]byte(r.Header.Get("X-HFL-Write-Token")), []byte(b.token)) != 1 {
		http.Error(w, "unauthorized", http.StatusForbidden)
		return
	}
	var request struct {
		Operation string `json:"operation"`
		Bytes     int64  `json:"bytes"`
		Control   bool   `json:"control_write"`
		Success   bool   `json:"success"`
	}
	decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1024))
	if decoder.Decode(&request) != nil || decoder.Decode(new(any)) != io.EOF ||
		len(request.Operation) != 64 || request.Bytes <= 0 || request.Bytes > MaxObjectBytes {
		http.Error(w, "invalid request", http.StatusBadRequest)
		return
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.closed {
		http.Error(w, "execution closed", http.StatusForbidden)
		return
	}
	op, exists := b.operations[request.Operation]
	if exists && (op.bytes != request.Bytes || op.control != request.Control) {
		http.Error(w, "operation mismatch", http.StatusConflict)
		return
	}
	if r.URL.Path == "/finish" {
		if !exists {
			http.Error(w, "unknown operation", http.StatusConflict)
			return
		}
		if !request.Success {
			b.uncertain = true
		}
		// Keep only in-flight entries; completed operations are not reused by
		// Kopia. A replayed reserve is conservatively charged again.
		delete(b.operations, request.Operation)
		w.WriteHeader(http.StatusNoContent)
		return
	}
	if !exists {
		lane := 0
		if request.Control {
			lane = 1
		}
		if b.balance[lane] < request.Bytes {
			minimum := request.Bytes - b.balance[lane]
			n, err := b.grant(r.Context(), b.sequence+1, minimum, request.Control)
			if err != nil {
				b.failure = err
				http.Error(w, err.Error(), http.StatusForbidden)
				return
			}
			if n < minimum || n > MaxObjectBytes-b.balance[lane] {
				b.failure = errors.New("STORAGE.WRITE_BUDGET_UNAVAILABLE")
				http.Error(w, b.failure.Error(), http.StatusServiceUnavailable)
				return
			}
			b.sequence++
			b.balance[lane] += n
		}
		b.balance[lane] -= request.Bytes
		b.consumed += request.Bytes
		b.operations[request.Operation] = operation{bytes: request.Bytes, control: request.Control}
	}
	w.WriteHeader(http.StatusNoContent)
}

// Close must run after all child processes have been stopped and reaped.
// A missing finish acknowledgement is uncertain, never a capacity refund.
func (b *Broker) Close() (consumed int64, uncertain bool) {
	b.mu.Lock()
	b.closed = true
	consumed, uncertain = b.consumed, b.uncertain || len(b.operations) > 0
	b.mu.Unlock()
	_ = b.server.Close()
	return
}

func (b *Broker) Failure() error {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.failure
}

func (b *Broker) Settlement() (int64, bool) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.consumed, b.uncertain || len(b.operations) > 0
}
