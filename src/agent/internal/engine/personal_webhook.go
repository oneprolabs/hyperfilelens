package engine

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"strings"
	"time"

	"hyperfilelens/agent/internal/model"
)

const personalWebhookTargetEnv = "HFL_PERSONAL_WEBHOOK_TARGET"
const personalWebhookBodyLimit = 64 * 1024
const PersonalWebhookCapability = "personal_webhook_v1"

func PersonalWebhookConfigured(config *model.AgentConfig) bool {
	if config == nil || config.Role != model.RoleAgent ||
		(config.InstallationMode != model.InstallationModeUser && config.InstallationMode != model.InstallationModeUserContinuous) {
		return false
	}
	_, err := parsePersonalWebhookTarget(strings.TrimSpace(os.Getenv(personalWebhookTargetEnv)))
	return err == nil
}

func (e *Engine) runPersonalWebhook(ctx context.Context, cmd Command) Result {
	config := e.current()
	if cmd.Source != SourceWebSocket || config.Role != model.RoleAgent ||
		(config.InstallationMode != model.InstallationModeUser && config.InstallationMode != model.InstallationModeUserContinuous) {
		return Result{Status: "failed", Error: "Personal Webhook delivery requires a user-scoped Agent."}
	}
	transport := &http.Transport{DisableKeepAlives: true}
	defer transport.CloseIdleConnections()
	client := personalWebhookClient(transport)
	if err := sendPersonalWebhook(ctx, client, os.Getenv(personalWebhookTargetEnv), cmd.Payload); err != nil {
		return Result{Status: "failed", Error: err.Error()}
	}
	return Result{Status: "success"}
}

func personalWebhookClient(transport http.RoundTripper) *http.Client {
	return &http.Client{
		Transport: transport,
		Timeout:   8 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
}

func parsePersonalWebhookTarget(value string) (*url.URL, error) {
	target, err := url.Parse(value)
	if err != nil || target == nil || (target.Scheme != "http" && target.Scheme != "https") ||
		target.User != nil || target.Fragment != "" || target.Opaque != "" {
		return nil, errors.New("Personal Webhook target must be an HTTP or HTTPS URL without credentials or a fragment.")
	}
	address, err := netip.ParseAddr(target.Hostname())
	if err != nil || address.Zone() != "" || address.Is4In6() || !address.IsPrivate() {
		return nil, errors.New("Personal Webhook target must use a private IP literal.")
	}
	return target, nil
}

func sendPersonalWebhook(ctx context.Context, client *http.Client, localTarget string, payload map[string]any) error {
	localTarget = strings.TrimSpace(localTarget)
	requestedTarget, _ := payload["url"].(string)
	if localTarget == "" || requestedTarget != localTarget {
		return errors.New("The Personal Webhook address is not configured on this Agent.")
	}
	target, err := parsePersonalWebhookTarget(localTarget)
	if err != nil {
		return err
	}
	body, _ := payload["body"].(string)
	if len(body) == 0 || len(body) > personalWebhookBodyLimit || !json.Valid([]byte(body)) {
		return errors.New("The Personal Webhook payload must be valid JSON within the size limit.")
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, target.String(), strings.NewReader(body))
	if err != nil {
		return errors.New("The Personal Webhook request could not be created.")
	}
	request.Header.Set("Content-Type", "application/json; charset=utf-8")
	request.Header.Set("User-Agent", "hyperfilelens/notification-agent")
	response, err := client.Do(request)
	if err != nil {
		return errors.New("The Agent could not reach the Personal Webhook receiver.")
	}
	defer response.Body.Close()
	if response.StatusCode < 200 || response.StatusCode >= 300 {
		return errors.New("The Personal Webhook receiver did not accept the notification.")
	}
	return nil
}
