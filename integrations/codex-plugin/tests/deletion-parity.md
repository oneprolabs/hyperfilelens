# Reviewed deletion: console parity and manual acceptance

Use a disposable organization, test nodes, and storage containing no production
backups. The wizard checks actual server capabilities; the operation names below
are not permission grants. Before submitting, inspect the impact checklist and
confirm once. Do not type the console's protocol keyword in the conversation.

| Console entry point | Wizard operation | Minimum manual check |
| --- | --- | --- |
| Backup Sources / protection pipeline: Host deregistration | `deregister_agent` | Test a dry checklist and one accepted test Agent. Compare affected configuration, recovery points and node cleanup with the console. |
| Backup Sources / protection pipeline: NAS source deregistration | `deregister_nas` | Review normal and explicitly selected force behavior. Verify this acts on the NAS source registration and never on the original share files. |
| Nodes: Agent removal | `remove_agent` | Distinguish node removal from deregistration. Compare lifecycle task status; a pending uninstall is not success. |
| Nodes: Proxy removal | `remove_proxy` | A bound NAS or disk repository still blocks force. An offline forced removal can report a retained installation. |
| Repositories: cleanup and removal | `delete_repository` | Verify standard single/batch and eligible single force; match cleanup and residue to repository type. Legacy Local Disk registration removal preserves physical data. |
| Policies: backup policy and filter rule deletion | `delete_backup_policy`, `delete_file_filter` | Test single and mixed-result batches. An in-use rule remains linked and is not deleted. |
| Backup details / source history: delete recovery point | `delete_snapshot` | Existing use and repository ownership restrictions still apply. Check accepted cleanup versus actual recovery-point removal. |
| Protection pipeline: reset backup configuration | `reset_agent_backup`, `reset_nas_backup` | Verify configuration and recovery-point impact and async status; source registration remains. |
| Source details: discard failed configuration | `discard_failed_configuration` | Only the eligible failed configuration and its saved plans are removed. A configuration with snapshots is rejected. |
| Edit backup configuration: remove saved recovery mappings | `delete_restore_plan` | Remove one saved mapping without touching others. Removing the final mapping disables the configuration's recovery plan; backed-up data is unchanged. |
| Backup source tags | `delete_source_tag` | Removes tags/assignments, not sources or backups. |
| Alert rules and notification channels | `delete_alert_policy`, `delete_notification_channel` | Compare single and batch deletion. Check routing impact before deleting a channel; no backup data is deleted. |

Repeat with a read-only account, a different organization or identity, a stale
checklist, a declined confirmation and a simulated lost response. Check both
the resource and task list; an unconfirmed preview must create no task or
business change. A repeated request must show the original receipt without
creating a new task. Test SaaS Keychain and local confirmation transport when
both are supported by the test deployment. Do not test physical cleanup against
production resources.

Task cancellation, draft cancellation, platform administration, integration key
or OAuth revocation, Insight, managed-storage administration outside the
organization repository page, and arbitrary file/bucket deletion are not part of
this wizard. A console label that only changes local UI state is not a server
operation. Older servers without `deletion_operations` must not be used for
plugin deletion.
