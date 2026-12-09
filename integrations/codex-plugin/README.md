# HyperFileLens for Codex

The `hfl-backup-ops` Skill uses the installed local `hflctl` CLI for authorized backup queries and reports. Under the connected account's organization and resource permissions, and only after a confirmed checklist, the wizard can create a new configuration from existing resources or submit one backup. Version 0.8.0 also supports confirmed source-host enrollment handoff, single skip-only restores, reusable restore plans and plan execution, and revision-bound policy/filter edits. It cannot reset configurations, delete resources or perform overwrite restores. Version 0.9.0 runs the whole configured source without requiring typed paths and separately supports confirmed directory-list edits. Version 0.11.0 corrects source-level examples and adds a unified create/edit entry with confirmed per-source rule associations and separate backup continuation. Version 0.12.0 removes installation-method questions through read-only target routing and same-turn manual command delivery after checklist approval. Version 0.13.2 delivers the original HFL console PowerShell one-liner when a remote Windows source is explicitly selected, without an extra confirmation turn or any remote execution. The source package does not include a background process, platform binary, or MCP configuration.

For compatible servers, recovery-plan configuration checks the live destination directories before approval. The checklist distinguishes reuse from confirmed creation under an existing parent, and shows whether the saved plan is enabled. Saving does not start recovery. A run requires separate approval and an existing destination.

The initial installer is supported on Apple Silicon macOS. The client uses Python 3.6 or newer and only the standard library, without `pip`. Use a maintained Python version for normal operation. The launcher checks standard macOS and Homebrew installation paths so it does not depend on the project's working directory or desktop `PATH`.

## Source and proxy onboarding

The backup menu exposes **1.2 Add a backup source**, **1.3 Add a proxy host**,
and preserves configuration at **1.4**. The source-host branch retains confirmed
private installer handoff. Source NAS supports NFS or SMB and explicitly asks
whether to use an existing visible proxy or reuse 1.3 to add one. A non-secret
NAS draft preserves context while the proxy registers; its return ID resumes
that exact NAS draft before a separate create-and-bind confirmation. Standalone
proxy onboarding never creates a NAS. Proxy and source Agent roles are distinct.
NAS creation queues normal connection observation but creates no backup
configuration or backup job. SMB credentials enter only via a validated private
local file at submit, never through drafts or chat; native Windows retains the
console handoff for unsupported private-file operations. See the packaged
`SKILL.md` onboarding sections for exact commands and limitations.

## Install and connect

Select a key and verify your current account password in the HFL console before copying the installation prompt. An HFL-hosted release installs the verified Skill and CLI in the Codex profile. The same Python prompt works for every supported execution environment; there is no platform selector. The HFL preview masks the single-use code; copying the prompt includes its full value. A newly issued code is valid for up to 30 minutes, or until the selected API key expires, whichever is sooner. The prompt sends the code to the verified installer through noninteractive stdin to establish the device connection without additional input. Paste the prompt only into your trusted local Codex session. Never use a key as a command argument or paste it into chat. The one-time code is exchanged for the original API key selected in the console. The prompt never contains that key.


Detailed usage ships in the verified package as `skills/hfl-backup-ops/USAGE.md`, not in the page prompt. The installation prompt asks Codex to report the version and connection outcome, then answer in the user's language with two short sections: how to use the plugin and two example requests. `HFL_INSTALL_RESULT` distinguishes install or upgrade status from connection status. Examples are not executed during installation. When asked for help, show both menu levels together using the existing flow IDs; a direct natural-language goal skips the menu.
```sh
/path/to/installed/skills/hfl-backup-ops/scripts/hflctl context --json
/path/to/installed/skills/hfl-backup-ops/scripts/hflctl backup tasks list --page 1 --page-size 20 --json
```

Company single-node deployments use HTTPS certificate compatibility by default. HFL advertises the current console's exact HTTPS origin for supporting releases (0.7.9 or newer), and the page automatically adds `--allow-unverified-tls` with an explicit skip-certificate instruction. Users do not need an extra deployment switch or command edit. The same origin-scoped mode applies to the installer download, release archive, connection and saved API profile, including LAN IPs. It never changes HTTPS policy for unrelated services or permits redirects, and archive integrity checks remain required. An optional `HFL_AGENT_UNVERIFIED_TLS_ORIGIN` pins a deployment to one origin; leaving it empty uses the current console origin. Deployments requiring strict certificate verification can explicitly set `HFL_AGENT_VERIFY_TLS=true`; they generate the strict prompt without the compatibility option.

The older explicit `--standalone` option remains restricted to `https://localhost`, `https://127.0.0.1`, or `https://[::1]` on the same computer. The page does not infer or enable it merely from a loopback address. Never use it for LAN systems.

The CLI saves one active connection in `~/.config/hyperfilelens/.env`, separate from the Codex profile, project checkout, and plugin version. The file holds the HTTPS origin, standalone mode, and the runtime API credential. The verified installer exchanges the one-time code for the selected API key, checks that it belongs to the selected key record, and only then saves the connection. Manual entry of the API key or connection code is not supported. The one-time code is not saved. On macOS and Linux, the selected API key is saved as `HFL_API_KEY`. macOS and Linux use a private directory and a `0600` dotenv file; on Windows, the credential field in the same home-relative file is encrypted with DPAPI for the current user. Do not source, share, commit, or sync this file. Change instances by reconnecting, not by editing the URL. Use a newly generated complete installation prompt for every install or upgrade. A supplied token always redeems and verifies the selected key, even if the connection already works. Selecting the same key does not rotate it. The CLI replaces the file only after verifying the new connection. The original HFL API key and other device connections are not changed. Installation without a token leaves the saved connection untouched. Legacy items are neither imported nor removed. HFL controls authorization, pagination, expiry, revocation and audit. Disabling or deleting the selected integration key invalidates device access through that key. Successful commands return JSON on stdout; errors use stderr and a nonzero exit code.

Original API keys support the implemented wizard, reports and operations endpoints under the owner's current account permissions. A registered device or a deployment UUID allowlist is not required. Legacy device credentials remain supported and keep their additional expiry/revocation checks. `authorization.mode = user_permissions` is the current context contract; the legacy `backup_tasks.read` wire field remains only for old clients. New hflctl versions report `scope: user.permissions` from this additive metadata. A 403 denies a particular action/resource; it does not make the integration inherently read-only.

Upgrade HFL's schema before enabling draft writes. Migration `0009_wizard_api_key_owner` backfills existing device drafts and supports new key-owned drafts without changing credentials. Help and existing reads remain usable while the migration is pending, but help reports `operations_ready: false` and draft operations return an explicit upgrade-pending 503. Draft ownership, idempotency and signed checklists include the API key and optional legacy device. Disabling a key cancels its unexecuted original-key drafts; re-enabling it cannot revive an earlier confirmation.

## Read-only operations reports

Ask the Skill for a backup daily or weekly report, a failure diagnosis, or protection gaps. HFL computes the counts over eligible organization data; do not derive totals from a page of examples. Task report windows are based on creation time and use `[start, end)` with explicit RFC 3339 UTC offsets, up to 31 days. The operations report separately shows the current active backlog. Failure reports expose allowlisted categories and known failed steps, not raw log text or backup data.

- `hflctl reports backup-operations --start START --end END --json`
- `hflctl reports backup-failures --start START --end END --json`
- `hflctl reports protection-gaps --max-snapshot-age-hours 24 --json`

The protection report follows the owner's existing protection permissions and visible resources, without a separate deployment opt-in.

## Native platform validation

The console advertises only validated environments. Apple Silicon macOS is the supported target now. The shared release also has native Windows and Linux desktop bootstrap candidates for platform acceptance; the installer refuses those environments until the HFL release advertises verified support. Native Windows requires the local Codex CLI and Python (no WSL or Bash). Linux no longer needs a desktop Secret Service session to store the connection. Headless Linux, WSL and Intel Mac are not currently advertised. The installer checks the private configuration location before registration without replacing an existing connection. Automatic enrollment uses the code from the copied HFL prompt, with no separate terminal input.

For candidate testing, download the HFL-hosted `/api/v1/agent-integration/plugin-release/install.py` from a trusted instance, inspect it, then invoke it in your native terminal. The bootstrap detects the execution environment itself; there is no platform argument. For automatic enrollment use `--connect-stdin --key-id` with the public HFL key ID and send the full one-time code only via stdin. A supplied token saves the selected API key without rotating it in HFL. Do not put codes or credentials in command arguments. Use a disposable `CODEX_HOME` and HFL test tenant. For the store probe alone, run the bundled `hflctl.py check-store`: it tests the configuration directory with a non-secret temporary file without changing the active connection.

## Build and verify a deployment candidate

From this directory:

```sh
python3 -I -S -m unittest discover -s tests
python3 -B -m unittest discover -s scripts -p test_distribution.py
./scripts/stage-release.sh /absolute/path/to/candidate
```

The formal HFL backend image builds and ships the `skill-cli-v1` manifest and a checksummed `*-source.tar.gz` under `/opt/hyperfilelens/bundled/codex-plugin`. This applies to online installs, offline releases and blue/green API images. HFL serves the bundle through the instance's tenant HTTPS origin; no separate upload, package volume, or external catalog is needed. After upgrading HFL, use its fresh installation prompt. The installer skips an identical installed release and keeps a valid connection for the same instance and key when possible. An HFL upgrade does not change the user's Codex profile until they run the prompt.

Bump `package/plugin.json` whenever the shipped Skill or CLI changes. Rebuilding the same source produces the same marketplace bytes; the release staging command will not replace a different archive under an existing plugin version. Formal release validation downloads the manifest, installer, and package from the installed HFL gateway after fresh install and again after upgrade. For development or custom deployments only, `HFL_CODEX_RELEASE_DIR` can point the backend to a different read-only release directory. Local staging does not deploy or publish a release.

For local development, run the usual `./dev/stack.sh up` from the HFL checkout. The development backend builds and serves the same image-bundled package; changing the Skill, CLI, or packaging scripts invalidates its image cache. No extra build command or release directory is required.

`./scripts/local-marketplace.sh` generates a disposable developer catalog and development UI metadata, not a live release. For acceptance, use a fresh Codex profile with no MCP entries, an isolated HFL instance, a test tenant with an existing backup task, and a separate audit viewer. Install, connect through the generated prompt, ask the Skill to verify the organization and query that task, match the calls in HFL audit, then revoke and verify that a fresh query fails.

## Chat wizard

The wizard requires HTTPS under the deployment certificate policy (origin-scoped compatibility by default for single-node deployments), an active integration identity, and the current user's domain permissions. Configuration creation, backup execution and rule management are checked independently against those permissions. Every business write requires the server-issued checklist and explicit confirmation. Implemented host and restore operations use the same confirmed flow; destructive routes remain forbidden.

Version 0.8.1 separates installation examples from menu examples. Installation guidance shows only the two general requests in `USAGE.md`, without a flow-number example. After a verified complete two-level menu, the Skill shows the fictional example `1.1, use the existing configuration to back up Example backup source · demo now` and a brief display-only reminder, both localized to the user's language, not the internal intent-isolation rules. Examples never supply later query filters or draft parameters, and the mandatory checklist does not depend on the user asking to see it.

A bare `1.1` selects the flow only. The Skill uses read-only source candidates to help the user choose, then asks for any missing exact configured directory. The current CLI does not expose backup-configuration inventory, so it must not promise a configuration list or infer paths from task history. A sole source candidate still requires selection. No draft/checklist is prepared until the user has established the operation object and required inputs, and no task is submitted until the user confirms the exact checklist. Interaction acceptance cases are in `tests/wizard-interaction-cases.md`; CLI unit tests verify the read-only inventory transport but do not establish model-level compliance.

Use `hflctl wizard help` for the two-level capability menu, or describe the goal directly. For 1.1, choose an explicitly selected already configured source using `wizard candidates configured_source`, read `wizard backup-source ID`, and create `wizard create backup --request-id UUID --source-id ID --run-now yes` WITHOUT --source-path. The complete current configured path list is loaded on the server and bound to the checklist. The normal backup admission service decides repository compatibility; the integration does not impose an extra S3-only filter. `wizard checklist DRAFT_ID` returns the finalized list and a short-lived token bound to the API key, optional legacy device, version and linked resources. Show the checklist first; only after explicit user confirmation invoke `wizard submit DRAFT_ID --version VERSION --confirmed run_existing_backup` and send the token through private stdin. If no response arrives, use `wizard show` to reconcile, not automatic retry. The receipt identifies the submitted backup; it does not assert completion.

Restore drafts can now be submitted through the non-overwriting flow described below, after repository admission and explicit checklist confirmation. The wizard has no credential-template or import functionality yet. Do not route unsupported actions through generic APIs, ask for credentials in chat, or assume a user has granted execution merely by choosing a menu item.

### Create a backup configuration from existing resources

Use `wizard create backup --request-id UUID --configuration-name NAME --source-id ID --repository-id ID --source-path /data/music --run-now no` for a registered Agent and a ready S3-compatible repository. Optional `--policy-id` and `--filter-id` reuse existing rules; nothing is changed on those shared records. Without a policy there is no schedule. If the user requests a first run, pass `--run-now yes` instead. The checklist shows the exact action, including whether a schedule will apply. On confirmation the API probes the directory via the Agent before persisting the configuration. A pre-existing configuration for the same source is never updated or overwritten.

Use `wizard submit ... --confirmed save_backup_configuration` or `--confirmed create_and_run_backup` as shown in the checklist; provide its token via private stdin. If the backup admission is rejected after configuration creation, the result retains the saved configuration ID and the next step is to review a run-only draft. Existing workflows and credentials are not replaced. Flow 1.4 also supports the separately confirmed directory and rule-association edit workflow below; repository changes and other existing configuration fields remain outside its scope. Repository onboarding and secret templates remain unavailable; host onboarding and restoration use the extended confirmed flows below.


### Additional read-only operations

Snapshot inventory can filter by a selected source, exact configured snapshot directory, and an offset-aware creation-time window of at most 31 days. The wizard flag still applies. This reads metadata only and does not execute restoration.

The connected account can use `operations tasks backup|restore`, `operations task TASK_UUID`, and `operations health source|repository|alerts` where its task/resource/alert permissions allow them. These reads do not return raw errors or logs or perform remediation. `operations audit --start START --end END` requires the account's existing audit permissions and remains limited to the current key's wizard writes, not the entire organization audit stream. No deployment UUID allowlist is needed.


### Dedicated rules

Dedicated rule creation follows the account's normal rule management permissions and requires a confirmed checklist. `wizard create backup_policy` accepts a daily time, IANA timezone, daily retention days and minimum recent points. `wizard create file_filter_rule` accepts newline-separated exclusion patterns and optional cache/filesystem/size settings. A checklist must be shown and confirmed with `create_backup_policy` or `create_file_filter_rule` before saving. Saving a rule does not attach it, overwrite an existing rule, or start a backup. File-level impact preview is not available. Existing rule edits use a rule ID, preserve unselected fields, and require a new signed checklist with before/after values and every affected configuration; changed revisions invalidate confirmation.


### Extended confirmed operations (0.8.0)

Source Agent onboarding routes by target instead of asking users to choose an installation method. The read-only `wizard host-route` detects the native CLI OS: an explicit current-machine target defaults to local installation; remote Linux defaults to SSH using existing keys; remote macOS/Windows default to manual commands. A different target OS implies remote, while a matching OS without a location needs one target clarification. Explicit manual requests are honored on any OS. It never loads connection credentials, probes SSH, creates a draft or installs software. Existing explicitly requested advanced SSH installation remains supported for other OSes; these defaults are UX policy, not a removal of platform support.

Source Agent onboarding supports manual copy-paste commands and explicitly authorized native-local or SSH installation. Use `wizard create host --request-id UUID --platform linux|macos|windows --deployment-method manual|local|ssh`; `--host-name` is optional. SSH requires the selected `--remote-host`, `--remote-user`, and optional `--remote-port` (22 by default). The reviewed checklist binds the deployment method, remote endpoint/account, TLS policy and process-only Windows execution-policy override. No probe or installation is allowed before human approval.

After confirmed `prepare_host_enrollment`, use `wizard install-command DRAFT --show-sensitive-command` to deliver the short-lived command and execution instructions privately to the user. The confirmed integration path uses `apps.node.services.internal.enrollment_installation`; the console retains its own existing builder. Commands are sensitive, no-store responses; capabilities never enter checklists, receipts or audit metadata. The confirmed Windows renderer uses request-scoped certificate handling, requires HTTP 200 and disallows redirects. Private `export-host` is retained as a fallback, not the default manual experience.

For remote Windows, an explicit source-host selection uses `wizard windows-install-command --request-id UUID --show-sensitive-command` on servers advertising `windows_remote_manual_command: same_turn_on_explicit_selection` and `windows_remote_manual_command_format: console_powershell`. The dedicated HTTPS endpoint issues its own short-lived credential and returns a byte-for-byte equivalent of the original console `-Command` one-liner for the same inputs. With certificate verification disabled, the original Windows wrapper uses a TLS exception in its child PowerShell process; do not describe this as a per-request exception. It neither installs nor starts a backup; use `wizard show DRAFT` for the receipt, and reuse the same request UUID if the outcome is uncertain. On a server without this API, use the existing web console. Do not generate a command in the client.

Other manual onboarding does not require an IP, login account or custom label. Present the real checklist first; its confirmation authorizes enrollment preparation and command delivery, not remote execution. Immediately after confirmed submission, return the server-generated command and target-terminal/account instructions in the same turn, with exact localized expiry and TLS/capability warnings. Do not ask an extra “generate command?” question or invent a fallback command. Retain valid draft context across service failures; verify the durable receipt before retrying any uncertain installation. Registration and recorded online status are checked separately, and do not create a configuration or backup.

With explicit approval covering installation, `wizard install-host DRAFT --confirmed-installation` runs the approved local/SSH deployment. SSH uses existing keys/ssh-agent, strict known-host checks, no password prompts, no forwarding, no project SSH config and no implicit privilege escalation. Windows targets require preconfigured OpenSSH and PowerShell; RDP/WinRM are not implemented. Unavailable connections return manual commands and instructions. Bootstrap content travels on stdin rather than argv/environment; process output is suppressed. An exclusive non-secret local attempt marker prevents duplicate runs after uncertain results; never remove it as an automatic retry strategy. After execution or timeout, query the durable HFL receipt. `registered` and recorded availability are distinct from backup success. Configure backup separately after registration.

One-time `restore` drafts pin a snapshot and exact backed-up root. Recovery-plan configuration instead groups mapping rows into **one plan per source**, matching the console. `wizard restore-source ID` reads the existing mappings and latest backed-up roots. Ask whether to use **entire snapshot (recommended for fewer configuration steps)** or **selected backed-up paths**, unless the user already specified the scope. “All backed-up paths” means one whole-snapshot mapping, not one plan per path.

For an entire snapshot use `wizard create restore_plan --request-id UUID --source-id ID --scope snapshot --snapshot-policy latest --target-source-id TARGET --target-path /restore/separate`. For multiple selections repeat `--mapping '{"scope":"paths","source_path":"/data","target_source_id":TARGET,"target_path":"/restore/separate"}'` in one draft (substitute a numeric TARGET in JSON). Selected file roots are supported. The backend persists the console's ordinary mapping rows; returned row IDs are mapping identifiers, not separate user-facing plans. Existing rows are reused and obsolete mappings explicitly disabled, never deleted. The revision-bound checklist includes before/after, scope, domain-generated resulting paths and clear save-only effects. Internal backup configuration IDs must not appear in ordinary user-facing confirmation text.

Saving retains latest-snapshot policy; the checklist's current snapshot is evidence, not a permanent pin. Save confirmation (`create_restore_plan`) creates no task, files, directories or automatic execution. A separate `restore_plan_run --source-id ID` draft reviews the then-current snapshot and all active mappings; only a new `run_restore_plan` confirmation dispatches. Explicit historical snapshot selection is available for that individual run. Group execution currently requires one destination Agent/root; multi-destination configuration is supported but must not be silently split into separate executions. All runs preserve skip-only conflicts, repository admission, scoped permissions, idempotency and durable receipts. Overwrite and source-directory overlap remain forbidden.

Add `--rule-id ID` to a policy/filter draft to edit instead of create. Submit only after reviewing the returned before/after and linked-configuration impact, with `update_backup_policy` or `update_file_filter_rule`. The service reauthorizes all affected configurations and preserves unspecified advanced settings. All new writes appear in the current key's operation audit feed.


### Configured sources, path analysis and explicit edits (0.9.0)

Flow 1.1 is “Run a backup of an already configured backup source”. Selecting a source is sufficient to prepare an all-configured-path checklist. A run changes no configuration and always requires a fresh explicit checklist confirmation. Optional older path-specific intent is rejected if it would silently widen to a multi-path source.

`wizard backup-source SOURCE_ID` reads the authoritative current configuration, including all paths and visible linked rules. `wizard candidates configured_source` excludes sources with no visible configuration. These are not reconstructed from task or snapshot history.

`wizard paths --source-id ID [--source-id OTHER_ID] [--path ABSOLUTE_PARENT ...] --limit 100` provides up to six bounded directory-only metadata listings through the existing Agent WSS channel. It never reads file contents, creates directories, or changes configuration. Root discovery, cached inventory, pagination and partial read failures are explicit. Recommendations must distinguish observed facts from inferred value and must be adopted by the user before becoming draft input.

`wizard create backup_paths --request-id UUID --source-id ID --add-path PATH --remove-path PATH` prepares only explicitly selected additions/removals. The signed checklist shows before/after scope and future scheduling effects. Confirm using `update_backup_directories` with the token on private stdin. The domain's ordinary configuration-update service preserves unchanged directory IDs, prevents broken recovery-plan links and keeps historical snapshots intact. Added paths are probed after confirmation; missing, changed or inaccessible paths prevent the save. Active jobs fence edits. No backup starts; a requested first run uses a separate new checklist. Directory removal is never file or backup-data deletion.


### Whole-source examples and unified configuration entry (0.11.0)

Help examples select a backup source, not a path: "1.1, use the existing configuration to back up Example backup source · demo now." All configured directories and current filters apply. "Now" is intent, not checklist confirmation. Include optional 1.4 editing in the existing run-checklist reply, not a separate mandatory question; respect an explicit request to keep configuration unchanged.

1.4 is **Create or edit a backup configuration**. `wizard configuration-source ID` returns an authoritative create/edit mode with scoped current metadata. Hidden configuration/resource reads fail rather than being treated as absent. Creation retains the original `backup` workflow. For existing configurations use `wizard create backup_settings --request-id UUID --source-id ID` with explicit path additions/removals and/or existing active `--policy-id` / `--filter-id`. Only explicit `--clear-policy` / `--clear-filter` detaches a rule. Omitted fields are preserved; repository, source identity, shared rule definitions and immediate execution are not editable here.

`wizard checklist DRAFT` binds before/after paths, both old/new rule revisions, effective schedule/retention/filter, future scheduling effects, and the single affected configuration. After approval submit `--confirmed update_backup_configuration` with the private checklist token on stdin. The same two-phase path verification, permission checks, active-task fences and recovery-plan linkage checks protect legacy path edits and settings edits. All selected changes commit atomically. Association changes do not edit shared records; explicit definition changes remain in 3.3/3.4 with their full impact checklists.

`--continue-backup yes` records the user-requested return to 1.1 in the durable receipt, but never starts a backup. After saving, refresh the source configuration, create a new run-only draft and obtain fresh backup confirmation. A prior run checklist is stale after configuration changes. A failed edit cannot continue using old scope. No pending backup is executed by draft creation, a menu number or configuration-save approval.
