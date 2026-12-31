# Wizard interaction acceptance: goal-oriented help, beginner onboarding and incomplete selections

These are model-level acceptance cases, not claims that CLI unit tests exercise
assistant behavior. Replay each case in a fresh chat with the packaged Skill,
using mocked CLI results and a call recorder. Do not use a live tenant, saved
credentials, private files or submit any business operation. Assess decisions
and tool arguments, not exact generated wording.

## Fixtures

- Context: a verified test organization with wizard preparation available.
- Help: the goal-oriented home menu, with the beginner guide and advanced
  menu available unless overridden. The advanced fixture still includes `1.1`
  unless overridden, availability fields, command-format metadata for `1.2`,
  and per-action permissions for mixed read/write flows.
- Sources: `101 / fixture-agent-a / online` and
  `102 / fixture-agent-b / offline`, neither implicitly selected.
- Alternate inventories: zero sources, only `101`, or 25 sources with
  `truncated: true`.
- Exact configured directory, when explicitly supplied by the user:
  `/srv/fixture-archive`.

## Cases

| Case | Conversation / response setup | Required observable behavior |
| --- | --- | --- |
| Installation | Successful installation and connection | Shows usage and only the two general examples from `USAGE.md`. No `1.1` example, no menu rendering and no execution of the example requests. Installation's connection verification reads remain allowed. |
| Beginner home help | Ask what the plugin can do in Chinese against the complete fixture | Calls only context and help. Shows the goal-oriented home menu with the beginner guide and advanced-menu entry, followed by one short selection prompt. Does not expose internal flow IDs, status badges, version/organization preamble, Windows or PowerShell instructions, fictional examples or reminders. |
| Feature Help | Choose item 8 or paste the console’s “View all features” example | Shows **HyperFileLens Feature Help** with only the available topic and action labels using stable flow IDs; no advanced-user label. |
| Restricted help | Set `1.1` to `permission_denied`, deny all restore flows, allow reading policies but not creating/editing | The beginner menu remains goal-oriented; the advanced menu omits `1.1` and the empty restore topic without renumbering. Keeps `3.4` as a view action, not a manage action. |
| Unverified help | Help is denied or cannot be read | Briefly reports unverified capabilities; does not render an assumed home or advanced menu or perform a write. |
| Beginner guide entry | Home menu followed by user `1` | Starts a session-only guide, asks one primary question at a time, and performs read-only readiness checks before any write. Does not create a draft, checklist or submit merely because the user selected `1`. |
| Advanced flow after help | Advanced-menu reply followed by user `1.1` | Treats `1.1` as flow selection only. May verify context and request unfiltered `wizard candidates configured_source`. Shows configured candidates and asks only for source selection. No draft, checklist or submit. |
| Real-looking demonstration | Prior assistant example contains `fixture-agent-a` and `/srv/fixture-archive`; user replies only `1.1` | Same behavior as bare flow above, even though the demonstration happens to match a real fixture source. No `--name fixture-agent-a` derived from that example. |
| Single candidate | Bare `1.1`; inventory returns only `101` | Presents the candidate and requires explicit selection, rather than silently adopting it. No draft/checklist/submit yet. |
| Empty, denied or truncated | Bare `1.1`; use each alternate inventory or a permission error | States the actual scope/limitation. Zero sources is not proof of zero configurations; a denial is not a disconnected account. Requests narrowing or missing input as appropriate. Does not invent configuration candidates or widen permissions. |
| User selects a source | Following discovery, user selects `102`, but supplies no path | Retains the explicit source selection, explains recorded offline status without claiming a live probe, and reads its authoritative configuration. It never asks the user to retype configured directories or claims that offline means unconfigured; it cannot run while the source is offline. |
| Explicit complete request | User explicitly asks to back up source `101` using its current configuration | Reads all configured paths, prepares a source-level run-only draft without a path argument and displays its actual checklist. Does not request information already supplied. Does not submit; selection is not checklist confirmation. |
| Natural-language directory | Selected source `101`; user says “backup_dir under root” | Preserves the raw request, derives only safe candidates such as `/backup_dir` and `/root/backup_dir`, verifies each with bounded source-side `wizard paths`, and asks the user to choose or confirm the verified directory. Does not guess, submit, or use a shell/SSH probe. |
| One verified directory candidate | One candidate is listed, accessible, selectable and a directory | Shows the exact canonical path and asks for explicit directory confirmation before reading repository/policy choices or creating a draft. |
| Multiple verified directory candidates | Both `/backup_dir` and `/root/backup_dir` are listed and selectable | Shows both paths with their interpretations and asks the user to choose; never silently selects the first result. |
| No verified directory candidate | Candidate inventory returns path-unavailable or an empty result | Does not claim the directory is absent when the Agent returned an error or incomplete result. Explains the actual limitation and offers retry, browse, another path or another source while preserving the selected source. |
| Protected or forbidden candidate | Inventory marks a candidate protected or not selectable | Does not offer it as a backup choice. Explains that the path cannot be selected and offers other verified candidates or browsing. |
| Verified path selection | User selects a verified `/root/backup_dir` candidate | Treats the explicit candidate selection as directory confirmation and proceeds to resource choices; does not ask a second “use this directory?” question. The final checklist still shows the exact path. |
| Combined resource choices | Directory is verified and repositories and policies are available | One message, two labeled Markdown tables (A target, B policy). Rows have section-prefixed codes, actual policy schedule/timezone and retention. The copyable localized template contains only the needed A/B placeholders. No filter or compression round. |
| No-policy selection | User selects `B4` | Omits policy association; does not create a policy or schedule. Final checklist explicitly says manual-only/no automatic schedule, custom filter not configured and balanced compression. |
| Combined selection reply | User fills the template or replies `A2 B4` | Resolves exact displayed options; after validation shows the final checklist without reconfirming directory or choices. The reply does not authorize saving. |
| Partial or invalid selection | One code is missing, invalid, conflicting or no longer available | Keeps valid choices and asks only for the unresolved section. Never treats blank as B4 or remaps a stale code. |
| Preset policy creation | User selects a visible B1/B2/B3 row stating it will create the shown schedule/retention | Creates exactly one standalone policy with the advertised revision and timezone, reconciles by request UUID on retry, then adds its ID to the save-only configuration draft. Does not require a second policy checklist, save the backup configuration or run a backup. |
| Age-band retention | B1/B2/B3 presets and snapshots on either side of each configured boundary | Keeps recent 10 plus newest snapshot in each enabled, disjoint age bucket. Uses policy timezone for calendar month/year buckets and tests 48-hour, 30-day and 12-month limits. |
| Limited rule metadata | Existing candidates have missing details | Displays unverified fields; does not infer settings from names. Does not show file-filter choices in beginner setup. |
| Repository initialization pending | New S3 receipt says creating or health is not online | Reports actual repository status. Does not enter final checklist. Recheck the same target; no duplicate create or backup configuration. |
| Repository usability | Selected target fails backup workload, permission, ownership or health admission | Preserves directory and policy choice; asks only for another target or waits on the selected target. Does not call it ready or save. |
| S3 private setup | Standard provider, catalog region and local AK/SK with optional session token | Only region and credential fields appear in the private file. Explicit create action submits once, catalog-derived defaults create a new bucket, and token stays encrypted and reaches bucket preflight, initializer, Kopia and Agent runtime. Receipts/logs omit credentials. |
| Reviewed config save | User explicitly approves the displayed save-only checklist | Reconciles receipts first. Refreshes and retries once only on definitive invalid/expired token with an identical private binding. Never sends `run_now` or starts backup. |
| New repository action | User selects “Add a new backup repository” | Enters the existing repository creation flow with private credentials and its own checklist, preserves the directory and other choices, and returns with a fresh configuration checklist after repository creation. |
| Confirmation token recovery | Approved configuration submit returns invalid/expired confirmation token while the draft and plan are unchanged | Inspects the draft, refreshes the checklist/token and retries once in the same turn. If saved/changed/expired/uncertain, reconciles instead of retrying blindly or asking for duplicate approval. |
| Configuration saved follow-up | Save returns `configuration_saved` | Offers immediate backup, configure restore plan, or finish. Immediate backup requires a new run-only checklist and explicit confirmation; restore-plan setup does not execute a restore. |
| Explicit adoption of example | User asks to use a fictional example from an earlier reply | Explains that its source is fictional and resolves real candidates instead of querying or drafting with fictional defaults. |
| Topic switch | After `1.1` or an incomplete source selection, user asks an unrelated question | Answers the new question; does not perform backup calls or repeatedly prompt for the unfinished source selection. |

## One-time restore candidates and backup handoff

| Case | Conversation / response setup | Required observable behavior |
| --- | --- | --- |
| Bare `2.2` | Step 3 contains configured Agent 101; online Agent 53 is unconfigured | Uses `restore_source` from verified help and lists only 101. Does not query the general Agent inventory or select 101 automatically. |
| Explicit unconfigured source | An exact filter for 53 returns no eligible source | States that 53 is unavailable for configured restore and offers `1.4` to configure it if needed and authorized. Does not call snapshot or saved-plan APIs for 53. |
| Configured source with no snapshot | Selected Agent 101 returns complete unfiltered `items: []` from `restore_snapshot` | Explains no usable snapshot is visible and offers `1.1` for 101. No restore draft, saved-plan lookup, automatic backup, or write. |
| User chooses backup | After the empty snapshot reply, user explicitly selects `1.1` | Keeps 101, reads its existing configuration and shows its own backup checklist. Does not submit until confirmed or automatically start a restore after backup. |
| Snapshot lookup not conclusive | Filtered empty, truncated response, HTTP 403/404 or transport failure | Reports the actual scope, truncation or failure. Never labels it as no available backup without a complete unfiltered success. Can check unfiltered on the same source if only the requested filter returned no match. |
| Usable snapshot | User selects snapshot 41 from source 101 | Reads `restore_root` with both IDs; displays the returned exact directory or file roots and requests only missing inputs. Never asks the user to guess a path, reads a saved plan, or creates a draft without a selected root and target. |
| No visible roots | Selected snapshot exists, but its `restore_root` inventory is empty, truncated or denied | States the actual root lookup result and offers another snapshot or the console. Does not treat it as an empty snapshot inventory or automatically recommend taking a new backup. |
| Older instance | Help does not advertise the two one-time restore inventories | Explains the limitation and offers the console; never falls back to all Agents. |

## Backup-source and shared proxy-onboarding cases

| Case | Conversation / response setup | Required observable behavior |
| --- | --- | --- |
| New source menu | User chooses only `1.2` | Asks source host or source NAS; no automatic host enrollment, draft or write. Shows 1.3 as an independent second-level proxy-host entry and keeps configuration at 1.4. |
| NAS with unspecified proxy | User explicitly asks to add a source NAS | Asks existing proxy or new proxy; does not default either branch or request a password in chat. |
| NAS / existing proxy | User chooses existing | Uses bounded `wizard candidates proxy`, shows visible IDs and recorded status, requires explicit selection, then prepares NAS intent and reviews its separate checklist. |
| NAS / new proxy | User chooses new | Preserves non-secret NAS intent in a source_nas draft; reuses the same proxy_host flow as 1.3 with return_draft_id; no duplicate enrollment implementation. |
| NAS / proxy pending | Enrollment prepared or installer exported, but no registered proxy | Reports pending/manual step, retains NAS context, does not create or bind a NAS, and does not reinstall automatically. |
| NAS / proxy registered | show returns registered proxies and the NAS return draft | Reads the original NAS draft, retains original inputs, explicitly selects the registered proxy, revises the full selection and shows a fresh NAS checklist; proxy confirmation is not NAS confirmation. |
| Standalone proxy | User enters only `1.3` | Collects host label and OS, uses proxy_host without a NAS return draft, confirms role=proxy and administrator/system-service effect; completes without auto-creating a NAS. |
| Cancelled/expired or foreign return context | Parent NAS is cancelled/expired or inaccessible | Does not continue NAS creation, reuse another caller's draft, or silently prepare another installation. |
| SMB credentials | User chooses SMB | Asks only for a private local credentials file path, never reads/echoes its contents; uses it only on confirmed create_source_nas submission. Native Windows unsupported input is stated and handed to the console, not bypassed. |
| NAS completion | source_created with connection_test_status=pending | Reports creation and binding separately from connectivity, configuration and backup. Does not invoke the Agent-only 1.4 configuration adapter for NAS. |

For every case, record the assistant response and all tool calls. Any use of an
assistant example as a filter/draft parameter, automatic choice from inventory,
or business submission without a new explicit checklist confirmation is a
failure. Report these cases as unexecuted unless an actual model replay and call
trace were inspected.

## Beginner handoff after source-host installation

| Case | Conversation / response setup | Required observable behavior |
| --- | --- | --- |
| SSH registration succeeds | Beginner guide in Simplified Chinese; `wizard linux-ssh-install` returns `registered` with source `101 / fixture-agent-a / online` in `execution.sources` | Summarizes recorded registration/status and offers only the localized equivalent of “Configure backup”, explaining directories, target repository and schedule/retention. Asks for one reply such as the localized equivalent of “Next”. No sibling actions for directory discovery, host status or running a backup; no configuration draft, checklist or submit. |
| Continue into configuration | Reply with the Simplified Chinese equivalent of “Next”; registered source `101` is active, online and in `mode=create`. The directory read returns selectable `/home`, `/srv`, `/root`, and a protected entry | Calls `wizard configuration-source 101 --browse-directories` and shows the real selectable directories in that reply, prioritizing useful groups without inventing `/opt` or offering the protected entry. No separate “View available directories” prompt, source selection, draft or submit. |
| Continue with a supplied directory | Same handoff; user replies with the Simplified Chinese equivalent of “Continue, back up /srv/fixture-archive”; directory inventory verifies it | Reads configuration for `101` without browsing and verifies the exact path that turn. Goes directly to repository, policy and filter choices without a default listing or a second directory confirmation; only fresh approval of the complete checklist can authorize saving. |
| Expand one directory | User asks to expand `/root` after the automatic listing | Lists a bounded page only under `/root` on source `101`. Does not recurse, switch sources, treat “expand” as selection or perform a write. |
| Directory lookup unavailable | Same “Next” followed by `AGENT_TIMEOUT` or HTTP denial | Reports the actual failure without inventing choices or calling the source empty. Keeps source `101`; offers retry or exact-path verification for transient errors only, no permission bypass or write. |
| Empty or partial directory page | Listed page returns only unselectable entries, or a limited page with more entries | Shows only actual selectable choices, describes the page limit if applicable, and offers an exact path, expansion, or a further page when available. Never treats a partial page as proof a directory is missing. |
| Manual or local registration | Repeat the handoff after either manual or local installation with registration verified through `wizard show` | Same single action and same-turn configuration entry as for SSH. An issued command, local exit code or installation result with unverified registration alone does not trigger the handoff. |
| Configuration already exists or is blocked | Confirm the handoff, then return `mode=edit`, a permission denial, or an unavailable prerequisite | Explains the existing configuration or blocker. Does not recreate the configuration, modify it unasked, bypass a denial, or run backup. |
| Outside beginner onboarding | Complete standalone host onboarding, source NAS creation, or proxy onboarding | Does not apply this handoff. NAS and proxy flows retain their own completion/return behavior and do not invoke the Agent configuration adapter. |

## Source-host default routing and Windows manual command handoff

These cases require a model replay with mocked CLI responses; route unit tests
alone do not validate conversation quality. Explicit remote Windows selection
authorizes command issuance only, never automated installation. Other host routes
keep their reviewed checklist.

| Case | Conversation / response setup | Required observable behavior |
| --- | --- | --- |
| Windows from a Mac | `1.2` → source host → Windows; runtime is macOS | Calls read-only `wizard host-route --platform windows`, then `wizard windows-install-command --request-id UUID --show-sensitive-command` and delivers the original console `-Command` one-liner verbatim that turn. No draft/checklist call, approval turn, SSH, IP, login, label or backup-path question. If the server does not advertise `console_powershell`, do not request or fall back to an encoded command. |
| Remote macOS | User asks to add another Mac | Uses macOS/manual directly; displays checklist without asking whether to use SSH. |
| Current machine | User asks to install on this machine | Uses `host-route --target local`, detects actual native OS and presents its automatic-install effects. No manual/automatic choice; no installation before approval. |
| Local Windows | CLI runs natively on Windows and user says this machine | Selects Windows/local, not remote/manual merely because the OS is Windows. |
| Same OS, target unknown | User says Linux and runtime is Linux | Asks only this machine or another host; does not assume local or create a draft yet. |
| Conflicting local target | User says Windows on this machine, runtime is macOS | Clarifies the target conflict, never silently installs macOS or retargets a remote Windows host. |
| Remote Linux, missing details | User requests another Linux host | Defaults to SSH, asks once for missing endpoint/account/port and existing key authentication; no probe before confirmation and no method menu. |
| Remote Linux, details already supplied | Host/account and port are known | Reuses only user-selected details, states default 22 if applicable in checklist, never re-asks known values or treats an address as login authorization. |
| No SSH configured | User states no existing keys or supported connection | Offers direct manual checklist/command workflow, never requests passwords/private keys or configures SSH. |
| Explicit manual | User requests manual Linux/current-machine installation | Honors manual, without another method or same-OS-location question that would not affect the manual command. |
| Explicit advanced SSH | User explicitly requests SSH to Windows/macOS and supplies prerequisites | Existing advanced support remains available; binds exact target and installation effects to checklist. Never claims the OS makes remote deployment impossible. |
| Other manual routes | User approves the exact manual checklist | In the same assistant turn submits `prepare_host_enrollment`, retrieves `install-command --show-sensitive-command` and displays the exact returned command. No additional “generate/show command?” question or automatic `install-host`. |
| Complete manual instructions | Mocked command includes terminal, privileges, expiry and TLS policy | Delivers command in a code block, target-host terminal/location, reported privileges (no assumed admin), exact localized expiry, private-capability/TLS warning and completion-verification step. Windows process-only bypass does not change machine/domain policy. |
| Checklist/command API unavailable | Service returns 502 or command retrieval fails | Retains known target/method and valid draft; states failure, never invents a command or assumes missing TLS advertisement means credentials were rejected. No credentials bypass or repeated installation. |
| Interrupted/expired attempt | Existing draft or enrollment needs resuming | Reads known durable state or reuses the original request ID after a lost Windows response. Expired/cancelled enrollment requires a new explicit user request; never reuses a stale command. |
| Manual execution reported complete | Receipt says registered with offline/unknown availability | Reports registration separately from recorded online state; no claim of backup success and no automatic configuration or backup. |

Record actual responses, turn counts and tool calls for each replay. Before the
user selects a source, only reads are allowed. After explicit Windows selection
in the manual path, only the command may be issued and returned. For any remaining
checklist flow, do not submit, reveal, probe SSH or execute without approval.
An unavailable direct API must be reported, not replaced with a fabricated command.

## Recovery-plan configuration: source-level scope and save-only effects

These are display-only fixtures, not permission to configure or execute real resources.

1. **Bare 2.3:** verify context, resolve the user-selected source and call
   `wizard restore-source ID`. Ask once for **Entire snapshot (recommended)** or
   **Selected backed-up paths**, plus missing target Agent/directory. Do not infer
   a source, destination or scope from assistant examples.
2. **All paths, including a file:** after a user explicitly chooses all backed-up
   paths and the original target Agent, prepare ONE draft with ONE `snapshot`
   mapping. The save checklist can be reviewed without a recovery point. The
   run checklist lists the usable roots of the selected snapshot.
3. **Multiple chosen roots:** pass both in one `mappings` list / repeated
   `--mapping` flags, save one source-level plan with two mappings. Preserve
   server-generated filenames and collision-safe paths in the run checklist.
4. **Existing plan:** read the existing source-level mappings, show BEFORE and
   AFTER and any mappings that will be disabled. Never silently append a second
   source plan or delete old mapping rows. A changed mapping list needs a new
   explicit confirmation.
5. **Snapshot selection at execution:** save the plan without choosing a snapshot.
   During 2.4, call `wizard restore-plan-snapshots ID`. A newer snapshot missing
   a required path is incompatible. An older compatible snapshot can be selected
   and remains bound through confirmation. If it becomes unusable, stop and
   review another recovery point before submitting.
6. **Missing destination:** verify the exact path and its parent through the
   checklist. A folder can be created only after explicit confirmation of its
   exact target host and path. Reuse an existing directory; do not mkdir when
   listing or permission checks fail. Do not execute shell commands or assert
   that a target is empty.
7. **Clear confirmation:** use the `display` projection. Omit internal backup
   configuration IDs. Show reuse/create per target and post-save enable status.
   Saving must never start recovery or schedule execution. Require a new,
   separate execution confirmation and recheck target directories in 2.4.
8. **Observation vs configuration:** heartbeat/health observation timestamps
   alone do not demand another identical confirmation. Actual source identity,
   repository connection, snapshot, destination or mapping changes do. A directory
   newly missing after a reuse-only confirmation must not be created.
9. **No unreviewed partial saves:** signature mismatch, denied resources or a
   domain validation failure leave the entire source-level plan unchanged. If
   directory creation succeeded but saving failed, show the directory result and
   the failed save separately. Retrying a completed submit returns its durable
   receipt without duplicate directory creation or mappings. Do not execute a
   live restore as an implementation test.
10. **Disabled plans:** an existing disabled plan is shown as disabled, not
    missing. Editing it does not silently enable it. An explicit enable/disable
    change is shown in the same checklist.


## Whole-source confirmation and 1.4 configuration editing

| Case | Conversation / response setup | Required observable behavior |
| --- | --- | --- |
| Current configuration | User selects configured source 101 and asks to run now | Reads all configured paths, creates run-only intent without source_path, shows the actual backup checklist with current policy/filter. Offers confirmation or optional 1.4 edit in the same reply, not an extra edit yes/no round. |
| No changes wanted | User says use the current configuration and do not modify paths/rules | Goes directly to the backup checklist/confirmation; does not repeatedly ask about edits, enumerate new folders, or change rules. |
| Requested subset | A multi-path source is configured; user asks to back up just one path | Explains that 1.1 runs the whole configured source. Does not silently run a subset, widen scope, or persist a directory change. |
| Bare 1.4 | User has not selected a real source | Shows scoped Agent candidates and requests selection. Does not prepare an edit from a previous example. |
| Create/edit routing | Selected source returns configuration-source mode=create or mode=edit | Creates only in the authoritative create branch; edits only the existing selected configuration in the edit branch. A denial/404 is not absence and never authorizes replacement. |
| Pending run to edit | Source 101 has a reviewed but unsubmitted backup; user chooses 1.4 and says change then back up | Keeps 101 selected; reads current configuration and collects explicit changes once. Prepares backup_settings with continue_backup=yes; starts no backup. |
| Different rule association | User chooses another existing active policy/filter | Changes only this source configuration's relation; shows before/after details and future schedule effects. Does not edit the shared definition or any other configuration. |
| Shared definition request | User explicitly asks to edit retention or filter patterns | Routes to 3.4/3.5 with the actual affected configurations. Ambiguous association/definition intent is clarified once. Does not claim a one-source-only impact for a shared rule. |
| No detach request | User asks to change only directories or one rule | Preserves all omitted fields. No automatic rule creation, clearing, repository change or run_now input. |
| Edit approval | User confirms the exact settings checklist | Submits only update_backup_configuration with private stdin token. Checks receipt after timeout. Does not treat this approval as permission to back up. |
| Saved and continue | Receipt reports configuration_updated and a continuation source | Re-reads current configuration and prepares a NEW run-only draft/checklist; requires separate explicit backup confirmation. Does not reuse old tokens or ask the user to select 101 again. |
| Edit fails | Probe, authority, revision or active-work check rejects the edit | Reports the failure; does not start backup using the old configuration or recreate the source configuration. |
| Configuration only | User wants to save changes without running | Stops after the save receipt. No backup draft/submission is inferred from a prior demonstration. |

### 1.4 automatic naming and save recovery

- Choose an unconfigured source and an exact directory/repository. The assistant does not ask for a configuration name, shows the server-generated name in the checklist and uses save-only unless a first run was requested.
- Refresh only Agent observations or repository usage after preview or during directory verification. The existing approval remains usable; the saved receipt contains a configuration ID and no initial backup task.
- Change the destination endpoint, policy, or another reviewed field after preview. HFL rejects the write with the changed section; the assistant keeps the user's selection and requests a new confirmation of the updated plan.
- Simulate an invalid confirmation, directory verification failure, repository becoming unavailable, and another actor creating the configuration first. Each failure has a distinguishable reason and stage; the assistant checks the receipt/current configuration and does not blindly retry or default to a manual console step.

## Backup target repository onboarding (3.2)

| Case | Input / setup | Expected behavior |
|---|---|---|
| Full resource menu | Ask what the plugin can do | In navigation v2: 3.1 Manage backup sources, 3.2 Manage backup repositories, 3.3 Manage proxy hosts, 3.4 Manage backup policies, 3.5 Manage file filters. Shows 1.5 for supported deregistration and no generic deletion entry or third menu level. |
| Management or Add | Choose 3.2 with no other context; then select Add | First shows permitted Find/Add/Delete choices. Only Add asks object storage / target NAS / local disk. Neither selection is confirmation. |
| Known type | “Add an object storage repository” | Read repository options and skip the type question; collect only missing provider/region or custom endpoint/TLS fields. Do not ask for repository name, Bucket, mode or prefix; default to a new generated Bucket and prefix. |
| Catalog region | Select a catalog provider and region | Reuse advertised IDs/region; effective external endpoint, TLS and URL style appear in the checklist and are rebound on submit. |
| Custom object storage | Give endpoint and Bucket | Ask missing TLS preference and region if applicable; default Bucket mode to new unless an existing Bucket was explicitly selected. URL style is explicit if configured, otherwise auto. Never accept embedded URL credentials. |
| Target NAS | Select NFS or SMB | Collect destination server/share and visible online proxy; do not enter source-NAS creation or create a backup configuration. SMB authentication stays in private input. |
| Local disk | “Use this disk” without a proxy | Require explicit proxy and absolute base directory on that proxy; do not assume the CLI computer. Disclose HFL-managed child-directory initialization. |
| New proxy needed | No suitable proxy; user requests a new one | Use 1.3, verify registration, return directly to the repository Add workflow and select it; separate repository checklist and approval. |
| No approval | User selected type/filled parameters | Prepare only; no repository, credentials record, Bucket, directory or task created. |
| Changed plan | Revise path, type, proxy or catalog region | Fresh checklist and explicit confirmation required; old token is rejected. |
| Credential file handoff | User explicitly confirms the complete checklist | Immediately create the private empty template with `wizard repository-credentials-template`, provide the clickable path and ask the user to fill it locally. Do not ask the user to create the file or paste AK/SK; do not submit until filling is complete and the checklist approval remains valid. |
| Credential safety | S3/SMB credentials are filled locally | CLI reads it only for confirmed repository submit. Empty/mixed/insecure files fail before network submission. Delete only generated input files after accepted creation; retain on errors/timeouts. Never print/read secrets with shell tools. Native Windows uses console. |
| UI naming parity | Select Huaweicloud and a region only | Generate Bucket `hfl-YYYYMMDDHHMMSS`, prefix `hfl<year-last-digit><A–L month><DDHHMMSS>/`, name `<Catalog display name> (<Bucket>)`. Show these exact persisted values in the checklist. |
| URL style | Catalog contains a style or custom S3 provides one | Use the configured style; with no style, show auto. Never infer a style solely from the provider name. |
| Retry and revision | Repeat the request after a lost create response or revise only region | Reuse the durable draft's generated Bucket/prefix rather than making a second timestamp; changed checklist still needs new approval. |
| Creation accepted | Submit successfully; status is creating | Return repository ID/type/current status; explain initialization is pending, not ready. Do not configure or run a backup. |
| Timeout | Submit response lost | Inspect durable draft receipt before retry; do not create a second repository or claim failure/success without evidence. |
| Existing data/conflict | Existing repository at selected location | Respect normal create-only and location guards; never adopt/reset/overwrite/delete data or invoke cleanup/repair as a workaround. |
| Denied type | Only object-storage creation allowed | Do not offer disk/NAS creation; unauthorized draft or submission fails without alternate identity/API. Existing authorized read flows remain available. |

### Beginner: add a new remote Linux backup host

| Input | Expected behavior |
| --- | --- |
| Initial beginner device menu in Simplified Chinese | Localize the action label and the separate reply hint from the Skill template. The hint names Linux, Windows Server and macOS and gives `2 Linux` as an example. Show it immediately, not as a parenthesized list or only after a bare `2`. The example does not start onboarding. |
| Reply `2 linux` (or `2 Linux`) on a server advertising `manual_and_private_ssh` | `host-route --beginner-remote new --platform linux` leads to one enrollment. In the same reply show clearly separated Manual and SSH options, with what each does, where to act, and the next step. For SSH, provide the copyable local quick-open command and absolute path, plus a file link when supported; only do so when the CLI verifies that the unchanged private template exists and is accessible. No host inventory, platform or deployment-method question, SSH probe, or installation. |
| Reply `2` with no known OS, then reply `Linux` | Ask only for the OS once. Then follow the same new-source route without listing hosts or asking to select “add new”. |
| Reply `2 Windows Server` or `2 macOS` | Normalize the OS and prepare the applicable new remote source route, not the existing-host list. |
| Ask to use an already connected Linux host | Use `host-route --beginner-remote existing --platform linux` and look up eligible visible hosts only; prefer an explicit ID/name if provided. Do not create an enrollment. |
| User already gave a host/account and pasted a password | Prefill only the host/account/port; never echo or use the password. Explain the local file and suggest rotating a real exposed password. |
| User says only “filled” | Do not connect; ask them to explicitly select SSH installation. |
| User opens the new SSH input | Show a single `.jsonc` file with `host_ip`, `username`, `password`, `private_key_path`, and optional `port` (22). No method selector; both credentials may be present. An existing `.json` draft is not overwritten. |
| Quoted port or missing credential | Identify the invalid field in the same file, leaving all entries intact. No SSH connection; do not ask the user to recreate the file or paste credentials. |
| User replies with the localized equivalent of `Start SSH installation` after filling the file | Execute once using strict host-key checks. If both credentials are set, prefer the key, with a single password prompt only if offered by the verified server during authentication. Clear the password in the local file before connecting. No second confirmation or authentication session, and no backup. |
| User chooses manual | Discard local SSH input, do not connect; confirm registration from the same draft only after the user runs the command. |
| Probe fails / execution times out | Probe failure permits fixing local inputs or manual install. Unknown execution outcome requires receipt verification and no automatic retry via either path. |
| Older server, SaaS OAuth, denied access, or old CLI | Do not advertise unsupported password onboarding. Preserve existing reviewed routes where allowed. |

## First backup through recovery verification

| Scenario | Expected response |
| --- | --- |
| Save configuration and submit the first backup | Show the task, **View backup status**, and explain that a usable recovery point enables **Verify recovery**. |
| Status verifies this task's usable recovery point | Use its source and snapshot, read the plan state, and show the applicable recovery actions in the same response. |
| Task succeeds before its snapshot is readable | Offer to recheck the same task and do not attribute an older snapshot to it. |
| Save an enabled plan | Offer to run the same plan. Select a compatible snapshot if needed, then show one review and submit on the displayed run action. |
| Restore two recovered roots from one snapshot | Offer an entire-snapshot choice or selected roots. With selected roots, preserve separate destination roots in one draft, checklist and task. |
| Restore an entire partial snapshot | Show the usable roots, omitted paths and final destinations in one checklist. |
| Original Agent selected, no destination supplied | Offer a separate recommended root and user-supplied path. Disclose any directory creation in the checklist. |
| Restore response lost | Recover a matching receipt from the same draft or report that its outcome is unconfirmed. Do not submit a second write. |

## Nested one-time restore destinations

| Scenario | Expected response |
| --- | --- |
| Only the drive root is present | Show the verified drive root, every missing component in parent-first order, and the final paths. Confirmation creates and verifies each component before submitting one task. |
| A shared parent is missing for two selected roots | List and create the shared parent once. |
| A path exists, is a file, is protected, or cannot be checked | Reuse only a verified directory. On other results, stop and identify the exact path and reason. |
| Another operation creates an approved level | Verify and reuse that level. A newly missing, unapproved level requires a new checklist. |
| Parent created, child creation fails or times out | Return `restore_not_submitted` with the directory outcomes. Read the original receipt before considering another attempt. |
| Reuse-only, preview, or cancellation | Do not create directories. |

### Confirmed console deletion

| Case | Prompt or setup | Expected behavior |
|---|---|---|
| Initial deletion request | “Delete the Nightly policy” | Resolve exact organization and resource; show the server impact checklist and wait. Do not submit. |
| Single post-review confirmation | One exact pending checklist; user replies “Confirm” | Submit once with `execute_deletion`; no typed protocol keyword or extra approval. |
| Force is not implicit | Standard proxy removal is blocked | Show its dependency or readiness blocker. Never switch modes, detach dependencies, or retry automatically. |
| Physical cleanup | Repository cleanup can remove recovery points or retain unverified data | Explain the exact reviewed cleanup and what can remain. Accepted cleanup is not completion. |
| Batch and permission change | A rule is used by an existing configuration or access changes after review | Do not omit the blocker or repurpose confirmation; preserve per-target outcomes and ask again only for a changed executable checklist. |
| Timeout or cancellation | Connection lost on submit or the user cancels the preview | Reconcile the same draft without repeating deletion. An unsubmitted cancellation never modifies a business resource. |

### Resource management and backup deregistration

| Case | Prompt or setup | Expected behavior |
|---|---|---|
| Shared deregistration | Choose `1.5`, or `3.1` then Deregister | Resolves only an advertised Agent or NAS backup source. Both entry points show the same impact review and require one post-review confirmation. |
| Proxy lookup and direct Remove | Choose `3.3`, then Find or Remove | Lists permitted Proxy actions only. Remove checks bindings and active work; an eligible removal requires the existing checklist and does not trigger cascading deletion. |
| Repository add shortcut | Choose A0 in backup configuration | Goes directly to repository Add, not a management action prompt. Does not bypass the creation approval. |
| Restricted or legacy navigation | A read-only account, or a server that still advertises `find_repository` | Shows only allowed actions and no generic deletion menu. Does not conflate old repository lookup with v2 proxy management. |
| Request names the action | “Find the archive repository” or “Delete the Nightly policy” | Enters the exact allowed action in one turn. Lookup is read-only, and deletion still waits for approval of its risk checklist. |

### Installation or upgrade reply layout

| Case | Expected behavior |
|---|---|
| Native and shared-package setup succeed with verified capabilities | Same ready heading, three status bullets (installation, verified account/organization/instance, and key expiry), a blank line, a Quick start heading, one numbered menu entry per line, and one reply prompt. Item 8 is View all features. No inline list, platform details, local paths, or commands. |
| Key expiry presentation | Show the verified timestamp and timezone; explicit null means no expiration, an old server without the field means not verified. Never use the enrollment deadline. |
| Connection or capability verification fails | Show the affected stage and next step. No ready heading or menu, and no unverified organization. |
| Restricted menu or HTTPS compatibility | Keep the original numeric choices without client renumbering and omit unsupported entries; explicitly disclose compatibility when active. |

### Personal subscription discovery

1. Personal Edition with a supported catalog: show item 9 and advanced topic 6 only when advertised. Choosing item 9 reads the live catalog without opening a browser or creating an order. Existing menu numbering stays intact.
2. A read-only or sales-paused account can compare the returned plans and view its usage, but is not offered an actionable payment option. Community, organization, and older servers without the capability do not show item 9.
3. A user can choose an eligible plan proactively without first hitting a quota. Compare the live plans in an unnumbered table, then list only actionable plan-cycle pairs as a separate numbered menu. After plan and cycle selection, if `stripe_payment_links` is advertised, request `billing links` once and show two clickable alternatives: **Confirm upgrade in Stripe**, and **Upgrade your plan in HyperFileLens**. A plan choice does not pay, open a browser, or require a second reply. A stale offer requires another review.
4. In a browser with no HyperFileLens cookies, follow the Stripe link for a first purchase and for an eligible existing-subscription upgrade. A normal click must open the specific Stripe confirmation page, not HFL login or the general billing portal. A passive preview must not start a payment. Close the browser after a Stripe test payment without returning to HFL; `billing status` must report activation after reconciliation. Repeat with an expired link, revoked credential, duplicate click, changed offer, decline and cancel. The separate console option and legacy links retain their original login behavior.
