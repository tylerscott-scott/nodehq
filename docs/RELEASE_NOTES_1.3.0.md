# NodeHQ 1.3.0 release candidate

| Where to look | What changed | Source |
| --- | --- | --- |
| Phones and tablets | Use Quick Actions by touch or keyboard, keep Terminal input above the navigation bar and reach QR and clipboard controls in landscape. | #19 |
| Connections | See expiring keys and when an offline device was last seen. | #20 |
| Home and Terminal | Check stalled jobs. Stop a listed tmux session after confirming its identity. | #21 |
| Activity & Alerts | Review events and acknowledge alerts. Browser, ntfy and webhook delivery are opt-in. | #22 |
| Device Settings | Edit display names, icons, groups and placement. Concurrent edits require a refresh. | #23 |
| Live → History | Inspect 15 minutes, one hour or six hours of in-memory readings. | #24 |
| Live and Local AI | See supported Apple silicon, GPU, memory pressure, temperature and SMART readings. | #25 |
| Device options | Check pending OS and Tailscale updates, reboot status and uptime. | #27 |
| Map | Keep device names visible while switching between subtitles, IP, Wi-Fi, latency and MAC. | #28 |
| Library and Live | Read CPU, RAM and network trends on the cards. Offline cards omit current charts. | #29 |

## Integration fixes

- Docker Compose now isolates NodeHQ on a dedicated bridge. The forwarder accepts only the IPv4 bridge gateway and preserves live authentication. Rebuild with the updated Compose file, keep the host port on loopback and [check isolation](../README.md#docker-access). Follow the 1.2 import steps below before the first start.
- Slate and Dusk now cover the new sheets, charts and map controls. Services fits on a phone in landscape. Connections explains what to check when the fleet is empty.
- Device Options keeps the last fresh update count when discovery is inconclusive. The updates endpoint returns HTTP 503 with a five-second retry hint. Pending host reads leave the existing sparkline in place until it expires.
- Activity accepts dotted device IDs and ignores empty timeline filters. Demo requests for terminal keys and transfers return HTTP 403 before body validation.
- Online indicators are green, offline indicators are gray, and idle or stalled indicators are amber. The network graph has space around its Rx and Tx values.
- The six-device phone map fits above navigation and retains the label spacing fix from #33. Direct and Relay labels avoid device text, including the iPad route below Mac Studio. Long names can switch the map to rows. The live link list keeps each latency reading visible, and the selected device keeps keyboard focus across redraws.
- The read-only demo keeps the Terminal notice from #34 and opens no terminal WebSocket. Screen snapshots still refresh. The demo marks pointer input, uploads and throughput tests as unavailable. The sample gaming system is **Alienware PC**.
- Interrupted discovery hides history until ownership can be confirmed. A replacement device starts a new series. Reusing a cached hardware sample no longer resets its age.
- Stopping a session adds a fixed message to the timeline without including the session name. Access denial clears activity and pending notifications.

See [Docker access](../README.md#docker-access) and [upgrading Docker from 1.2](../README.md#upgrading-docker-from-12) for the Docker deployment limits recorded after the 1.3 security review.

## What to check after upgrading

- Open Connections and compare the device names and groups with the old list. Check that **Alienware PC** appears in the demo. Live names come from your own settings.
- In Live, open History for the host. A newly started instance needs time to collect readings. If a helper is still connecting, wait for the next confirmed inventory before changing the pairing.
- Open Activity to check recent events. Configure alert destinations separately if you want messages sent outside the dashboard.

## Upgrading

Install the new package using the [README](../README.md). Existing helpers keep reporting basic counters. Upgrade helpers to receive the optional hardware, network and update fields. Missing readings stay unavailable.

**Docker upgrades from 1.2** move device settings from the host bind mount to `nodehq-config` at `/app/config/devices.local.json`. Back up `./devices.local.json` and enable the commented read-only bind in Compose for the first start, or [import through stdin](../README.md#upgrading-docker-from-12) before starting 1.3. Skipping both leaves a fresh volume empty. NodeHQ preserves existing volume settings. Verify your devices, remove the temporary mount and keep the original for rollback.

The release excludes the device allowlist and access-control changes in #26. No alert receiver is enabled by an upgrade.

[Browse the desktop, tablet and phone walkthrough](media/pr-proof/v1.3-rc/README.md)
