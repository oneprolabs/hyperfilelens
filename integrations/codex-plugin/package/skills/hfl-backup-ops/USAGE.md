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

1. **How to use:** Describe a goal or ask for help. Any supported business
   change requires a reviewed checklist and explicit confirmation.
2. **Examples:** “What can HyperFileLens do? Show both levels of help together.”
   and “Show yesterday's failed backups and their task links.” Show the examples
   without executing them. If not connected, explain that they require a connection.
   Show only these two examples after installation; do not append a menu-number
   example such as `1.1`, since the two-level menu has not been displayed yet.

Authorization follows the connected account, not a fixed read-only scope. For help, call `wizard help` and show both levels with actual permission and implementation status. Only after that menu, show the fictional numbered example and short reminder defined in `SKILL.md`; do not expose its internal intent-isolation rules as extra menu text. Backup, restore, configuration and automatic installation require checklist confirmation. Choosing a remote Windows source in 1.2 can return a short-lived console-equivalent installation command without executing it. Never work around an unavailable or denied operation.

See the sibling `SKILL.md` for current capabilities, verified local command paths
and the workflow. Unsupported operations must not be worked around.
