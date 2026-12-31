# HyperFileLens for Codex

The `hfl-backup-ops` Skill uses the installed local `hflctl` CLI for authorized backup queries and reports. Under the connected account's organization and resource permissions, and only after a confirmed checklist, the wizard can create a new configuration from existing resources or submit one backup. Version 0.8.0 also supports confirmed source-host enrollment handoff, single skip-only restores, reusable restore plans and plan execution, and revision-bound policy/filter edits. That version could not reset configurations or delete resources. Overwrite restores remain unsupported. Version 0.9.0 runs the whole configured source without requiring typed paths and separately supports confirmed directory-list edits. Version 0.11.0 corrects source-level examples and adds a unified create/edit entry with confirmed per-source rule associations and separate backup continuation. Version 0.12.0 removes installation-method questions through read-only target routing and same-turn manual command delivery after checklist approval. Version 0.13.2 delivers the original HFL console PowerShell one-liner when a remote Windows source is explicitly selected, without an extra confirmation turn or any remote execution. The source package does not include a background process, platform binary, or MCP configuration.

For compatible servers, recovery-plan configuration checks the live destination directories before approval. The checklist distinguishes reuse from confirmed creation, lists nested missing directories in parent-first order, and shows whether the saved plan is enabled. Saving does not start recovery. A run requires separate approval; if a target has been removed, the run checklist can authorize recreating it before recovery.

The initial installer supports Apple Silicon macOS and native Windows 10/11. On Windows, use the local Codex CLI and Python; WSL is not supported. The client uses Python 3.6 or newer and only the standard library, without `pip`. Use a maintained Python version for normal operation. The launcher checks standard macOS and Homebrew installation paths so it does not depend on the project's working directory or desktop `PATH`.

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

On compatible self-hosted instances, adding a remote Linux source offers a
manual command and one owner-only `.jsonc` SSH input file together. The two
paths share the same short-lived enrollment. In the local file, enter the host
and SSH username, a password or an absolute private key path (or both), and an
optional port (default 22). Choosing **Start SSH installation** is the single
execution approval. The client uses one SSH session with strict host-key
verification, preferring the key before password authentication when both are
configured. It clears the password from the file before connecting and never
sends it to the HFL server. HFL verifies registration by receipt without
starting a backup. Pending legacy `.json` files stay usable; older instances
and the SaaS OAuth profile retain reviewed onboarding.

## Install and connect

Select the target Agent platform and an API key in the HFL console before copying the installation prompt. Codex keeps its verified native installer. Claude Code, Gemini CLI and Grok Build use the shared Skill and CLI archive with their platform-specific Skills installation flow. WorkBuddy uses its CLI + Skill Connector format and lifecycle. The `Other or not listed` option asks the receiving agent model to inspect official platform documentation and return a structured proposal for review before changing files. WorkBuddy marketplace review may be required before the Connector becomes available to users. The HFL preview masks the single-use code; copying the prompt includes its full value. A newly issued code is valid for up to 30 minutes, or until the selected API key expires, whichever is sooner. The prompt sends the code to the local CLI through noninteractive stdin to establish the connection without additional input. Paste the prompt only into the intended trusted local agent session. Never use a key as a command argument or paste it into chat. The one-time code is exchanged for the original API key selected in the console. The prompt never contains that key.


Detailed usage ships in the verified package as `skills/hfl-backup-ops/USAGE.md`, not in the page prompt. The installation prompt asks Codex to report the version, installation status and connection outcome separately, then show a compact goal-oriented Quick start home page after verified connection. Examples are not appended by default; direct natural-language goals skip the menu, and the advanced entry preserves the existing two-level flow IDs for experienced operators. When a user describes a backup directory instead of giving an absolute path, the Skill verifies bounded candidate paths on the selected source Agent and asks the user to choose or confirm the returned directory before preparing a configuration. After a verified directory, repository, policy and filter choices are shown together; repositories are grouped by type and usability is checked before the configuration checklist. The first-backup guide reviews saving the configuration and starting the first backup together, then submits both with one confirmation. A save-only request remains available.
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

### Personal Edition backup targets

For new configurations, use `wizard candidates repository --source-id SOURCE_ID` when flow 1.4 advertises `source_scoped_repository_candidates`. Personal Edition shares the console's source-owner and managed-repository rules. Generic repository inventory remains unchanged. Target preflight and checklist preview do not acquire write locks or probe storage; final submission revalidates under lock. Restore destinations may contain multiple missing directory levels; the checklist lists parent-first creation steps and an explicit run-plan confirmation can authorize creating them before restoring. Deploy the matching Host and platform extension for this flow. Generic server errors include the request ID when HFL provides one in the expected format.

## Native platform validation

The console advertises Apple Silicon macOS and native Windows 10/11. Windows requires the local Codex CLI and Python; WSL is not supported. Linux has a native bootstrap candidate but is not yet advertised. Headless Linux and Intel Mac are not currently advertised. The installer checks the private configuration location before registration without replacing an existing connection. Automatic enrollment uses the code from the copied HFL prompt, with no separate terminal input.

For candidate testing, download the HFL-hosted `/api/v1/agent-integration/plugin-release/install.py` from a trusted instance, inspect it, then invoke it in your native terminal. The bootstrap detects the execution environment itself; there is no platform argument. For automatic enrollment use `--connect-stdin --key-id` with the public HFL key ID. In Codex, start the installer in a terminal session, wait for `HFL_ENROLLMENT_READY`, and send the one-time code and a newline to that session. The installer reads it without terminal echo and pipes it to the verified CLI. A caller can also supply the token via a noninteractive stdin pipe. A supplied token saves the selected API key without rotating it in HFL. Do not put codes or credentials in command arguments. Use a disposable `CODEX_HOME` and HFL test tenant. For the store probe alone, run the bundled `hflctl.py check-store`: it tests the configuration directory with a non-secret temporary file without changing the active connection.

### Installation-prompt acceptance

Use an isolated HFL tenant, a disposable local client profile and test credentials. Generate a fresh prompt for each run. Check a supported native terminal session and a noninteractive pipe. Check the shared-package route in a supported client when the native installer is incompatible.

1. Paste the complete prompt once. Verify that setup proceeds without a second confirmation or token entry. Check that the selected route performs one redemption after package verification.
2. Verify the separate installation and connection results, the intended HFL instance, the selected key ID and the organization through `context --json`. The conversation uses the fixed installation, connection and API key validity bullets and Quick start Markdown in the Skill. Verify the reported account and key expiry (distinct from the enrollment deadline), including a key with no expiration. The menu remains compact, with **View all features** at item 8 and no inline menu or routine diagnostics. Confirm the installed CLI can perform a permitted read with the saved connection.
3. Repeat with an invalid archive digest. Verify the installer stops before enrollment. Repeat with an expired test token and verify the failure preserves any prior connection and does not cause another redemption or an automatic route switch. Check that the copied prompt distinguishes the token deadline from API key validity.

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

The wizard requires HTTPS under the deployment certificate policy (origin-scoped compatibility by default for single-node deployments), an active integration identity, and the current user's domain permissions. Configuration creation, backup execution and rule management are checked independently against those permissions. Every business write requires the server-issued checklist and explicit confirmation. Implemented host and restore operations use the same confirmed flow; server-advertised console deletion uses a separate impact checklist and one explicit confirmation.

Version 0.13.3 keeps verified help to two levels of numbered action names and a short invitation to choose a number or describe a goal. Unavailable actions are omitted without renumbering; status badges, workflow instructions and examples stay out of the menu. Installation guidance still shows the two general requests in `USAGE.md`. The selected flow explains prerequisites and presents the mandatory checklist where required.

Version 0.13.4 uses the console's Step 3 configuration projection for one-time restore. The plugin lists only visible, supported Agent sources and then lists available snapshots for the selected source. A complete, empty snapshot result offers the existing backup flow for that source; a denial or query failure does not. Choosing that backup still requires a separate checklist and confirmation.

Version 0.13.5 lists visible backed-up file and directory roots for the exact snapshot the user selects. An empty root list is not an empty snapshot list. This inventory reads snapshot metadata, not the source filesystem or its current backup configuration.

A bare `1.1` selects the flow only. The Skill lists visible configured sources and requires explicit selection even if only one is returned. It reads the selected source's configured paths rather than asking the user to supply them or inferring them from task history. No task is submitted until the user confirms the exact checklist. Interaction acceptance cases are in `tests/wizard-interaction-cases.md`; CLI unit tests verify the read-only inventory transport but do not establish model-level compliance.

Use `hflctl wizard help` for the two-level capability menu, or describe the goal directly. For 1.1, choose an explicitly selected already configured source using `wizard candidates configured_source`, read `wizard backup-source ID`, and create `wizard create backup --request-id UUID --source-id ID --run-now yes`. The complete current configured path list is loaded on the server and bound to the checklist. The normal backup admission service decides repository compatibility; the integration does not impose an extra S3-only filter. `wizard checklist DRAFT_ID` returns the finalized list and a short-lived token bound to the API key, optional legacy device, version and linked resources. Show the checklist first; only after explicit user confirmation invoke `wizard submit DRAFT_ID --version VERSION --confirmed run_existing_backup` and send the token through private stdin. If no response arrives, use `wizard show` to reconcile, not automatic retry. The receipt identifies the submitted backup; it does not assert completion.

Restore drafts can now be submitted through the non-overwriting flow described below, after repository admission and explicit checklist confirmation. Repository S3/SMB credentials use a private local file. For standard cloud S3 in the beginner flow, `wizard s3-quick-input` creates a catalog-bound file for region, AK, SK and optional STS token; only an explicit `wizard s3-quick-create` submits it. Use the separate reviewed workflow for other repository types, custom S3 or native Windows. Never ask for credentials in chat or put them in draft fields.

### Create a backup configuration from existing resources

On servers advertising `multiple_source_paths` in flow 1.4, use `wizard create backup --request-id UUID --source-id ID --repository-id ID --source-paths /data/music /data/photos --run-now no`. Pass 1–100 directories as separate arguments. The `multiple_source_paths` capability advertises the limit on the connected server. HFL derives `Backup-01-<source name>` with the same fixed English prefix as the console, regardless of the interface language. The source name is preserved. Legacy language hints are accepted but ignored; explicitly named legacy drafts remain supported. Optional `--policy-id` and `--filter-id` reuse existing rules without changing them. Without a policy there is no schedule. Pass `--run-now yes` for the first-backup guide or an explicitly requested first run. The combined checklist asks for approval to save and start the backup in one operation.

Show the generated name, every exact path, repository route, effective policy/filter and the operation in the server checklist. With a review binding, `wizard save-reviewed` accepts `--save-and-run` for the combined operation or `--save-configuration` for save only. On explicit approval, use `wizard submit ... --confirmed save_backup_configuration` or `--confirmed create_and_run_backup` with the checklist token on private stdin. HFL verifies every directory before persistence and rechecks permission, resource readiness and the reviewed settings under lock. Agent heartbeats and repository metrics refreshes do not invalidate a configuration checklist; real changes to what will be saved or where it will back up do. After upgrading from the older checksum format, refresh any pending creation checklist; the draft selections are preserved.

Configuration conflicts include a safe reason code, stage, and request ID when available. Inspect `wizard show` first if submission is rejected or its outcome is uncertain: reuse a saved receipt and never create a duplicate. If the plan changed, show the affected settings and obtain a new confirmation. A save-only receipt contains the generated name and configuration ID, with no initial backup. A rejected first run retains the saved configuration; a subsequent run needs its own run-only checklist. Flow 1.4 edits use the separately confirmed directory and rule-association workflow below; no existing configuration or shared rule is overwritten by creation.

After an immediate backup is submitted, the Skill offers **View backup status** for that task. Once the task succeeds and a recovery point is available, the next actions depend on the same source's plan: configure a plan or run a one-time restore when none exists, or run, modify, or use a one-time restore when a plan exists and the actions are available. After saving a runnable plan, the Skill shows its execution checklist in the save receipt reply. Selecting **Run the recovery plan** on that checklist confirms and submits the run in one step.

### Additional read-only operations

Snapshot inventory can filter by a selected source, exact configured snapshot directory, and an offset-aware creation-time window of at most 31 days. The wizard flag still applies. This reads metadata only and does not execute restoration.

The connected account can use `operations tasks backup|restore`, `operations task TASK_UUID`, and `operations health source|repository|alerts` where its task/resource/alert permissions allow them. These reads do not return raw errors or logs or perform remediation. `operations audit --start START --end END` requires the account's existing audit permissions and remains limited to the current key's wizard writes, not the entire organization audit stream. No deployment UUID allowlist is needed.


### Dedicated rules

Dedicated rule creation follows the account's normal rule management permissions and requires a confirmed checklist. `wizard create backup_policy` accepts a daily time, IANA timezone, daily retention days and minimum recent points. `wizard create file_filter_rule` accepts newline-separated exclusion patterns and optional cache/filesystem/size settings. A checklist must be shown and confirmed with `create_backup_policy` or `create_file_filter_rule` before saving. Saving a rule does not attach it, overwrite an existing rule, or start a backup. File-level impact preview is not available. Existing rule edits use a rule ID, preserve unselected fields, and require a new signed checklist with before/after values and every affected configuration; changed revisions invalidate confirmation.


### Extended confirmed operations (0.8.0)

In the beginner device choice, `2 Linux` prepares a new Linux source directly;
`2` without a known OS asks only for the OS. The existing-source lookup is an
explicit branch (`wizard host-route --beginner-remote existing`), not a prerequisite
for onboarding. A new-source route is not permission to start installation.

Source Agent onboarding routes by target instead of asking users to choose an installation method. The read-only `wizard host-route` detects the native CLI OS: an explicit current-machine target defaults to local installation; remote Linux defaults to SSH using existing keys; remote macOS/Windows default to manual commands. A different target OS implies remote, while a matching OS without a location needs one target clarification. Explicit manual requests are honored on any OS. It never loads connection credentials, probes SSH, creates a draft or installs software. Existing explicitly requested advanced SSH installation remains supported for other OSes; these defaults are UX policy, not a removal of platform support.

Source Agent onboarding supports manual copy-paste commands and explicitly authorized native-local or SSH installation. Use `wizard create host --request-id UUID --platform linux|macos|windows --deployment-method manual|local|ssh`; `--host-name` is optional. SSH requires the selected `--remote-host`, `--remote-user`, and optional `--remote-port` (22 by default). The reviewed checklist binds the deployment method, remote endpoint/account, TLS policy and process-only Windows execution-policy override. No probe or installation is allowed before human approval.

After confirmed `prepare_host_enrollment`, use `wizard install-command DRAFT --show-sensitive-command` to deliver the short-lived command and execution instructions privately to the user. The confirmed integration path uses `apps.node.services.internal.enrollment_installation`; the console retains its own existing builder. Commands are sensitive, no-store responses; capabilities never enter checklists, receipts or audit metadata. The confirmed Windows renderer uses request-scoped certificate handling, requires HTTP 200 and disallows redirects. Private `export-host` is retained as a fallback, not the default manual experience.

For remote Windows, an explicit source-host selection uses `wizard windows-install-command --request-id UUID --show-sensitive-command` on servers advertising `windows_remote_manual_command: same_turn_on_explicit_selection` and `windows_remote_manual_command_format: console_powershell`. The dedicated HTTPS endpoint issues its own short-lived credential and returns a byte-for-byte equivalent of the original console `-Command` one-liner for the same inputs. With certificate verification disabled, the original Windows wrapper uses a TLS exception in its child PowerShell process; do not describe this as a per-request exception. It neither installs nor starts a backup; use `wizard show DRAFT` for the receipt, and reuse the same request UUID if the outcome is uncertain. On a server without this API, use the existing web console. Do not generate a command in the client.

Other manual onboarding does not require an IP, login account or custom label. Present the real checklist first; its confirmation authorizes enrollment preparation and command delivery, not remote execution. Immediately after confirmed submission, return the server-generated command and target-terminal/account instructions in the same turn, with exact localized expiry and TLS/capability warnings. Do not ask an extra “generate command?” question or invent a fallback command. Retain valid draft context across service failures; verify the durable receipt before retrying any uncertain installation. Registration and recorded online status are checked separately, and do not create a configuration or backup.

With explicit approval covering installation, `wizard install-host DRAFT --confirmed-installation` runs the approved local/SSH deployment. SSH uses existing keys/ssh-agent, strict known-host checks, no password prompts, no forwarding, no project SSH config and no implicit privilege escalation. Windows targets require preconfigured OpenSSH and PowerShell; RDP/WinRM are not implemented. Unavailable connections return manual commands and instructions. Bootstrap content travels on stdin rather than argv/environment; process output is suppressed. An exclusive non-secret local attempt marker prevents duplicate runs after uncertain results; never remove it as an automatic retry strategy. After execution or timeout, query the durable HFL receipt. `registered` and recorded availability are distinct from backup success. Configure backup separately after registration.

One-time `restore` drafts pin a snapshot and exact backed-up root. Recovery-plan configuration instead groups mapping rows into **one plan per source**, matching the console. `wizard restore-source ID` reads the existing mappings and configured backup paths. Ask whether to use **entire snapshot (recommended for fewer configuration steps)** or **selected backed-up paths**, unless the user already specified the scope. “All backed-up paths” means one whole-snapshot mapping, not one plan per path.

For an entire snapshot use `wizard create restore_plan --request-id UUID --source-id ID --scope snapshot --target-source-id TARGET --target-path /restore/separate`. For multiple selections repeat `--mapping '{"scope":"paths","source_path":"/data","target_source_id":TARGET,"target_path":"/restore/separate"}'` in one draft (substitute a numeric TARGET in JSON). Selected file roots are supported. The backend persists the console's ordinary mapping rows; returned row IDs are mapping identifiers, not separate user-facing plans. Existing rows are reused and obsolete mappings explicitly disabled, never deleted. The revision-bound checklist includes before/after, scope, destinations and clear save-only effects. Internal backup configuration IDs must not appear in ordinary user-facing confirmation text.

Saving stores mappings independently of backup snapshots. The save checklist shows scope and destination actions, including every approved nested folder creation. To run a plan, list recovery points with `wizard restore-plan-snapshots ID --page 1`. The list reports compatibility and missing plan paths. Then prepare `wizard create restore_plan_run --request-id UUID --source-id ID --snapshot-id SNAPSHOT_ID`; when a destination is missing, add `--create-missing-target-directories yes`. The run checklist binds the selected snapshot and shows the actual resulting paths for all enabled mappings plus any parent-first directory creation. Only a separate `run_restore_plan` confirmation dispatches. With `multiple_destination_groups: same_target_agent`, each `--mapping` can use the same target directory or its own target directory on the selected Agent. The run submits one restore task for those mappings. Runs use skip-only conflicts, repository admission, scoped permissions, idempotency and durable receipts.

Add `--rule-id ID` to a policy/filter draft to edit instead of create. Submit only after reviewing the returned before/after and linked-configuration impact, with `update_backup_policy` or `update_file_filter_rule`. The service reauthorizes all affected configurations and preserves unspecified advanced settings. All new writes appear in the current key's operation audit feed.


### Configured sources, path analysis and explicit edits (0.9.0)

Flow 1.1 is “Run a backup of an already configured backup source”. Selecting a source is sufficient to prepare an all-configured-path checklist. A run changes no configuration and always requires a fresh explicit checklist confirmation. Optional older path-specific intent is rejected if it would silently widen to a multi-path source.

`wizard backup-source SOURCE_ID` reads the authoritative current configuration, including all paths and visible linked rules. `wizard candidates configured_source` excludes sources with no visible configuration. These are not reconstructed from task or snapshot history.

`wizard paths --source-id ID [--source-id OTHER_ID] [--path ABSOLUTE_PARENT ...] --limit 100` provides up to six bounded directory-only metadata listings through the existing Agent WSS channel. It never reads file contents, creates directories, or changes configuration. Root discovery, cached inventory, pagination and partial read failures are explicit. Recommendations must distinguish observed facts from inferred value and must be adopted by the user before becoming draft input.

`wizard create backup_paths --request-id UUID --source-id ID --add-path PATH --remove-path PATH` prepares only explicitly selected additions/removals. The signed checklist shows before/after scope and future scheduling effects. Confirm using `update_backup_directories` with the token on private stdin. The domain's ordinary configuration-update service preserves unchanged directory IDs, prevents broken recovery-plan links and keeps historical snapshots intact. Added paths are probed after confirmation; missing, changed or inaccessible paths prevent the save. Active jobs fence edits. No backup starts; a requested first run uses a separate new checklist. Directory removal is never file or backup-data deletion.


### Whole-source backup and unified configuration entry (0.11.0)

Flow 1.1 selects a backup source, not a path. All configured directories and current filters apply. "Now" is intent, not checklist confirmation. Include optional 1.4 editing in the existing run-checklist reply, not a separate mandatory question; respect an explicit request to keep configuration unchanged.

1.4 is **Create or edit a backup configuration**. `wizard configuration-source ID` returns an authoritative create/edit mode with scoped current metadata. Hidden configuration/resource reads fail rather than being treated as absent. Creation retains the original `backup` workflow. For existing configurations use `wizard create backup_settings --request-id UUID --source-id ID` with explicit path additions/removals and/or existing active `--policy-id` / `--filter-id`. Only explicit `--clear-policy` / `--clear-filter` detaches a rule. Omitted fields are preserved; repository, source identity, shared rule definitions and immediate execution are not editable here.

`wizard checklist DRAFT` binds before/after paths, both old/new rule revisions, effective schedule/retention/filter, future scheduling effects, and the single affected configuration. After approval submit `--confirmed update_backup_configuration` with the private checklist token on stdin. The same two-phase path verification, permission checks, active-task fences and recovery-plan linkage checks protect legacy path edits and settings edits. All selected changes commit atomically. Association changes do not edit shared records; explicit definition changes remain in 3.4/3.5 with their full impact checklists.

`--continue-backup yes` records the user-requested return to 1.1 in the durable receipt, but never starts a backup. After saving, refresh the source configuration, create a new run-only draft and obtain fresh backup confirmation. A prior run checklist is stale after configuration changes. A failed edit cannot continue using old scope. No pending backup is executed by draft creation, a menu number or configuration-save approval.


### Backup target repository onboarding (0.14.0)

With `navigation_version: 2`, Backup adds **1.5 Deregister a backup source**. Resource navigation is **3.1 Manage backup sources; 3.2 Manage backup repositories; 3.3 Manage proxy hosts; 3.4 Manage backup policies; 3.5 Manage file filters**. Each entry exposes its own allowed actions; the generic deletion menu is removed. Add from 3.1/3.3 reuses 1.2/1.3, and the A0 backup-target shortcut still enters Add directly. Deletion permissions, risk checklists and confirmation are unchanged. Older servers retain their advertised flow meanings; a legacy repository lookup is not proxy management.

`wizard repository-options` reports the current permitted types and enabled S3 Provider Catalog/regions. `wizard create repository` accepts only non-secret, type-specific intent for `s3`, `nas`, or `proxy_fs`. Object storage defaults to `new` Bucket mode without asking the user. Missing Bucket/prefix/name are generated once in the durable draft using the UI rules: `hfl-YYYYMMDDHHMMSS`, `hfl<year-last-digit><A–L month><DDHHMMSS>/`, and `<Provider Catalog display_name> (<Bucket>)`. An explicit existing Bucket/name/prefix is preserved. The selected Catalog region supplies the URL style when configured; custom explicit styles are kept, otherwise the style is `auto`. Target NAS requires an NFS/SMB location and visible proxy; disk storage requires a selected proxy and its absolute base directory (the domain initializes an HFL-managed child).

Review `wizard checklist DRAFT_ID` before explicit approval. Submit with `--confirmed create_repository` and the private confirmation token on stdin. After explicit checklist approval, generate the local input file immediately with `wizard repository-credentials-template --repo-type s3 --draft-id DRAFT_ID` (or `smb`) and provide its clickable path for local filling. It is an empty 0600 JSON file in the private HFL directory, not a credential import or a repository write. The local helper never loads the saved connection or contacts HFL. Supply authentication only through `--repository-credentials-file`, under the same POSIX ownership, permissions, single-link, symlink and size safeguards as NAS source credentials. Generated inputs are removed only after an accepted repository submission; they are retained on errors/timeouts. User-supplied files are never automatically removed. Credential fields are never accepted in draft selections or returned in receipts/audit metadata. Native Windows private-file input must use the console instead.

The adapter reuses the console serializer and create-only domain service, including organization/type authorization, quotas, encrypted secrets, proxy checks, location claims and async initialization. A durable idempotent receipt exposes current status/health without claiming readiness. No source, backup configuration or backup task is created. Run backend contracts with `python manage.py test apps.agent_integration.tests.test_wizard_repository` in an isolated test database; CLI contracts are included in `python -m unittest discover -s integrations/codex-plugin/tests`.

### S3 onboarding defaults and private input (0.14.1)

The 3.2 Add action asks only for consequential missing provider/region or custom endpoint/TLS information. NAS names also follow `NFS/SMB(server/share-leaf)` and local-disk names follow `<Proxy name>-repo-YYYYMMDDHHMM`. Name, new Bucket and prefix default generation follows the console naming helpers; it is persisted server-side so retries and region-only revisions do not silently rename the target. Blank credential templates reject submission until required fields are filled locally. Filling credentials does not change the reviewed destination or authorize another operation.

## ChatGPT desktop SaaS candidate

The market candidate and the HFL-hosted single-node installer are independent distributions of the same CLI and workflows. The generated market Skill is SaaS-only; it does not load the standalone `.env` or use its API key. It uses the browser to authorize one HFL organization, stores its credentials in macOS Keychain, and shows the connected organization via `context --json`. Reconnecting and choosing a different organization does not move any old drafts to that organization. Uninstalling the Skill does not revoke the authorization.

```sh
# Run from integrations/codex-plugin; building never uploads or publishes.
python3 scripts/build_marketplace.py /absolute/path/to/output
# Optional: a separately named non-release candidate pinned to a trusted staging hostname.
python3 scripts/build_marketplace.py /absolute/path/to/preview --preview-origin https://hfl-staging.example.test \
  --local-catalog /absolute/path/to/new-saas-catalog
# Register the extracted candidate on the tester’s Mac; this does not publish it.
codex plugin marketplace add /absolute/path/to/new-saas-catalog
# For same-Mac localhost testing, optionally pin the known development CA in the preview CLI.
python3 scripts/build_marketplace.py /absolute/path/to/localhost-preview \
  --preview-origin https://localhost:11443 --preview-ca ../../deploy/nginx/certs/root-ca.crt \
  --local-catalog /absolute/path/to/new-localhost-catalog
```

`--preview-ca` is restricted to loopback previews, keeps HTTPS verification on and is never used by a production market build. It does not change the browser's trust settings: use a browser that trusts the serving certificate, or test with a staging hostname and a valid TLS chain.

On the same Mac, run the plugin's setup after installation or ask for the five latest backup tasks. Both check the connection first without opening a browser. If prompted to sign in, either select **Connect HyperFileLens** (when available) or reply **Sign in** in the same session, or copy the displayed absolute `hflctl auth login` command and run it in your local Mac terminal. Choose one method; if you use the terminal, tell the conversation after authorizing. The Skill runs the installed launcher's `auth login`; the user signs in, chooses the organization and authorizes in the system browser. After the loopback callback, HFL shows a result page in the browser's HFL language (English fallback) without a code or state in the result URL. The page confirms receipt, not that the connection has been stored. Deploy the HFL frontend containing `/auth/hfl-integration/result` before distributing this plugin version. Keep the local command session open until it returns, then verify `context --json`. If the desktop session cannot launch the browser, receive the callback or access Keychain, `auth login` in the local terminal is still available. A deferred query may continue only for the confirmed organization; a deferred write is not resumed automatically. `auth logout` disconnects the **local** SaaS profile; use **HFL → Agent Integration → ChatGPT desktop authorizations** to revoke a server authorization. Existing standalone credentials and queued tasks are unaffected. The Skill receives authorized business results; it does not receive the OAuth credentials or signed checklist material. For SaaS manual Agent installation, export the confirmed private installer file instead of displaying an enrollment credential in chat. Remote Windows uses the same supported manual installation capability with an explicit checklist before issuance; the existing standalone fast path is unchanged.

### Private production candidate delivery

Build production ZIPs in the private `oneprolabs/hyperfilelens-ee` Actions workflow, from a fixed Host commit. The production bundle points to `https://app.hyperfilelens.com` and never uses preview flags. The uploaded Artifact contains the exact marketplace ZIP, the extracted QA catalog in a separate tarball (which preserves executable modes), SHA-256 checksums and the source revision. Do not commit or publish these binaries in the public Host repository. Keep the verified ZIP unchanged for external review.

### Staging and rollout checklist

- Deploy the integration schema through `agent_integration.0010_desktop_oauth` and deploy current server code before enabling `HFL_INTEGRATION_OAUTH_ENABLED=true`. The managed SaaS TEST and PROD deployments default it to `true`; the matching `TEST_INTEGRATION_OAUTH_ENABLED` or `PROD_INTEGRATION_OAUTH_ENABLED` repository variable can explicitly set `false` on redeploy. The backend default stays off for standalone deployments. Require the correct HTTPS tenant origin and certificate; no TLS-verification exception is supported for SaaS OAuth. Configure the reverse proxy to apply the existing trusted HTTPS and client-address policy to the OAuth endpoints.
- Put staging and production on distinct origins. Do not upload the `preview` ZIP. Verify the market ZIP metadata and desktop-only requirements separately in the publishing portal; this build is not a claim of approval.
- Run on a Mac with no old SaaS profile and a non-production HFL tenant. Complete browser consent (including multiple organizations), verify an existing task, then exercise the full `wizard help` matrix for both distributions. Test explicit checklist confirmation for writes, denial after revocation, and preservation of the old standalone connection.
- Expired OAuth authorization request and token-verifier retention can be managed with `python manage.py prune_desktop_oauth` on a maintenance schedule. Disabling the OAuth switch prevents new consent, refresh, and runtime OAuth requests while leaving standalone keys unchanged. Keep authorization/audit and operation receipts for investigation and do not manually delete the active records to roll back.

### Confirmed console deletion

The connected server advertises supported operations under `wizard help` → `deletion_operations`.
Use `wizard deletion-candidates OPERATION`, then `wizard create deletion --request-id UUID
--deletion-operation OPERATION --target-id ID` and `wizard checklist DRAFT`. Repeat `--target-id` only
for a supported batch and select `--force` only when expressly requested and supported. Review the
exact targets, risk, retention, blockers and consequences with the user; only then submit
`--confirmed execute_deletion`. Do not display checklist tokens or ask users to type console protocol
keywords. Reconcile progress and uncertain outcomes with `wizard show DRAFT`; do not resubmit blindly.
Older servers do not offer this capability and have no fallback delete route.

### Personal subscription upgrade

Version 0.15.30 supports clickable Stripe payments on compatible Host and platform revisions with enabled personal billing and verified HTTPS. `hflctl wizard help` advertises **View my plan and upgrade** only for supported Personal Edition connections. `hflctl billing catalog` is read-only; `stripe_payment_links` advertises the clickable option. The plugin shares the console's published plan prices, the Stripe configuration and checkout reconciliation. Draft or retired plans cannot be purchased, and a platform self-service pause blocks new Checkout offers without hiding the catalog.

After the user explicitly selects a plan and cycle, run `hflctl billing links --target PLAN --cycle CYCLE --catalog-version VERSION`. For a quota recommendation, substitute `--meter storage` or `--meter tokens` for `--catalog-version`. Present **Confirm upgrade in Stripe** and **Upgrade your plan in HyperFileLens** as clickable alternatives; do not ask for a second chat reply or open a browser automatically. The Stripe link is a short-lived HFL handoff for the selected offer, not a Stripe session URL. Clicking it opens the targeted Stripe flow without HyperFileLens sign-in. Opening a link does not charge the customer. Normal browser clicks continue automatically; browsers that do not provide user-activation metadata offer a Continue to Stripe button in the browser, so link previews do not launch payment.

The separate HyperFileLens option opens standard **Plans & Pricing** and may require normal sign-in. It is never an automatic fallback from Stripe. Previously issued links retain their original restrictions. Check `billing status --target PLAN` after payment; activation is driven by verified Stripe reconciliation, not by returning the browser to the console.
