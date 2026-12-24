# HyperFileLens plugin — getting started

Report the installed version separately from the connection result. Use the
organization only from a verified connection. A successful install with a
failed connection is not a connected installation. A denied individual read or
write is an account-permission result, not a failed connection. Report operation
availability separately; `operations_ready: false` means the HFL schema upgrade
is pending, not that the key is restricted to read-only. If the one-time
installation token is rejected or expired, request a new HFL installation
prompt; never ask for a separate token or API key.

After installation or upgrade, give these two short sections in the user's
language:

1. **Status:** Report the plugin version, installation status and connection
   status separately. Report the organization only after the connection is
   verified. If connected, show the compact Quick start home page below.
2. **How to use:** Tell the user to reply with a home-page number or describe a
   goal. Do not append example questions by default. Show examples only when
   the user explicitly asks for them, and never execute examples.

The connected Quick start home page is:

1. Start the beginner guide: create the first backup
2. Check whether backups are healthy
3. Run an existing backup
4. Find and restore files
5. Add a computer, server or NAS
6. Diagnose failed tasks and health issues
7. View reports and protection risks
8. All features (advanced users)

If the connection is not verified, do not report an organization or present
capabilities as available. Business changes require a reviewed checklist and
explicit confirmation.

Authorization follows the connected account, not a fixed read-only scope. Use `wizard help` to filter the goal-oriented home menu and the advanced two-level navigation defined in `SKILL.md`; show only actionable entries and one invitation to pick a number or describe a goal. Do not append the installation examples to the menu. Selecting the beginner guide starts a session-only, one-question-at-a-time flow over existing read-only discovery and confirmed workflows. When a user describes a directory instead of giving an absolute path, verify bounded candidate paths on the selected source Agent and ask the user to choose or confirm the returned directory before preparing a configuration. Once a verified directory is selected, do not ask for a duplicate directory confirmation; show repository and policy choices together. Backup, restore, configuration and automatic installation still require checklist confirmation. Choosing a remote Windows source in the advanced source flow can return a short-lived console-equivalent installation command without executing it. Never work around an unavailable or denied operation.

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
