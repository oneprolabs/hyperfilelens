# Managed Kopia snapshot metrics

HyperFileLens builds Kopia with the patches listed in `common.sh`. Do not edit
`build/kopia/source` as product source: preparation recreates that cache.

## Repository write budgets

Patch `0010-repository-write-budget.patch` advertises `hfl-write-budget-v1`.
With an execution-local `HFL_WRITE_BUDGET_URL` and token, the S3 adapter reserves
the complete object length from a loopback coordinator before any PUT. Internal
S3 retries reuse that debit. Capacity failures are permanent for Kopia retry
loops; a missing coordinator never permits an unbudgeted upload. Completion
acknowledgements distinguish confirmed writes from uncertain operations.

The Agent shares one coordinator across an execution's Kopia processes. Only
batch refills contact the Controller. Byte budgets are separate from optional,
fail-open bandwidth pacing and from renewable storage identities.
`HFL_WRITE_BUDGET_READ_ONLY=1` uses a read-only storage wrapper; read executions
also disable repository log uploads and do not need a growth budget.
Physical usage observations are not permission to release an outstanding
grant. The backend owns durable reservation, settlement and fenced rebasing.
Each rebase releases only charged executions confirmed closed before its
physical scan began. Receipts or operator confirmations arriving during a scan
remain charged until the next successful fenced scan. Reconciliation takes
the Repository row lock before the organization budget lock in both short
database phases, and releases both before listing cloud objects.
New queued commands carry a server-created budget-dispatch marker. They do not
block baseline preparation only while all delivery and progress evidence is
absent; historical or ambiguously dispatched commands still have to drain.
Current Controller maintenance can exclude only its own token-verified,
uncancelled execution before starting a writer. That token is checked again
after the scan; other operations and Owner-pool siblings remain fenced.
Orphan cleanup prepares a missing baseline only inside its exact, unstarted
Controller deletion context. The active target, candidate, location and token
must still match, and unresolved deletion intents continue to block it. This
preparation scope ends before the existing journaled deletion executor starts.
An Agent missing the write-budget capability fails immediately with
`AGENT_UPGRADE_REQUIRED`; deterministic incompatibility is not an ACK retry.
Migrated ordinary S3 scopes without an ownership marker may bootstrap a
baseline only after namespace/hierarchy checks and an isolated read-only
Kopia access/password proof. This read-only accounting proof does not establish
ownership: marker adoption still uses its conditional, budgeted write and
durable readback. Missing markers from previously verified scopes are not a
legacy migration exemption.
Agent terminal results retransmit runner-bound closure receipts if the direct
settlement endpoint is unavailable. Unknown writes without a final receipt
remain reserved. Operators can inspect them with
`manage.py reconcile_repository_write_budget --repository-id ID`.
Only after independently confirming both execution termination and the end of
all in-flight storage writes may an operator select exact execution IDs with
`--execution UUID --confirm-no-pending-writes`. This records the confirmation;
capacity is not released until fenced physical reconciliation succeeds.
If that scan fails, retry the same confirmation command after restoring storage
access. Previously closed executions are checked again without rewriting their
closure or restoring charges; repeated confirmation never substitutes for a
successful scan.
Never use this confirmation merely because a lease expired or a task failed.

## Refreshable S3 identities

Patch 0009 adds `--credentials-file` / `KOPIA_S3_CREDENTIALS_FILE`. The path is
task-local and is not serialized into repository configuration. The S3 client
reloads an atomically published JSON identity on each signed request, including
requests from an already open repository. The file contains `access_key_id`,
`secret_access_key`, `session_token`, and RFC3339 `expires_at`. Missing, malformed,
incomplete or expired credentials fail closed; this provider is not part of the
environment/instance credential fallback chain.

This is a renewal mechanism, not a credential issuer or an authorization grant.
The execution host must publish renewed identities only after control-plane
authorization. Provider tests do not establish actual cloud policy enforcement.
Legacy S3 repositories without this environment variable keep their existing
credential path.

## Progress

The `hfl-json` schema keeps logical processing and repository upload counters
separate. Optional hashed/cached byte and entry counts distinguish missing
metrics from measured zero. Processed entries include symlinks; estimated file
counts and the final manifest summary use their own definitions. No source
paths are collected for this feature.

The Agent coalesces ordinary backup samples every five seconds. Real phase
changes and terminal results are sent promptly. Five-second liveness is
independent of substantive progress; sequences alone do not prove work.

## Creation-session content statistics

`hflCreateStats` is persisted inside the snapshot manifest. Version 1 uses basis
`creation_session_data_v1`: data contents newly admitted by the direct writer,
including symlink targets but excluding prefixed metadata, indirect indexes,
pack framing/padding and repository management overhead. `OriginalBytes` and
`PackedBytes` are lengths of the same admitted contents. Packed lengths use
Kopia's stored content representation, including per-content encryption
overhead; they are not a measurement of compressor output alone. Count only after the
second, lock-protected deduplication check. Upload retries do not increment the
counters again, and intermediate checkpoint flushes do not reset them.

The CLI captures a counter delta for each source in a multi-source invocation.
Statistics are provisional until the command and enclosing flush succeed.
They are not a billing total, not bytes hashed, and not the `OnUpload` counter.
Concurrent independent sessions may each admit a duplicate; this is a
session-local metric, not a globally coordinated storage-growth measurement.

Only direct writers supporting content-layer compression produce version 1
statistics. Old formats and remote repository servers return unavailable
metrics without preventing backup. Reconciliation reads the saved manifest;
it does not create another snapshot or calculate full source-history stats.

Legacy `snapshot list --storage-stats` values are source-history references and
remain readable. They are not equivalent to creation-session values, especially
when different sources share contents. Normal managed backups never run that
command after creating a snapshot and never fall back to it for old binaries.


## Managed demand-driven cache mode

Patch `0009-demand-driven-cache.patch` adds the explicit
`--cache-demand-driven` connect/create/set flag and the Agent-owned
`KOPIA_CACHE_DEMAND_DRIVEN=1` process opt-in. The native default behavior and
zero-size-means-disabled semantics are unchanged without opt-in. In managed
mode, content, metadata, index and API-server content caches remain enabled
without soft/hard capacity eviction; repository isolation, checksum protection
and explicit invalidation remain in place. Existing cache bytes are reused.

The Agent probes the actual binary's help capability before enabling the mode.
Do not replace unsupported binaries with a guessed version or simulate
unlimited caching using a huge numeric limit. The disk protection boundary is
Agent backup preflight, not a Kopia runtime quota or reservation. Runtime disk
exhaustion remains possible after a successful preflight.

Cache tests included in the patch protect explicit mode versus legacy zero and
fixed-size behavior. Use the isolated Agent real-Kopia tests with
`HFL_TEST_KOPIA_BINARY` to verify content caching, relocation, whole-cache
recreation, and restores of existing snapshots. No shared repository is needed.
