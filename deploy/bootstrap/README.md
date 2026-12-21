# Data Gateway upgrade diagnostics

Data Gateway upgrades always run the Agent and AI engine installation checks.
The console shows elapsed time and the latest AI engine stage. A download ETA
is based on measured transfer speed and refers to that download, not the entire
upgrade. `upgrade.log` on the Gateway records download, image import, and
configuration durations.

## Pilot: reuse a healthy local AI engine image

Image reuse is off by default. On a test Gateway using a release that includes
the feature, add `HFL_GATEWAY_REUSE_LENSNODE_IMAGE=1` to the Gateway Agent's
`config/agent.env` (under its Agent Root). Set it to `0` or remove the setting to
restore the full download and import path. Do not enable it globally during
initial validation.

Reuse applies only when the archived image and the running managed LensNode
match by image ID and the control plane sees a fresh heartbeat from that
container. An older archive or installer, changed image, unavailable readiness
check, legacy layout, or forced recreate retains the complete upgrade path.
Configuration application and existing verification and rollback are not
skipped. The console and `upgrade.log` identify when reuse actually occurs.
