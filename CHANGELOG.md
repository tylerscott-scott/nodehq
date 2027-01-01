# Changelog

## Unreleased

- Restrict dashboard access to [listed device IPs](README.md#optional-device-allowlist) in addition to the existing sign-in checks. Docker users must include the loopback health probe.
- Grant [read-only viewer access](README.md#read-only-viewers) to monitor the fleet and Local AI without exposing token counts, prices or controls. See the [upgrade notes](docs/RELEASE_NOTES_UNRELEASED.md).
- Open [Local AI fleet](docs/LOCAL_AI.md) from Connections to see llama.cpp model capacity, request counts, decode and prefill rates, and available host sensors. The read-only view shows when a server is absent, idle, stalled or unreachable.
- Demo includes synthetic exo and llama.cpp RPC head and worker pairs. [See the desktop and phone layouts](docs/media/pr-proof/v1.4-local-ai/README.md).

### Documentation

- Document the Docker single-bridge, trusted-host, userland-proxy and hard-link requirements in the README and BUG-294 lessons.

## 1.3.0 release candidate

**Upgrading from Docker 1.2** — Back up the old device file and [import it into the configuration volume](README.md#upgrading-docker-from-12) before the first start. An empty volume has no saved devices. Keep the original file and Compose configuration for rollback. Edits saved in 1.3 stay in the volume.

- Connections now shows key expiry, last seen, update counts and short performance charts. Open Device Settings to rename a device, choose its icon or change its group.
- The map keeps names visible as you switch labels. On phones, Quick Actions, QR sharing and Terminal controls work in both orientations.
- Live keeps up to six hours of history in memory. Restarting the dashboard clears that history. Update paired helpers for the new hardware and uptime readings.
- Activity records device events and job changes. Alerts are opt-in. You can stop a listed tmux session after confirming its name.
- The read-only demo identifies unavailable controls and no longer opens a terminal connection.

See the [release notes](docs/RELEASE_NOTES_1.3.0.md) for compatibility and the [screenshots](docs/media/pr-proof/v1.3-rc/README.md) for the desktop and phone layouts.
