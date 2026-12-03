package writebudget

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"sync"
	"testing"
)

func request(t *testing.T, b *Broker, path, id string, n int64, control, success bool) int {
	t.Helper()
	data, _ := json.Marshal(map[string]any{"operation": id, "bytes": n, "control_write": control, "success": success})
	req, _ := http.NewRequest("POST", "http://"+b.listener.Addr().String()+path, bytes.NewReader(data))
	req.Header.Set("X-HFL-Write-Token", b.token)
	res, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	_ = res.Body.Close()
	return res.StatusCode
}

func TestHFLWriteBudgetSharedBalanceAndSettlement(t *testing.T) {
	calls := 0
	b, err := Start(func(context.Context, int64, int64, bool) (int64, error) { calls++; return 128, nil })
	if err != nil {
		t.Fatal(err)
	}
	id := strings.Repeat("a", 64)
	if request(t, b, "/reserve", id, 20, false, false) != 204 {
		t.Fatal("reserve failed")
	}
	if request(t, b, "/reserve", id, 20, false, false) != 204 {
		t.Fatal("replay failed")
	}
	if request(t, b, "/finish", id, 20, false, true) != 204 {
		t.Fatal("finish failed")
	}
	used, unknown := b.Close()
	if calls != 1 || used != 20 || unknown {
		t.Fatalf("calls=%v used=%v uncertain=%v", calls, used, unknown)
	}
}

func TestHFLWriteBudgetFailureAndUnfinishedUploadRetained(t *testing.T) {
	b, err := Start(func(context.Context, int64, int64, bool) (int64, error) {
		return 0, errors.New("STORAGE.WRITE_BUDGET_EXCEEDED")
	})
	if err != nil {
		t.Fatal(err)
	}
	if request(t, b, "/reserve", strings.Repeat("b", 64), 20, false, false) != 403 {
		t.Fatal("quota bypass")
	}
	used, unknown := b.Close()
	if used != 0 || unknown || b.Failure() == nil {
		t.Fatal("invalid denial accounting")
	}
	b, err = Start(func(context.Context, int64, int64, bool) (int64, error) { return 128, nil })
	if err != nil {
		t.Fatal(err)
	}
	request(t, b, "/reserve", strings.Repeat("c", 64), 20, false, false)
	used, unknown = b.Close()
	if used != 20 || !unknown {
		t.Fatal("missing completion refunded bytes")
	}
}

func TestHFLWriteBudgetControlLaneCannotFundData(t *testing.T) {
	var lanes []bool
	b, err := Start(func(_ context.Context, _ int64, _ int64, control bool) (int64, error) {
		lanes = append(lanes, control)
		return 128, nil
	})
	if err != nil {
		t.Fatal(err)
	}
	request(t, b, "/reserve", strings.Repeat("d", 64), 1, true, false)
	request(t, b, "/reserve", strings.Repeat("e", 64), 1, false, false)
	b.Close()
	if len(lanes) != 2 || !lanes[0] || lanes[1] {
		t.Fatal("control balance leaked into data")
	}
}

func TestHFLWriteBudgetParallelProcessesShareReservation(t *testing.T) {
	var mu sync.Mutex
	calls := 0
	b, err := Start(func(context.Context, int64, int64, bool) (int64, error) {
		mu.Lock()
		defer mu.Unlock()
		calls++
		return 128, nil
	})
	if err != nil {
		t.Fatal(err)
	}
	var wg sync.WaitGroup
	for _, id := range []string{"f", "1", "2", "3"} {
		wg.Add(1)
		go func(id string) { defer wg.Done(); request(t, b, "/reserve", strings.Repeat(id, 64), 20, false, false) }(id)
	}
	wg.Wait()
	used, unknown := b.Close()
	if calls != 1 || used != 80 || !unknown {
		t.Fatal("parallel reservation bypass")
	}
}

// Benchmark only the local coordination path, not upload throughput or the
// remote PostgreSQL reservation transaction. No object payload is transferred.
func BenchmarkWriteBudgetLocalCoordination(b *testing.B) {
	grants := 0
	broker, err := Start(func(context.Context, int64, int64, bool) (int64, error) {
		grants++
		return 128 * 1024 * 1024, nil
	})
	if err != nil {
		b.Fatal(err)
	}
	defer broker.Close()
	client := &http.Client{Transport: &http.Transport{Proxy: nil}}
	defer client.CloseIdleConnections()
	url := "http://" + broker.listener.Addr().String()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		data, _ := json.Marshal(map[string]any{
			"operation": fmt.Sprintf("%064x", i), "bytes": 20 * 1024 * 1024,
			"control_write": false, "success": true,
		})
		for _, path := range []string{"/reserve", "/finish"} {
			request, _ := http.NewRequest("POST", url+path, bytes.NewReader(data))
			request.Header.Set("X-HFL-Write-Token", broker.token)
			response, err := client.Do(request)
			if err != nil {
				b.Fatal(err)
			}
			response.Body.Close()
			if response.StatusCode != 204 {
				b.Fatal(response.StatusCode)
			}
		}
	}
	b.StopTimer()
	b.ReportMetric(float64(grants)/float64(b.N), "refills/object")
}
