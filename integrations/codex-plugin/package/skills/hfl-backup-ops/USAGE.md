# HyperFileLens plugin — getting started

Report the installed version separately from the connection result. Use the
organization only from a verified connection. A successful install with a
failed connection is not a connected installation. A denied individual read or
write is an account-permission result, not a failed connection. Report operation
availability separately; `operations_ready: false` means the HFL schema upgrade
is pending, not that the key is restricted to read-only. If the one-time
installation token is rejected or expired, request a new HFL installation
prompt; never ask for a separate token or API key.

After an install or upgrade, use the fixed Markdown layout under
**Installation and upgrade results** in `SKILL.md`: a ready heading, separate
**Installation**, **Connection** (verified HFL account, organization and instance),
and **API key validity** bullets, a blank line, and a **Quick start**
heading with one choice per line and one short reply prompt. Do not reflow it
into a status paragraph or append diagnostics. If setup is not ready, report
only the outcome and next step; do not render a ready menu. Use `key_expires_at`
from the verified connection, not the one-time installation token. An omitted
expiry is unverified; only an explicit null means no expiration.

Choose **8. View all features** or ask for all available features to open
**HyperFileLens Feature Help**. It lists only what the connected account can
use and does not run an action.

Show item 9 only when the server advertises the Personal Edition catalog. Show plan quotas and recurring prices in an unnumbered table, followed by a separate numbered list of eligible plan and cycle choices. After the user chooses a plan and cycle, show the clickable **Confirm upgrade in Stripe** and **Upgrade your plan in HyperFileLens** alternatives when supported. No additional chat reply is required and the plugin does not open a browser automatically.

Authorization follows the connected account, not a fixed read-only scope. Use `wizard help` to filter the goal-oriented home menu and the two-level Feature Help defined in `SKILL.md`; show only actionable entries and one invitation to pick a number or describe a goal. Do not append the installation examples to the menu. Selecting the beginner guide starts a session-only, one-question-at-a-time flow over existing read-only discovery and confirmed workflows. When a user describes a directory instead of giving an absolute path, verify bounded candidate paths on the selected source Agent and ask the user to choose or confirm the returned directory before preparing a configuration. Once a verified directory is selected, do not ask for a duplicate directory confirmation; show repository and policy choices together. Backup, restore, configuration and automatic installation still require checklist confirmation. Choosing a remote Windows source in the advanced source flow can return a short-lived console-equivalent installation command without executing it. Never work around an unavailable or denied operation.

### Personal subscription and upgrades

Choose **9** or ask “What plan am I on?” to see your current subscription, managed backup storage, and HFL AI Tokens. Say **Compare plans** to see prices, allowances, and which upgrades your account can buy now. Information comes from the connected HFL instance; looking at plans never creates an order. If only viewing is available, the plugin will not offer payment actions.

After you choose an eligible plan and cycle, click **Confirm upgrade in Stripe** to review and confirm the price in your browser without signing in to HyperFileLens. Alternatively, **Upgrade your plan in HyperFileLens** opens **Plans & Pricing** and uses ordinary console sign-in if needed. Use only one path. After paying you can close the browser and ask **Has my upgrade taken effect?** An interrupted backup or AI operation is not restarted automatically.

In the beginner device choice, “2 Linux” goes straight to preparing a new Linux
source. A bare “2” asks for the operating system once. Existing hosts are listed
only if the user asks to use an already connected host and needs a selection.
Preparing onboarding does not start an SSH connection or a backup.

After a new source host is confirmed registered in the beginner guide, offer
only **Configure backup**: choose the directories, target repository and policy.
A reply of “Next” reads and shows that host's available directories in the same
reply. There is no separate “View available directories” step. The user can
select a returned path, enter an exact path, or expand one listed directory.
If the user already supplied an exact directory, verify it and continue to
resource choices without showing the default list or asking for the path again.
None of these actions approves saving a configuration or running a backup.

For new configurations, show the target repository and backup policy together,
with a localized copyable template containing `[A code]` and `[B code]` when
both choices are missing. B1-B3 are advertised common policies; B4 explicitly
uses no policy. Do not show filter or compression choices during setup: the
new configuration has no custom file filter and uses balanced compression.
Confirm the complete checklist before saving. Running a backup is separate.

For a supported standard object-storage provider, the quick creation action
uses one local file for region, AK, SK and an optional matching STS token.
It requires explicit create submission, creates a new bucket and does not
start a backup. After target readiness is confirmed, continue directly with
only the missing policy choice or the complete configuration checklist.

See the sibling `SKILL.md` for current capabilities, verified local command paths
and the workflow. Unsupported operations must not be worked around.
