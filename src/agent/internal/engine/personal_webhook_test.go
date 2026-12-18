package engine

import (
	"context"
	"io"
	"net/http"
	"strings"
	"testing"

	"hyperfilelens/agent/internal/model"
)

type personalWebhookRoundTripFunc func(*http.Request) (*http.Response, error)

func (roundTrip personalWebhookRoundTripFunc) RoundTrip(request *http.Request) (*http.Response, error) {
	return roundTrip(request)
}

func TestPersonalWebhookSendsOnlyToConfiguredReceiver(t *testing.T) {
	const configured = "http://192.168.1.20/notify"
	const body = `{"event_type":"channel.test"}`
	calls := 0
	client := &http.Client{Transport: personalWebhookRoundTripFunc(func(request *http.Request) (*http.Response, error) {
		calls++
		data, err := io.ReadAll(request.Body)
		if err != nil || string(data) != body || request.Method != http.MethodPost || request.URL.String() != configured {
			t.Fatalf("unexpected request: %s %s %q (%v)", request.Method, request.URL, data, err)
		}
		return &http.Response{StatusCode: http.StatusNoContent, Body: http.NoBody}, nil
	})}
	if err := sendPersonalWebhook(context.Background(), client, configured, map[string]any{"url": configured, "body": body}); err != nil {
		t.Fatal(err)
	}
	for _, target := range []string{"http://192.168.1.21/notify", "http://192.168.1.20/other", configured + "?other=1"} {
		if err := sendPersonalWebhook(context.Background(), client, configured, map[string]any{"url": target, "body": body}); err == nil {
			t.Fatalf("accepted unconfigured URL %q", target)
		}
	}
	for _, invalid := range []string{"", "not JSON", strings.Repeat(" ", personalWebhookBodyLimit) + body} {
		if err := sendPersonalWebhook(context.Background(), client, configured, map[string]any{"url": configured, "body": invalid}); err == nil {
			t.Fatal("accepted invalid payload")
		}
	}
	if calls != 1 {
		t.Fatalf("sent %d requests, want one", calls)
	}
}

func TestPersonalWebhookRejectsNonPrivateLiteralTargets(t *testing.T) {
	for _, target := range []string{
		"http://192.168.1.20:invalid/notify", "http://192.168.1.20/notify#fragment",
		"http://admin:secret@192.168.1.20/notify", "http://127.0.0.1/notify",
		"http://169.254.169.254/notify", "http://example.local/notify",
		"https://8.8.8.8/notify", "http://[::ffff:192.168.1.20]/notify",
	} {
		if _, err := parsePersonalWebhookTarget(target); err == nil {
			t.Errorf("accepted unsafe target %q", target)
		}
	}
}

func TestPersonalWebhookDoesNotFollowRedirect(t *testing.T) {
	const configured = "http://192.168.1.20/notify"
	calls := 0
	client := personalWebhookClient(personalWebhookRoundTripFunc(func(request *http.Request) (*http.Response, error) {
		calls++
		return &http.Response{
			StatusCode: http.StatusTemporaryRedirect,
			Header:     http.Header{"Location": {"http://192.168.1.21/notify"}},
			Body:       http.NoBody,
		}, nil
	}))
	if err := sendPersonalWebhook(context.Background(), client, configured, map[string]any{"url": configured, "body": `{}`}); err == nil {
		t.Fatal("redirect must be a failed delivery")
	}
	if calls != 1 {
		t.Fatalf("sent %d requests, want one", calls)
	}
}

func TestPersonalWebhookRequiresUnprivilegedAgentAndWebSocket(t *testing.T) {
	for _, testCase := range []struct {
		role   model.Role
		mode   model.InstallationMode
		source Source
	}{
		{model.RoleAgent, model.InstallationModeSystem, SourceWebSocket},
		{model.RoleGateway, model.InstallationModeUser, SourceWebSocket},
		{model.RoleAgent, model.InstallationModeUser, SourceCLI},
	} {
		target := New(staticConfigProvider{cfg: &model.AgentConfig{Role: testCase.role, InstallationMode: testCase.mode}})
		result := target.Run(context.Background(), Command{Kind: "notification.personal_webhook.send", Source: testCase.source}, nil)
		if result.Status != "failed" || !strings.Contains(result.Error, "requires a user-scoped Agent") {
			t.Fatalf("unexpected outcome for %+v: %+v", testCase, result)
		}
	}
}
