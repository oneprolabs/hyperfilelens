package wire

import (
	"context"
	"encoding/json"
	"fmt"
	"path/filepath"
	"testing"
	"time"

	"hyperfilelens/agent/internal/controller"
	"hyperfilelens/agent/internal/infra/database"
	"hyperfilelens/agent/internal/model"
)

type captureSender struct {
	frames []any
}

func (s *captureSender) SendJSON(_ context.Context, frame any) error {
	s.frames = append(s.frames, frame)
	return nil
}

func newFinishedTaskHandler(t *testing.T) (*Handler, *database.TaskRepo) {
	t.Helper()
	ctx := t.Context()
	db, err := database.Open(ctx, filepath.Join(t.TempDir(), "agent.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = db.Close() })
	repo := database.NewTaskRepo(db)
	if err := repo.RecordCommand(ctx, database.RecordInput{TaskID: "task-1", Kind: "backup.run"}); err != nil {
		t.Fatal(err)
	}
	if err := repo.Finish(ctx, "task-1", model.TaskStatusSucceeded, map[string]any{"kopia_snapshot_id": "snap-1"}, ""); err != nil {
		t.Fatal(err)
	}
	return NewHandler(nil, controller.NewTracker(), repo), repo
}

func TestFlushUnreportedWaitsForAckInAckMode(t *testing.T) {
	handler, repo := newFinishedTaskHandler(t)
	handler.SetTaskResultAckEnabled(true)
	sender := &captureSender{}
	if err := handler.FlushUnreportedResults(t.Context(), sender); err != nil {
		t.Fatal(err)
	}
	if len(sender.frames) != 1 {
		t.Fatalf("frames = %d, want 1", len(sender.frames))
	}
	pending, err := repo.ListUnreported(t.Context(), 0)
	if err != nil {
		t.Fatal(err)
	}
	if len(pending) != 1 {
		t.Fatalf("pending before ack = %d, want 1", len(pending))
	}
	if err := handler.Handle(
		t.Context(),
		[]byte(`{"type":"task.result.ack","task_id":"task-1"}`),
		sender,
	); err != nil {
		t.Fatal(err)
	}
	pending, err = repo.ListUnreported(t.Context(), 0)
	if err != nil {
		t.Fatal(err)
	}
	if len(pending) != 0 {
		t.Fatalf("pending after ack = %d, want 0", len(pending))
	}
	if err := handler.FlushUnreportedResults(t.Context(), sender); err != nil {
		t.Fatal(err)
	}
	if len(sender.frames) != 1 {
		t.Fatalf("frames after ack = %d, want no retransmission", len(sender.frames))
	}
}

func TestFlushUnreportedRetransmitsIdenticalResultUntilAck(t *testing.T) {
	handler, _ := newFinishedTaskHandler(t)
	handler.SetTaskResultAckEnabled(true)
	sender := &captureSender{}
	if err := handler.FlushUnreportedResults(t.Context(), sender); err != nil {
		t.Fatal(err)
	}
	if err := handler.FlushUnreportedResults(t.Context(), sender); err != nil {
		t.Fatal(err)
	}
	if len(sender.frames) != 1 {
		t.Fatalf("frames before retry deadline = %d, want 1", len(sender.frames))
	}
	handler.resultMu.Lock()
	delivery := handler.resultInFlight["task-1"]
	delivery.deadline = time.Now().Add(-time.Second)
	handler.resultInFlight["task-1"] = delivery
	handler.resultMu.Unlock()
	if err := handler.FlushUnreportedResults(t.Context(), sender); err != nil {
		t.Fatal(err)
	}
	if len(sender.frames) != 2 {
		t.Fatalf("frames after retry deadline = %d, want 2", len(sender.frames))
	}
	first, err := json.Marshal(sender.frames[0])
	if err != nil {
		t.Fatal(err)
	}
	second, err := json.Marshal(sender.frames[1])
	if err != nil {
		t.Fatal(err)
	}
	if string(first) != string(second) {
		t.Fatalf("retransmitted result changed:\n%s\n%s", first, second)
	}
}

func TestFlushUnreportedBoundsAckWindowAndRefillsAfterAck(t *testing.T) {
	ctx := t.Context()
	db, err := database.Open(ctx, filepath.Join(t.TempDir(), "agent.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	repo := database.NewTaskRepo(db)
	const pendingTaskCount = 101
	for i := 0; i < pendingTaskCount; i++ {
		taskID := fmt.Sprintf("task-%03d", i)
		if err := repo.RecordCommand(ctx, database.RecordInput{TaskID: taskID, Kind: "backup.run"}); err != nil {
			t.Fatal(err)
		}
		if err := repo.Finish(ctx, taskID, model.TaskStatusSucceeded, map[string]any{"index": i}, ""); err != nil {
			t.Fatal(err)
		}
	}
	handler := NewHandler(nil, controller.NewTracker(), repo)
	handler.SetTaskResultAckEnabled(true)
	sender := &captureSender{}
	if err := handler.FlushUnreportedResults(ctx, sender); err != nil {
		t.Fatal(err)
	}
	if len(sender.frames) != resultOutboxWindow {
		t.Fatalf("initial frames = %d, want %d", len(sender.frames), resultOutboxWindow)
	}
	first := sender.frames[0].(TaskResult)
	if err := handler.Handle(
		ctx,
		[]byte(fmt.Sprintf(`{"type":"task.result.ack","task_id":%q}`, first.TaskID)),
		sender,
	); err != nil {
		t.Fatal(err)
	}
	select {
	case <-handler.ResultOutboxWake():
	default:
		t.Fatal("ACK did not wake result outbox")
	}
	if err := handler.FlushUnreportedResults(ctx, sender); err != nil {
		t.Fatal(err)
	}
	if len(sender.frames) != resultOutboxWindow+1 {
		t.Fatalf("frames after ACK refill = %d, want %d", len(sender.frames), resultOutboxWindow+1)
	}
}

func TestLiveTaskResultSharesAckWindowWithOutbox(t *testing.T) {
	handler, _ := newFinishedTaskHandler(t)
	handler.SetTaskResultAckEnabled(true)
	sender := &captureSender{}
	if err := handler.sendLiveTaskResult(
		t.Context(), sender, "task-1", "success", map[string]any{"kopia_snapshot_id": "snap-1"}, "",
	); err != nil {
		t.Fatal(err)
	}
	if err := handler.FlushUnreportedResults(t.Context(), sender); err != nil {
		t.Fatal(err)
	}
	if len(sender.frames) != 1 {
		t.Fatalf("frames = %d, want live result without periodic duplicate", len(sender.frames))
	}
}

func TestFlushUnreportedKeepsLegacyMarkOnWrite(t *testing.T) {
	handler, repo := newFinishedTaskHandler(t)
	handler.SetTaskResultAckEnabled(false)
	if err := handler.FlushUnreportedResults(t.Context(), &captureSender{}); err != nil {
		t.Fatal(err)
	}
	pending, err := repo.ListUnreported(t.Context(), 0)
	if err != nil {
		t.Fatal(err)
	}
	if len(pending) != 0 {
		t.Fatalf("legacy pending = %d, want 0", len(pending))
	}
}

func TestLateCancelPreservesSucceededResultAwaitingAck(t *testing.T) {
	handler, repo := newFinishedTaskHandler(t)
	handler.SetTaskResultAckEnabled(true)
	sender := &captureSender{}
	if err := handler.Handle(
		t.Context(),
		[]byte(`{"type":"task.cancel","task_id":"task-1","node_id":1}`),
		sender,
	); err != nil {
		t.Fatal(err)
	}
	task, err := repo.Get(t.Context(), "task-1")
	if err != nil {
		t.Fatal(err)
	}
	if task.Status != model.TaskStatusSucceeded || task.Result["kopia_snapshot_id"] != "snap-1" {
		t.Fatalf("late cancel overwrote terminal success: %#v", task)
	}
	if task.ResultReported {
		t.Fatal("late cancel must leave success pending for ACK retry")
	}
}

func TestBackupCancellationDoesNotPublishProvisionalResult(t *testing.T) {
	ctx := t.Context()
	db, err := database.Open(ctx, filepath.Join(t.TempDir(), "agent.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	repo := database.NewTaskRepo(db)
	if err := repo.RecordCommand(ctx, database.RecordInput{TaskID: "running-1", Kind: "backup.run"}); err != nil {
		t.Fatal(err)
	}
	handler := NewHandler(nil, controller.NewTracker(), repo)
	if err := handler.Handle(
		ctx,
		[]byte(`{"type":"task.cancel","task_id":"running-1","node_id":1}`),
		&captureSender{},
	); err != nil {
		t.Fatal(err)
	}
	task, err := repo.Get(ctx, "running-1")
	if err != nil {
		t.Fatal(err)
	}
	if task.Status != model.TaskStatusRunning || task.Result["executor_cancel_requested"] != true {
		t.Fatalf("task = %#v, want running with cancellation requested", task)
	}
	sink := &captureSender{}
	handler.SetTaskResultAckEnabled(true)
	if err := handler.FlushUnreportedResults(ctx, sink); err != nil {
		t.Fatal(err)
	}
	if len(sink.frames) != 0 {
		t.Fatalf("unexpected provisional result: %v", sink.frames)
	}
}

func TestTaskCommandPersistsBeforeAcceptedAndDuplicateOnlyAcks(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	db, err := database.Open(ctx, filepath.Join(t.TempDir(), "agent.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	repo := database.NewTaskRepo(db)
	scheduler := controller.NewScheduler(1)
	release, ok := scheduler.TryAcquire()
	if !ok {
		t.Fatal("failed to occupy scheduler")
	}
	defer release()
	handler := NewHandler(nil, controller.NewTracker(), repo, scheduler)
	sender := &channelSender{frames: make(chan any, 8)}
	command := []byte(`{"type":"task.command","task_id":"durable-1","kind":"backup.snapshot.create","node_id":1}`)

	if err := handler.Handle(ctx, command, sender); err != nil {
		t.Fatal(err)
	}
	first := <-sender.frames
	accepted, ok := first.(TaskAccepted)
	if !ok || accepted.TaskID != "durable-1" {
		t.Fatalf("first frame = %#v, want task.accepted", first)
	}
	if _, err := repo.Get(ctx, "durable-1"); err != nil {
		t.Fatalf("ACK was emitted without durable task: %v", err)
	}

	// The only execution publishes one scheduler-wait progress frame.
	select {
	case frame := <-sender.frames:
		if _, ok := frame.(TaskProgress); !ok {
			t.Fatalf("execution frame = %T, want TaskProgress", frame)
		}
	case <-time.After(time.Second):
		t.Fatal("first execution did not reach scheduler")
	}
	if err := handler.Handle(ctx, command, sender); err != nil {
		t.Fatal(err)
	}
	duplicateFrame := <-sender.frames
	if _, ok := duplicateFrame.(TaskAccepted); !ok {
		t.Fatalf("duplicate frame = %T, want TaskAccepted", duplicateFrame)
	}
	select {
	case frame := <-sender.frames:
		t.Fatalf("duplicate started a second execution: %T", frame)
	case <-time.After(50 * time.Millisecond):
	}
}

func TestTerminalDuplicateReplaysStoredResult(t *testing.T) {
	handler, _ := newFinishedTaskHandler(t)
	sender := &captureSender{}
	if err := handler.Handle(
		t.Context(),
		[]byte(`{"type":"task.command","task_id":"task-1","kind":"backup.run"}`),
		sender,
	); err != nil {
		t.Fatal(err)
	}
	if len(sender.frames) != 1 {
		t.Fatalf("frames=%d, want stored result replay", len(sender.frames))
	}
	result, ok := sender.frames[0].(TaskResult)
	if !ok || result.TaskID != "task-1" || result.Status != "success" {
		t.Fatalf("replayed frame = %#v", sender.frames[0])
	}
}

func TestPersistenceFailureEmitsNoAcceptance(t *testing.T) {
	ctx := t.Context()
	db, err := database.Open(ctx, filepath.Join(t.TempDir(), "agent.db"))
	if err != nil {
		t.Fatal(err)
	}
	repo := database.NewTaskRepo(db)
	if err := db.Close(); err != nil {
		t.Fatal(err)
	}
	handler := NewHandler(nil, controller.NewTracker(), repo)
	sender := &captureSender{}
	if err := handler.Handle(
		ctx,
		[]byte(`{"type":"task.command","task_id":"not-durable","kind":"backup.run"}`),
		sender,
	); err != nil {
		t.Fatal(err)
	}
	if len(sender.frames) != 0 {
		t.Fatalf("frames=%d, want no ACK after persistence failure", len(sender.frames))
	}
}

func TestWebsocketSinkPersistsLatestResumableProgress(t *testing.T) {
	ctx := t.Context()
	db, err := database.Open(ctx, filepath.Join(t.TempDir(), "agent.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	repo := database.NewTaskRepo(db)
	if err := repo.RecordCommand(ctx, database.RecordInput{
		TaskID: "backup-progress-1",
		Kind:   "backup.run",
	}); err != nil {
		t.Fatal(err)
	}
	sink := &websocketSink{
		sink:      &captureSender{},
		taskID:    "backup-progress-1",
		tasks:     repo,
		resumable: true,
	}
	if err := sink.OnProgress(ctx, map[string]any{
		"phase": "uploading",
		"files": float64(42),
	}); err != nil {
		t.Fatal(err)
	}

	task, err := repo.Get(ctx, "backup-progress-1")
	if err != nil {
		t.Fatal(err)
	}
	latest, ok := task.Result["last_progress"].(map[string]any)
	if !ok {
		t.Fatalf("last_progress = %#v", task.Result["last_progress"])
	}
	if latest["phase"] != "uploading" || latest["files"] != float64(42) {
		t.Fatalf("persisted progress = %#v", latest)
	}
}

func TestWebsocketSinkDoesNotRegressTerminalTask(t *testing.T) {
	ctx := t.Context()
	db, err := database.Open(ctx, filepath.Join(t.TempDir(), "agent.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	repo := database.NewTaskRepo(db)
	if err := repo.RecordCommand(ctx, database.RecordInput{
		TaskID: "backup-progress-terminal",
		Kind:   "backup.run",
	}); err != nil {
		t.Fatal(err)
	}
	if err := repo.Finish(
		ctx,
		"backup-progress-terminal",
		model.TaskStatusSucceeded,
		map[string]any{"snapshot_id": "snapshot-1"},
		"",
	); err != nil {
		t.Fatal(err)
	}
	sink := &websocketSink{
		sink:      &captureSender{},
		taskID:    "backup-progress-terminal",
		tasks:     repo,
		resumable: true,
	}
	if err := sink.OnProgress(ctx, map[string]any{"phase": "late"}); err != nil {
		t.Fatal(err)
	}

	task, err := repo.Get(ctx, "backup-progress-terminal")
	if err != nil {
		t.Fatal(err)
	}
	if task.Status != model.TaskStatusSucceeded {
		t.Fatalf("status = %s, want succeeded", task.Status)
	}
	if task.Result["snapshot_id"] != "snapshot-1" {
		t.Fatalf("terminal result was overwritten: %#v", task.Result)
	}
}

func TestUpgradeHandoffCannotAcknowledgeLaterTerminalResult(t *testing.T) {
	ctx := t.Context()
	db, err := database.Open(ctx, filepath.Join(t.TempDir(), "agent.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	repo := database.NewTaskRepo(db)
	if err := repo.RecordCommand(ctx, database.RecordInput{TaskID: "upgrade", Kind: "agent.upgrade"}); err != nil {
		t.Fatal(err)
	}
	h := NewHandler(nil, controller.NewTracker(), repo)
	h.SetTaskResultAckEnabled(true)
	sender := &captureSender{}
	result := map[string]any{"mode": "local_detached", "target_version": "0.3.28"}
	if err := h.sendDetachedHandoff(ctx, sender, "agent.upgrade", "upgrade", result); err != nil {
		t.Fatal(err)
	}
	progress, ok := sender.frames[0].(TaskProgress)
	if !ok || progress.Progress["mode"] != "local_detached" || progress.Progress["target_version"] != "0.3.28" || len(h.resultInFlight) != 0 {
		t.Fatalf("upgrade handoff created an ACKable durable result: %#v", sender.frames)
	}
	if err := repo.Finish(ctx, "upgrade", model.TaskStatusFailed, nil, "installer failed"); err != nil {
		t.Fatal(err)
	}
	if err := h.FlushUnreportedResults(ctx, sender); err != nil {
		t.Fatal(err)
	}
	terminal, ok := sender.frames[1].(TaskResult)
	if !ok || terminal.Status != "failed" || terminal.TaskID != "upgrade" {
		t.Fatalf("terminal result not independently delivered: %#v", sender.frames)
	}
	if err := h.Handle(ctx, []byte(`{"type":"task.result.ack","task_id":"upgrade"}`), sender); err != nil {
		t.Fatal(err)
	}
	if pending, err := repo.ListUnreported(ctx, 0); err != nil || len(pending) != 0 {
		t.Fatalf("terminal result was not acknowledged: %v %v", pending, err)
	}
}
