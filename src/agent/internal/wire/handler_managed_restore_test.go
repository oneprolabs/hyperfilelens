package wire

import (
	"context"
	"path/filepath"
	"testing"

	"hyperfilelens/agent/internal/controller"
	"hyperfilelens/agent/internal/infra/database"
	"hyperfilelens/agent/internal/model"
)

func TestRestoreCancelledBeforeTrackerRegistrationReportsExecutorExit(t *testing.T) {
	ctx := t.Context()
	db, err := database.Open(ctx, filepath.Join(t.TempDir(), "agent.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	repo := database.NewTaskRepo(db)
	cmd := &TaskCommand{
		TaskID: "restore-pre-cancelled",
		Kind:   "restore.run",
		Payload: map[string]any{
			"path": "/restore",
		},
	}
	if err := repo.RecordCommand(ctx, database.RecordInput{
		TaskID:  cmd.TaskID,
		Kind:    cmd.Kind,
		Payload: cmd.Payload,
	}); err != nil {
		t.Fatal(err)
	}
	if requested, err := repo.RequestExecutorCancellation(ctx, cmd.TaskID); err != nil || !requested {
		t.Fatalf("pre-cancel requested=%v err=%v", requested, err)
	}

	handler := NewHandler(nil, controller.NewTracker(), repo)
	handler.runTask(context.Background(), &captureSender{}, cmd)

	persisted, err := repo.Get(ctx, cmd.TaskID)
	if err != nil {
		t.Fatal(err)
	}
	if persisted.Status != model.TaskStatusCancelled {
		t.Fatalf("task status=%q, want cancelled", persisted.Status)
	}
	if persisted.Result["executor_finished"] != true || persisted.Result["completion_source"] != "agent_executor" {
		t.Fatalf("executor stop evidence=%#v", persisted.Result)
	}
}
