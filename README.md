# NodeHQ

A self-hosted Tailscale fleet dashboard, Local AI telemetry monitor, and Add-to-Home-Screen phone app (iOS & Android) in one lightweight Python package.

**[Try the live read-only demo →](https://nodehq.apps.grok.bot)** (no install or Tailscale required).

<img src="docs/media/nodehq-hero-v1.3.0.png" width="1440" alt="NodeHQ Connections with device activity, key expiry and update counts">

**[What’s new in 1.3.0](docs/RELEASE_NOTES_1.3.0.md)** · [Desktop, tablet and phone screenshots](docs/media/pr-proof/v1.3-rc/README.md)

In **Connections**, green means online, gray means offline or not joined, and amber marks idle or stalled activity. Blue highlights controls, charts and update counts. Open **Live** to inspect hardware and history, **Map** to see routes and addresses, or the bell to review activity. External alert delivery is off by default.

The [changelog](CHANGELOG.md) lists the upgrade steps. The tour uses the read-only demo. [See the live dashboard](docs/media/pr-proof/v1.3-rc/README.md#live-mode) with a sample fleet, including **Alienware PC**.

**New in v1.4 (unreleased)** · Choose **Connections → Local AI fleet** for a read-only [machine view](docs/LOCAL_AI.md). Compare decode and prefill speed, requests, memory, processor readings and storage. Demo includes head and worker pairs. [Desktop and phone screenshots](docs/media/pr-proof/v1.4-local-ai/README.md)

## Quick Start

Install with [uvx](https://docs.astral.sh/uv/), no clone required:

```sh
uvx --from git+https://github.com/tylerscott-scott/nodehq nodehq init
uvx --from git+https://github.com/tylerscott-scott/nodehq nodehq
```

Or install the `nodehq` command with [pipx](https://pipx.pypa.io/):

```sh
pipx install git+https://github.com/tylerscott-scott/nodehq
nodehq init
nodehq
```

Or install from a clone. These commands use the default branch. To try the 1.3 candidate before release, run `git switch release/v1.3-rc` after `cd nodehq`.

```sh
git clone https://github.com/tylerscott-scott/nodehq
cd nodehq
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
nodehq init
nodehq
```

Choose an unused port in the wizard if another copy is running. Substitute that port in the URLs and Serve commands below.

After `nodehq init` finds Tailscale, `nodehq` starts the live dashboard on loopback. Opening `http://127.0.0.1:8840/` on that computer shows setup instructions instead of the dashboard, because a direct loopback request has no Tailscale identity. Run the printed `tailscale serve` command, then open the HTTPS Serve address, including the NodeHQ port, for example `https://<machine>.<tailnet>.ts.net:8840/`. If Tailscale is offline, `nodehq init` configures the local demo preview and prints the loopback preview command.


<picture>
  <source srcset="docs/media/nodehq-walkthrough-v1.3.0.webp" type="image/webp">
  <img src="docs/media/nodehq-walkthrough-v1.3.0.png" width="1440" alt="NodeHQ Walkthrough">
</picture>

[Watch the tour as an MP4 video](docs/media/nodehq-walkthrough-v1.3.0.mp4)

Browse devices and their Direct or DERP relay links, copy a peer’s SSH command, monitor a local llama.cpp or Ollama server, open a host terminal, or use the shared folder, clipboard, Wake-on-LAN, and optional macOS screen controls. On iOS or Android, open your Tailscale Serve URL and tap **Add to Home Screen** for a standalone phone app.

NodeHQ is an independent open-source project and is not affiliated with Tailscale Inc.

The supported launchers are `python -m nodehq` and the installed `nodehq` command. Both read settings from the current directory and preserve the transport peer used for access checks. Raw Uvicorn launches are unsupported.

Run the wizard from the directory where you’ll launch NodeHQ. It finds your Tailscale login and peers, checks for a local model server, and asks which folder to share. For live access, run the printed `tailscale serve` command in a second terminal and open its HTTPS address.

`python -m nodehq init` also works. Use `--non-interactive` or `--yes` for detected defaults, `--dir PATH` for a different configuration directory, and `--force` to replace both configuration files. Interactive setup asks before replacing `.env` and keeps existing device customizations unless you pass `--force`. If Tailscale is offline, the default is a local demo preview.

### Local Demo preview

Before configuring credentials or publishing with Serve, run the isolated preview on loopback.

```sh
NODEHQ_DEMO=1 NODEHQ_ALLOW_NO_AUTH=1 python -m nodehq
```

Open `http://127.0.0.1:8840/`. The preview supplies simulated devices, a temporary file share and a read-only Terminal notice. No-auth requires `NODEHQ_DEMO=1`. It accepts a loopback peer and a Host of `localhost`, `127.0.0.1` or `[::1]`, optionally with a port. Tailscale identity, Funnel and forwarded headers are rejected, even from a loopback connection. Live screen capture, pointer control and tmux are unavailable in this mode. Stop the preview with Ctrl+C before starting the live dashboard.

### Clipboard and pinned snippets

Open **Files & Clipboard** on two devices. Paste text or use **From this device**, then tap **Send**. The panel checks for changes every two seconds while visible. Pin a clip to keep it beyond the five recent items. Pinning removes its expiry, and unpinning returns it to the top of history without a timer.

**Sensitive** masks the preview until you choose **Reveal**. The timer defaults to five minutes in the UI. Only admins can reveal live clips. Live clips are stored as plain text in `state/clipboard.json` under the directory containing the fleet database. Keep that directory outside the shared folder. Local demo clips stay in memory, and the hosted demo rejects writes.

### Hosted read-only demo

Grok Build and other PaaS hosts can publish a public sample dashboard without Tailscale. Set `NODEHQ_DEMO=1`. When `PORT` is present, or when `NODEHQ_HOSTED_DEMO=1`, NodeHQ binds `0.0.0.0` on `PORT` (falling back to `NODEHQ_PORT`) and serves a strictly read-only demo: sanitized sample devices, in-memory sample files, simulated Local AI metrics, and no shell, host filesystem, or write mutations. The default live dashboard still binds loopback only when `NODEHQ_DEMO` is off. `app.py` is the hosted entrypoint and forces this read-only demo mode.

## Docker

**Upgrading from 1.2?** [Import your device list](#upgrading-docker-from-12) before running the new container. For a fresh install, use the commands below. Compose publishes only on host loopback and gives NodeHQ its own IPv4 bridge. It blocks traffic between containers while keeping outbound connections available.

```sh
git clone https://github.com/tylerscott-scott/nodehq
cd nodehq
cp .env.example .env
docker compose up -d --build
```

Compose stores `/app/config/devices.local.json` in the writable `nodehq-config` volume. The directory is private to the container user (UID 10001). Atomic saves need space to create and rename a temporary file in that same directory. The first save creates the file.

### Upgrading Docker from 1.2

Version 1.2 mounted `./devices.local.json` directly. Version 1.3 reads the named volume instead. **Back up the host file and stop the old container before upgrading.** Without an import, an empty volume starts with no saved devices.

1. In `docker-compose.yml`, uncomment the six lines starting with `- type: bind` under `volumes`. This gives the container read-only access to the old file.
2. Run `docker compose up -d --build`. On first start NodeHQ copies the JSON object to `/app/config/devices.local.json` with mode `0600`. If that file already exists, NodeHQ leaves it unchanged. If the mounted file is unreadable or invalid, startup stops without saving a partial copy.
3. Check your devices in Device Settings. Comment out the bind block again and run `docker compose up -d`. Subsequent saves go to the volume. Keep the original file private for rollback to 1.2 with its original Compose file. It will lack later edits.

Both the read-only bind import and the stdin import use a hard link to create the new file atomically without overwriting an existing one. The `nodehq-config` volume must use a filesystem that supports hard links. Otherwise, the first-start import stops with `Cannot import` and does not leave a partial file. Use a local Docker volume on a filesystem that supports hard links and retry.

If UID 10001 cannot read your host file, leave the bind block commented out and use this one-time stdin import **before starting 1.3**. The command checks the JSON and refuses to overwrite an existing configuration.

```sh
docker compose run --build --rm --no-deps -T nodehq import-devices < devices.local.json && docker compose up -d
```

### Docker access

For an instant local demo preview, set `NODEHQ_DEMO=1` and `NODEHQ_ALLOW_NO_AUTH=1` in `.env` (or uncomment those lines in `docker-compose.yml`). Uploads and clipboard entries in this simulated preview can still be changed. The in-memory demo share holds up to 16 MiB and 64 files including samples and pending uploads. Restarting clears it. Unfinished uploads expire after 15 minutes of inactivity. For a strictly read-only demo, also set `NODEHQ_HOSTED_DEMO=1`, start the container, and open `http://127.0.0.1:8840/`. For live use, leave Demo off, set `TAILSCALE_ALLOWED_USERS` in `.env`, and run `tailscale serve --bg --https=8840 http://127.0.0.1:8840` on the Docker host. Use Device Settings for display changes. Restart after changing Wake-on-LAN targets. Check status with `docker compose ps`.

Keep the host mapping on `127.0.0.1:8840`. The forwarder listens only on the container’s bridge address and accepts only the bridge gateway. It passes traffic to NodeHQ on container loopback, where protected live requests still require an allowed Serve identity or API token. Host processes can supply identity headers. Use a trusted host, keep the bridge dedicated to NodeHQ and avoid host networking. Forwarding requires an IPv4 default gateway.

Docker access has these limits:

- **Multiple networks.** The forwarder uses the first IPv4 default route to choose its listening address. If the container has several networks with gateways, it may listen on the wrong one. The published port then stops connecting rather than admitting another network. Attach the container only to the dedicated bridge in the supplied Compose file.
- **Trusted host.** Any host process that reaches the forwarder through `127.0.0.1:8840` or the container's bridge address is trusted at the transport layer and can forge identity headers. This is by design and unchanged from 1.2. Run NodeHQ only on a host whose processes you trust.
- **Docker userland proxy.** Keep the Docker daemon's default userland proxy enabled. With `"userland-proxy": false`, traffic through the loopback publish does not arrive from the bridge gateway, so the forwarder refuses it.

To check isolation, run these commands on the Docker host with NodeHQ running. The host health check must succeed. The second command uses the same image on Docker’s default bridge and must time out or report an unreachable destination. A successful connection fails the check.

```sh
curl --fail http://127.0.0.1:8840/api/health
docker run --rm --network bridge --entrypoint python nodehq:1.3.0 -c '
import errno, socket, sys
with socket.socket() as probe:
    probe.settimeout(3)
    result = probe.connect_ex((sys.argv[1], 8840))
    print(errno.errorcode.get(result, result))
    sys.exit(result not in (errno.EAGAIN, errno.ETIMEDOUT, errno.EHOSTUNREACH, errno.ENETUNREACH))
' "$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' nodehq)"
```

## Prerequisites

- Python 3.11 or newer. macOS has full host support, including local screen capture and pointer control. Linux has partial host support, including device monitoring, file sharing and tmux. Windows devices can be monitored as Tailscale peers.
- Tailscale running on the host and your client devices, with the `tailscale` CLI on PATH or the standard macOS Tailscale app installed. On macOS, NodeHQ also finds the App Store or standalone app CLI at `/Applications/Tailscale.app/Contents/MacOS/Tailscale`, plus Homebrew installs in `/opt/homebrew/bin` and `/usr/local/bin`, when they are missing from PATH. Enable MagicDNS and HTTPS certificates for the tailnet. [Tailscale Serve guide](https://tailscale.com/kb/1312/serve)
- A dedicated folder for `FILE_BROWSER_ROOT`. The default is `data/shared`. Keep personal files and secrets outside the share. Never use your home directory as the root.
- For live macOS screen capture, grant Screen Recording permission to the process running NodeHQ. Pointer input also requires Accessibility permission. Both features require an explicit opt-in.
- For a host shell, install `tmux` and configure an allowed Tailscale login. The default terminal runs a sandbox command set.

### Deploy on your tailnet

Set `TAILSCALE_ALLOWED_USERS` in `.env` to the comma-separated Tailscale logins that should have admin access. Keep the loopback defaults and leave the Demo and no-auth flags off. Start NodeHQ in one terminal, then configure Serve in a second terminal.

```sh
nodehq
```

```sh
tailscale serve --bg --https=8840 http://127.0.0.1:8840
```

Open the HTTPS address printed by Serve from a device on your tailnet. Serve forwards the browser’s Tailscale identity to NodeHQ. For programmatic access, set `NODEHQ_API_TOKEN` and send it to the HTTPS endpoint in an `Authorization: Bearer <token>` or `X-API-Token` header. Use a randomly generated ASCII token of at least 16 characters. Query-string tokens are rejected. Token clients can use the Serve endpoint without a Tailscale identity header. Browser mutations require an allowed Origin or same-origin Fetch Metadata.

### Optional device allowlist

Set `TAILSCALE_ALLOWED_DEVICES` in your private `.env` to limit access to specific client devices. Include your admin devices and both address families if a client uses both. Replace these sample values with your own and restart NodeHQ.

```dotenv
TAILSCALE_ALLOWED_DEVICES=100.64.10.10,fd7a:115c:a1e0::1
```

**Docker** requires an additional `127.0.0.1` entry for its loopback health probe. For example, use `TAILSCALE_ALLOWED_DEVICES=100.64.10.10,fd7a:115c:a1e0::1,127.0.0.1`. This also admits direct loopback traffic to the credential checks. Keep the published port bound to loopback. Serve requests still require a listed client IP.

An empty or unset list keeps the existing access checks. Otherwise, every request, including the dashboard, assets, health checks and WebSocket connections, must come from a listed address. The device check applies even with a valid login or token. Protected routes still require credentials. NodeHQ matches IPv4-mapped IPv6 addresses to their IPv4 equivalents, normalizes IPv4 and IPv6 literals at startup and rejects invalid entries, empty items, hostnames, ranges and scoped addresses. To recover from an incorrect list, correct it locally and restart.

Direct clients use the transport peer. **The device allowlist trusts [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) headers on loopback.** NodeHQ uses a single [forwarded client address](https://github.com/tailscale/tailscale/blob/main/ipn/ipnlocal/serve.go) when a loopback request reports HTTPS. A local process can forge these headers and claim an allowed device address or user identity. Run NodeHQ only on a host where you trust all local processes. Missing or ambiguous proxy addresses fail closed.

Device denials return HTTP 403 and record an `auth.device` audit event without credentials. The event keeps the transport `peer` separate from the normalized `client_ip`, which is null for missing or invalid addresses.

Credit for the `TAILSCALE_ALLOWED_DEVICES` pattern goes to [IgorLipo/nodehq](https://github.com/IgorLipo/nodehq) (MIT).

### Read-only viewers

Add a viewer by login or set a separate `NODEHQ_VIEWER_TOKEN` for a monitoring client. Use the same header formats as the admin token and a distinct random value of at least 16 ASCII characters. Keep tokens out of URLs and version control.

```dotenv
TAILSCALE_ALLOWED_USERS=operator@example.test
TAILSCALE_VIEWER_USERS=observer@example.test
```

Logins are case-insensitive. Admin wins when a login appears in both lists. A valid token selects its own role even when Serve also supplies a login. An invalid or ambiguous token returns HTTP 401 on protected routes, even for an admin login. The two tokens must differ. With no credentials configured, the live API stays locked.

Viewers see **View only** in the header. They can read fleet names and addresses, topology, device telemetry, service health, render progress, and Local AI speed, percentages and throughput history. Grant access only to people who may see that information.

The server omits token counts, pricing and estimated cloud savings from viewer responses and returns HTTP 403 for `GET /api/local-ai/tokens-24h`. This applies to live and demo data, even after an admin records usage. Viewer polls never record token usage.

The server permits only selected GET routes. Device settings, alerts, activity, detailed history and update reports are admin-only. Files (including listings, previews and downloads), transfers, clipboard contents, terminal sessions, screen images and control, interactive API docs, all writes and all WebSockets are off limits. This also blocks Wake-on-LAN, benchmarks and service actions.

`GET /api/auth/me` returns just the caller's role and write access, for example `{"role":"viewer","read_only":true}`. The dashboard reads the same fields from `/api/meta`. Admins have `read_only: false`. The public hosted demo reports `demo` with `read_only: true`. The local no-auth preview reports `demo` with `read_only: false` because it permits simulated actions. Selecting demo data never changes an authenticated viewer's permissions.

## Configuration

The launcher reads environment variables and fills missing values from `.env`. Values such as `LOCAL_LLM_LABEL=Local AI` and single-line JSON objects can be written directly. [Example configuration](.env.example)

| Setting | Default | Purpose |
| --- | --- | --- |
| `NODEHQ_HOST`, `NODEHQ_PORT` | `127.0.0.1`, `8840` | Loopback upstream for Serve. |
| `NODEHQ_ALLOW_NON_LOOPBACK` | `0` | Leave off for the supported deployment. |
| `TAILSCALE_ALLOWED_USERS`, `NODEHQ_API_TOKEN` | empty | Admin logins and optional admin API credential. |
| `TAILSCALE_ALLOWED_DEVICES` | empty | Optional comma-separated client IP addresses for all roles. |
| `TAILSCALE_VIEWER_USERS`, `NODEHQ_VIEWER_TOKEN` | empty | Read-only logins and optional viewer API credential. |
| `NODEHQ_ALLOWED_ORIGINS` | same origin | Add comma-separated browser origins (scheme and host) to the dashboard’s own origin. |
| `NODEHQ_DEMO` (`DEMO`) | `0` | Force Demo for every request. |
| `NODEHQ_ALLOW_NO_AUTH` | `0` | Permit a direct loopback preview with `NODEHQ_DEMO=1`. |
| `NODEHQ_DB_PATH` | `data/nodehq.db` | SQLite store for rolling token counts. |
| `NODEHQ_AUDIT_LOG` | `audit.jsonl` alongside the token database (normally `data/audit.jsonl`) | Private JSON-lines audit file for device denials and privileged operations. Rotates at 5 MiB with three backups. Demo servers and simulated screen input use stderr only. |
| `NODEHQ_ALIASES`, `NODEHQ_DEVICES_FILE` | empty, `devices.local.json` | JSON hostname-to-label overrides and the local device configuration. |
| `NODEHQ_KEY_EXPIRY_WARN_DAYS` | `7` | Warn this many days before a live Tailscale key expires. Use a whole number. Zero shows only expired keys. Invalid or negative values fall back to 7. |
| `NODEHQ_ENABLE_DOCS` | `0` | Enable authenticated `/docs`, `/redoc` and `/openapi.json`. Interactive docs load their UI assets from jsDelivr under a route-specific CSP. |
| `NODEHQ_ENABLE_SCREEN_CONTROL` | `0` | Enable macOS snapshots and pointer input. |
| `FILE_BROWSER_ROOT` | `data/shared` | Dedicated folder for browsing, downloads and checksummed uploads. |
| `TERMINAL_MODE` | `sandbox` | Set to `tmux` for sessions on the NodeHQ host. |
| `NODEHQ_JOB_STALL_SECONDS` | `600` | Seconds without observable progress before a job shows **Stalled**. Use a positive integer. |
| `LOCAL_LLM_URL`, `LOCAL_LLM_LABEL` | empty, `Local AI` | Enable and name the optional llama.cpp or Ollama panel. `LLAMA_SERVER_URL` is a fallback for the URL. |
| `LLAMA_MODEL_ALIAS` | empty | Friendly name for a model identified by a raw blob hash. |
| `CLOUD_INPUT_USD_PER_1M`, `CLOUD_OUTPUT_USD_PER_1M` | `3.0`, `15.0` | Prices for estimated savings per million observed prompt and completion tokens. |
| `WINDOWS_AGENT_HOSTNAME` | `Windows PC` | Windows telemetry display name. |
| `SCREEN_VNC_URL`, `SCREEN_VNC_LABEL` | empty, `macOS Screen Sharing (Tailscale)` | Screen-sharing link and display label. |
| `WOL_ALLOWLIST_JSON`, `WOL_DEVICES_JSON` | empty | JSON objects mapping device IDs to MAC addresses. |
| `BLENDER_RENDER_DIR`, `BLENDER_LOG_PATH`, `BLENDER_TOTAL_FRAMES` | empty, empty, `240` | Render frame directory, optional progress log and expected frame count. |
| `NODEHQ_TESTING` | unset | Reserved for pytest’s synthetic transport identities. |

### Job activity and stopping a session

The Home job bar shows when Blender, Local AI and a terminal session last made progress. The terminal summary highlights a stalled session first. Open **Terminal** for the full list. **Still working** means NodeHQ saw recent activity. **Stalled** means the time since the last activity reached the configured threshold. A quiet shell or a long frame can look stalled while work continues. NodeHQ never stops a job automatically.

In **Terminal**, choose **Stop** beside a session, verify its name, then choose **Stop Session** or **Cancel**. Stopping closes that tmux session for all attached clients. Running commands in its unshared windows can end and unsaved work may be lost. Stop requires authenticated live access, `TERMINAL_MODE=tmux` and a configured Tailscale allowlist. Demo shows both activity states with Stop disabled. Sandbox sessions cannot be stopped.

`POST /api/terminal/sessions/{session_name}/stop` targets one exact listed name of 1–32 letters, digits, underscores or hyphens, with no leading hyphen. Pass both `session_id` and `generation` from the session list as query parameters. The generation combines the tmux server PID, server start time and session creation time. Stop rechecks this identity inside tmux before closing the session. Reconnecting never creates a missing live session. Use Create to start one. Success returns `{"ok":true,"session":"build","stopped":true}`. Invalid names and missing or malformed IDs return 400, missing or replaced sessions return 404, and demo or sandbox requests return 403. A 503 means the stop could not be confirmed. Check the session list before retrying. The private audit log records the actor, peer and outcome of `tmux.stop` without command text or pane contents.

When opening a listed session over `/ws/terminal`, supply its exact `session` name, `session_id` and `generation`. The attachment and subsequent snapshots identify the displayed `pane_id`. Send the acknowledged `session`, `session_id`, `generation`, `pane_id` and allowlisted `key` to `POST /api/terminal/key`. Commands and keys stay on that pane when another tmux client changes focus. Input is blocked while tmux pane synchronization is enabled. If Create returns a confirmed `session` with `sessions: null`, refresh the list with GET before taking another action.

Active items in `/api/terminal/sessions`, `/api/services` (Blender) and `/api/local-ai` include `progress_state` (`working` or `stalled`), `last_progress_at` (ISO 8601 UTC) and `idle_seconds`. NodeHQ uses tmux session and window activity times, the newest frame timestamp for unfinished renders, and token changes for active inference. Inference tracking starts with the first observed sample, runs in memory while telemetry is polled and resets when the job goes idle or NodeHQ restarts. Empty render folders, completed renders and idle models have no active badge.

### Phone alerts and activity timeline (v1.3)

Open the bell in the top bar to see **Activity & Alerts**. Filter by device or event type, or choose **Unacknowledged** to review the alerts counted on the bell. Acknowledging an alert clears it for everyone on this hub. The event stays in the timeline.

**Delivery stays local by default.** The feed works without an account or a notification service. To see browser notifications, open NodeHQ over HTTPS, turn on **Browser notifications** and grant permission on that device. The dashboard waits 15 seconds after each refresh before polling again. Browsers can suspend background tabs. For delivery when the app is closed, configure a receiver on the host, restart NodeHQ and choose **Send test alert**. Demo previews use a read-only sample feed with delivery disabled.

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `NODEHQ_ALERT_NTFY_URL` | empty | Full topic URL on your ntfy server or ntfy.sh. Subscribe to the same topic on your phone. |
| `NODEHQ_ALERT_NTFY_TOKEN` | empty | Optional bearer token sent only to ntfy. |
| `NODEHQ_ALERT_WEBHOOK_URL` | empty | HTTP(S) receiver, including a tailnet service, Home Assistant, Discord or Slack webhook. Each JSON POST includes an `event` code and the same message in `text` and `content`. |
| `NODEHQ_ALERT_GRACE_SECONDS` | `60` | Require repeated offline evidence over this interval. Set to 0 for immediate transitions. |
| `NODEHQ_ALERT_COOLDOWN_SECONDS` | `300` | Minimum interval between alerts of the same type for one device. Recovery uses a separate cooldown. |
| `NODEHQ_ALERT_DISK_PERCENT` | `90` | Usage threshold from 1 through 100 on the NodeHQ host’s data volume. Tailscale does not supply peer disk usage. |
| `NODEHQ_ALERT_STALL_SECONDS` | `900` | Seconds since the latest frame of an incomplete Blender render. Minimum 1. |

Keep topic URLs, webhook URLs and tokens in the host’s private environment. Use HTTPS or a trusted private transport. A public topic can be read by anyone who knows its name. NodeHQ sends a short event description without device IDs, filenames, log text or commands. Receivers must accept a direct POST. NodeHQ ignores redirects and reports test delivery failures by channel. Each receiver has an independent queue of 64 pending messages. Delivery is best effort with an eight-second deadline including queue time. If the queue fills or delivery expires, the alert remains in the local feed.

The live server samples every 30 seconds, even without a browser. The first fleet snapshot establishes a baseline. Missing peers and unavailable status snapshots interrupt the offline grace period. After an hour without a device, its next appearance establishes a fresh baseline. Disk and stall alerts rearm when usage drops or progress resumes. Set `BLENDER_RENDER_DIR` and `BLENDER_TOTAL_FRAMES` to track a render. Monitoring starts with the first frame and stops at the expected count. Choose a stall interval longer than a typical frame.

The latest 500 events, active disk and stall conditions, and alert cooldowns live in `state/activity.jsonl` beside the token database, outside the file share. NodeHQ replaces the file atomically. The feed includes device IDs, alert triggers and acknowledgements, terminal and job activity, wake requests, transfers and audit summaries. It omits audit identities, clipboard bodies and terminal contents. Repeated screen and terminal input events may be grouped. The separate audit log retains its original detail. With `NODEHQ_DB_PATH=:memory:`, the feed lasts until restart.

The authenticated API exposes `GET /api/alerts` and `GET /api/timeline?kind=device&device_id=mini-pc&limit=25`. All timeline filters are optional. Results are newest first, with a default limit of 100 and a maximum of 500. Use `POST /api/alerts/test` or `POST /api/alerts/{id}/ack` in live mode.

### Shared files

Drag and drop files onto the Transfers drop zone, or choose files there. Uploads are chunked and can be paused and resumed. NodeHQ verifies the completed file with SHA-256 before publishing it.

Uploads accept up to **256 MiB per file** and up to 4 MiB per chunk. Each share has a 1 GiB staging quota, including space reserved for assembly and chunk overhead. A concurrent upload may leave insufficient space for a new one. NodeHQ checks the full-file SHA-256 before publishing and keeps existing files when names collide.

### Tailscale key expiry and last seen

Connections shows a warning on the host or a peer when its key has expired or falls within the warning window, including the exact cutoff. Open the device for details. If the key has expired, sign back in to Tailscale on that device. NodeHQ only reads the status and cannot renew keys.

If Tailscale requires sign-in and confirms the host key expired, Connections shows the host as offline and hides cached peers until the host reconnects.

Live Connections refreshes every 30 seconds while visible, including any open device details. A fleet request times out after 12 seconds so you can refresh again. Countdown and **Last seen** labels use the server's clock. Open a device to see exact dates and times in your local time zone.

Offline cards show **Last seen** even if the device recently exchanged traffic. If Tailscale supplies no usable time, the card shows **Offline**. In Demo, Workstation PC starts with four days left and the iPhone was last seen 14 minutes ago. Live settings do not affect these examples.

Each device in `GET /api/fleet` includes `key_expiry` and `last_seen` as UTC ISO timestamps, `key_expires_in_days` as signed fractional days, and the booleans `key_expired` and `key_expiry_warning`. Missing, zero or invalid timestamps become `null`. If Tailscale reports `Expired: true`, NodeHQ shows **Key expired** even without a date. A conflicting future expiry and its countdown become `null`. Otherwise an unknown or disabled expiry produces no warning.

### Devices, Settings Screen, and Wake-on-LAN

Open the **Device Settings** sheet from the top bar (sliders icon) to edit friendly display names (`aliases`), hardware icons (`icons` from the shipped set in `nodehq/static/devices/`), and Primary / Secondary or custom group labels (`primary`, `groups`) directly in the browser without hand-editing `devices.local.json`. To add an override for a device that has yet to join, enter its hostname, choose **Add Device**, then give it a name, icon or group to enable **Save Changes**. Saving via `PUT /api/settings/devices` requires authenticated live access, writes `devices.local.json` atomically with `0600` permissions, preserves untouched sections such as `lan_devices` and Wake-on-LAN allowlists, logs an audit entry, and updates `/api/fleet` immediately without restarting the server. In Demo mode, the Settings sheet opens as a read-only preview and `PUT /api/settings/devices` returns `403`.

`NODEHQ_ALIASES` takes precedence over file aliases for matching hostnames and device IDs. These names are read-only in the sheet. Remove the environment entry and restart to use the file alias or rename the device in the browser.

For API clients, fetch `GET /api/settings/devices` and send its `revision` and all four sections (`aliases`, `icons`, `primary`, `groups`) in the PUT. Missing fields return `400`. If another edit changed the file, the server returns `409`. Reload and reapply your changes. The request limit is 256 KiB. Existing custom icon filenames can be kept or replaced with a shipped icon.

You can also edit `devices.local.json` directly (or copy `devices.local.example.json` for manual setup) to customize names, icons, groups, and LAN devices. Add a LAN device under `lan_devices` with a stable `id`, exact hostname matches (case-insensitive), and its MAC address to allow Wake-on-LAN for that device. You can also supply a device-ID-to-MAC map in `WOL_ALLOWLIST_JSON` or `WOL_DEVICES_JSON`. The server loads Wake-on-LAN targets at startup. Clients request a wake by ID. The server looks up the destination in its own allowlist. Replace the example’s documentation-only address and placeholder MAC with the device’s actual LAN settings. Keep the local device file private. [Example device file](devices.local.example.json)

### Hardware health in v1.3

Open **Connections → Live** for the dashboard host and any paired devices. The host panel works without a Local AI endpoint. The same readings appear in **Local AI** when configured. Demo mode uses synthetic readings only. Fleet, Local AI and the host endpoint use the same two-second demo sample. Simulated token usage stays in memory for a rolling 24 hours, including on a live server with `?demo=1`. Look for normal pressure and low swap on the Mac Studio and a disk warning on Workstation PC.

| Platform | Available readings |
| --- | --- |
| macOS | Apple chip and unified memory hint, swap, memory pressure, thermal state, GPU utilization and the hottest readable CPU or die sensor. Dedicated VRAM stays blank on unified memory. |
| Linux | CPU and system temperatures from optional psutil sensors, NVIDIA utilization, VRAM and GPU temperature from `nvidia-smi`, or DRM and hwmon counters on supported AMD cards. |
| Windows | NVIDIA readings from `nvidia-smi` when available, with Windows GPU Engine utilization as a fallback. |

NodeHQ prefers the macOS kernel pressure level. When that is unavailable, it uses the label or free percentage from `memory_pressure`, then estimates available memory from free and inactive pages in `vm_stat`. The percentage fallback marks less than 15% as warning and less than 5% as critical. Thermal state comes from an explicit `pmset -g therm` reading or the Foundation thermal state. Optional sensors return null when unsupported. Invalid values are discarded. GPU readings describe one adapter at a time.

The Mac temperature probe uses IOKit in a short-lived isolated Python process. Sensor names and availability vary across chips and OS versions. The dashboard omits temperatures it cannot read.

**Disk health** is cached in memory for ten minutes, including unavailable checks. macOS uses `diskutil info -all` and groups partitions by `Part of Whole`. A failure without a known parent appears as **Unidentified disk failing**. Linux checks up to 32 readable whole disks with `smartctl -H -j -n standby` when installed. A blocked or offline device can also trigger a warning from sysfs. Windows queries WMI PredictFailure through noninteractive PowerShell. A failure appears as **Unidentified disk failing** because the query does not return a disk number. Diagnostics have a 512 KiB output limit and a timeout of at most two seconds. A slow check may first appear as **Unknown** and populate on the next refresh.

**Healthy** means at least one disk reported a pass with no reported issues. Other disks may lack coverage. **Unknown** means no usable reading. **Warning** or **Failing** identifies an issue to investigate on the device. No elevation, repairs or disk self-tests are requested. Volume names, serial numbers, command output and errors stay off the wire.

The authenticated `/api/fleet` response includes a cached host `hardware` object (initially `pending`) and any paired readings under `devices[].helper`. `/api/telemetry/hardware` refreshes the host independently. Live and Local AI clear host readings on a failed refresh, a three-second request timeout or expiry. The 30-second freshness limit includes collection, cache age, transit and sleep. A sample generation prevents older replies from replacing newer disk warnings. The dashboard requests optional hardware fields with `X-NodeHQ-Hardware: 1` on the existing authenticated helper request. Older helpers still supply the original readings. Network rates and updates use separate `X-NodeHQ-Network: 1` and `X-NodeHQ-Updates: 1` headers. A request without any of these headers keeps the original command-free v1 format.

### Optional live stats from other devices

Open **Connections → Live** to see CPU, GPU, RAM and main disk use on paired devices. `nodehq-helper serve` requires an existing token and serves one authenticated, read-only endpoint, `GET /metrics`. Extended readings use fixed local diagnostic commands without admin rights. The caller cannot supply commands, disk paths or switches. Both demos use simulated data only.

**On each monitored machine**, use Python 3.11+ in a dedicated virtual environment. From a clone of this repo the helper-only install is `python -m pip install --no-deps .`. CPU, GPU, memory and disk readings use the standard library. For network rates, also run `python -m pip install 'psutil>=5.9.0'` in the helper environment. A full dashboard install with `python -m pip install '.[telemetry]'` includes both the helper and psutil.

On macOS or Linux, run the following from the repo directory. On Windows, create the environment with `py -3 -m venv .venv` and activate it in PowerShell with `.\.venv\Scripts\Activate.ps1`, then start at the install command.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --no-deps .
nodehq-helper pair
nodehq-helper serve --dry-run
nodehq-helper serve
```

This starts on `127.0.0.1:8841` for a same-machine check. For a remote device, stop it with Ctrl+C and run `nodehq-helper serve --bind 100.64.10.12`, substituting that device’s Tailscale IP. Use `--port` on a busy port. Keep the helper running and allow only the dashboard host to reach it in your tailnet policy. HTTP relies on Tailscale for transport privacy.

Direct remote binds require a running Tailscale kernel tunnel (`TUN: true`) and the address on the daemon’s current, unexpired local device. The helper reads status over the system Unix socket on Linux or macOS, or the [administrator-protected named pipe](https://github.com/tailscale/tailscale/blob/main/paths/paths.go) on Windows. The old `--allow-public` bypass is disabled. Restart the helper if you change tailnets.

**Without a verifiable daemon socket or pipe**, leave the helper on loopback. For example, [macOS app installs](https://github.com/tailscale/tailscale/blob/main/safesocket/safesocket_darwin.go) can advertise a stale TCP port or need a process lookup to find a private credential. The helper won't trust an unidentified listener or search for app credentials. On that machine, run this [Tailscale Serve TCP forwarder](https://tailscale.com/docs/reference/tailscale-cli/serve#use-a-tcp-forwarder) separately.

```sh
tailscale serve --bg --tcp=8841 tcp://127.0.0.1:8841
tailscale serve status
```

Use the machine’s numeric Tailscale IP and the forwarded port in the dashboard. Keep token authentication enabled and restrict tailnet access to the dashboard host. Forwarded connections share a loopback source. Never use Funnel. To stop forwarding, run `tailscale serve --tcp=8841 off`.

Only the explicit `nodehq-helper pair` command creates a key or displays the token. It reuses an existing key or creates `nodehq/helper.key` under your config directory (mode 0600 on POSIX). On POSIX, use a directory owned by you or root, preferably mode 0700. Group or other write access requires the sticky bit. On Windows the key must be a regular file owned by your account with a protected, user-only access list. The helper rejects reparse points and old keys with inherited permissions. If an existing key fails this check, move it out of the way privately, run `nodehq-helper pair` again and update the dashboard pairing. Alternatively set `NODEHQ_HELPER_TOKEN` to a unique random secret of 32–256 printable ASCII characters without spaces. Keep the token out of URLs, shell history and screenshots.

**On the dashboard host**, add a top-level `helpers` object to the existing gitignored `devices.local.json`. For a remote helper, copy the device’s stable `ID` exactly (including case) from `tailscale status --json` as the key. Update any existing remote hostname keys. Unique hostnames and LAN aliases work only for loopback URLs. Replace both placeholders below and keep the file outside the shared folder and the public static directory.

- **Native macOS or Linux** — As the user running NodeHQ, run `chmod 600 devices.local.json`.
- **Linux Docker** — Store the file in the writable `nodehq-config` volume. Follow the Compose import steps above when migrating an existing file. Verify the directory with `docker compose exec nodehq test -w /app/config`. After importing or saving settings, run `docker compose exec nodehq test -r /app/config/devices.local.json` to check file access.

```json
{
  "helpers": {
    "<stable device ID>": {
      "url": "http://100.64.10.12:8841",
      "token": "<paste the pairing token here>"
    }
  }
}
```

NodeHQ accepts loopback or a numeric address currently listed for the paired device by the dashboard’s local `tailscale status --json`. Use brackets for IPv6. Remote polling requires `TUN: true` on the dashboard host, current unexpired network-map identities for both devices, a valid local Tailscale address and a single device claiming the destination IP. NodeHQ checks the pairing, configuration file version, tunnel and address ownership immediately before connecting and again before sending credentials. The socket must use one of this host’s Tailscale addresses and reach the exact paired address and port. Missing or mismatched data leaves the helper offline. The stock Docker image lacks the Tailscale CLI, so remote helpers stay offline there even if the host runs Tailscale Serve. Use a native dashboard with working Tailscale status for remote monitoring. Check for conflicting VPN routes if the socket uses a different local address. NodeHQ refuses redirects. The browser gets readings, status and a temporary series ID so it can distinguish a new pairing without seeing the helper URL or token.

Refresh Connections, select **Live** and expand **Other Tailnet Nodes** if needed. The visible view polls again five seconds after each attempt. After 2.5 seconds the dashboard returns available readings while slower helpers finish in the background. A dash marks an unavailable counter, including a provider that takes longer than 650 ms or whole-system CPU on Windows machines with multiple processor groups. **Stale** means the sample time differs from the dashboard server clock by at least 30 seconds. The browser counts request time and time asleep and keeps the earliest expiry when the same reading arrives again. **Helper offline** covers verification failures, failed authentication and timeouts. Both keep the last good readings. Check the device clocks, Tailscale status, bind address and token. To unpair, remove the entry, refresh Connections and stop the helper.

If discovery fails, Live keeps the last readings for unchanged pairings and marks them offline. While remote cards are polling, the dashboard retries discovery at most once every five seconds. An incomplete device list triggers a browser refresh after 5, 10, 20 and then 30 seconds between attempts. A fleet request times out after 12 seconds, including the response body. Removing or replacing a pairing clears its old readings.

### Device card sparklines

In **Connections → Library** or **Live**, each card shows recent CPU and RAM percentages and network traffic when available. The solid blue line shows received bytes per second (Rx). The dashed slate line shows sent bytes per second (Tx) on the same scale. A dot represents one reading. A dash means the latest reading is missing. Unavailable series and offline cards have no chart. Compact rows stay unchanged.

Install the optional `telemetry` extra on the host and psutil on each helper where you want network rates. NodeHQ divides the change in system-wide byte counters by elapsed monotonic time. The first reading, a counter reset or a missing provider produces a null rate. Older helpers still provide their original metrics. Demo uses repeatable simulated readings for online and idle devices and never samples live counters.

The existing authenticated `GET /api/fleet?points=24` response includes an optional `sparklines` object on each device. Request 1–60 readings per device (default 24). Arrays use the same oldest-first `ts` sequence and include only available fields from `cpu_percent`, `memory_percent`, `net_rx_bps` and `net_tx_bps`. Missing readings within an array are null. Cards update from the host and batch helper polls without a history request per device.

### Live Stats history

In **Connections → Live**, choose **History** on this host or a paired device. Select **15m**, **1h** (default) or **6h**. Hover or tap a chart to see a reading and its local time. With a keyboard, focus the chart and use the arrow keys, Home or End. Press Escape or choose **Done** to close. Demo shows simulated history for Mac Studio and Workstation PC immediately.

The visible Library and Live views request host counters about every ten seconds, even without Local AI. Local AI and Windows telemetry also contribute host readings. Within each five-second interval, NodeHQ keeps the newest available value for each host counter. If the fleet loses the host’s stable ID, live counters remain available and host history pauses until the fleet identifies the host again. Each fresh peer helper poll adds a point. Unavailable counters are excluded from the minimum, average and maximum. GPU appears only when measured. Gaps longer than 30 seconds break the live chart line.

Each dashboard process keeps up to 4,320 readings per device in memory for up to 128 devices. That's about six hours at five-second intervals. More frequent peer polls can shorten that peer’s history. The oldest samples roll off first, and a full fleet buffer evicts the least recently sampled device. Restarting clears history. A failed configuration read pauses helper polling and preserves history. Live retries automatically. A confirmed pairing change or removal clears that device’s history.

Until the fleet identifies this host, local readings stay private. If Tailscale status becomes unavailable, NodeHQ pauses history collection and hides the saved readings. When the fleet and helper configuration recover, only matching devices and pairings regain their history. During a temporary outage, `GET /api/fleet/helpers` returns HTTP 503 with a five-second retry interval. A successful empty response means there are no paired helpers for the current fleet.

The dashboard's access rules apply to `GET /api/fleet/{device_id}/history?window=1h`. Use the `id` from `GET /api/fleet`. The response includes `device_id`, `window`, `points` and a `summary` for percentage metrics. Each point contains `ts` (Unix seconds), `cpu_percent`, `memory_percent`, `disk_percent` and `gpu_percent` (0–100 or null), plus `net_rx_bps` and `net_tx_bps` (bytes per second or null). The current host sample is available at `GET /api/telemetry/host`. Reading history alone never polls a device. Unknown IDs return an empty series.

### Updates & Uptime (v1.3)

Open a device in **Connections** or choose **Options**. The blue badge counts known pending OS updates plus one if Tailscale reports a newer client. A required reboot appears separately. A missing badge can mean the device has no update information. In demo mode, open **Other Tailnet Nodes → Linux Mini PC** to see a simulated pending reboot.

The dashboard reads its own machine. Pair a [live stats helper](#optional-live-stats-from-other-devices) for the same readings on another computer. Update the dashboard first, then the helpers. The dashboard still accepts older helpers. Unpaired devices can show the OS and client details advertised by Tailscale. NodeHQ never substitutes host readings for a peer.

| Reading | Source and limits |
| --- | --- |
| OS | Linux release files and the local update-notifier cache, macOS system version and cached Software Update preferences, or the Windows version. Missing or unrecognized counts stay unknown. No package refresh or software scan runs. |
| Tailscale | Local daemon status or that device’s fleet record. A version alone does not establish whether an update exists. |
| Containers | With Docker on the service PATH and access to the local engine, NodeHQ reads running containers and the age of their oldest image. Age is a build date hint. There is no registry check, image pull or container change. Remote Docker contexts are ignored. Leave Docker permissions unchanged if this row is absent. |
| Last reboot | Kernel uptime and UTC boot time, plus the Linux `/var/run/reboot-required` marker. |

Each machine caches local checks in memory for 15 minutes, including unavailable results. Uptime advances between checks. Docker has a shared 1.5-second budget for both reads. Slow readings can appear on the next refresh. Fleet requests use cached helper samples. Opening a paired device can refresh a missing or expired sample. No elevated permissions or new settings are required.

`GET /api/fleet/{device_id}/updates` uses the same authentication as the fleet. It returns `os`, `tailscale`, `containers`, `boot_time`, `uptime_seconds`, `reboot_required` and the fleet's `update_count`. For a paired peer, `helper` reports its state and, when available, the sample's Unix timestamp and remaining freshness in milliseconds (`fresh_ms`). Cards drop helper counts when that time runs out. Unknown readings are `null`. The helper's optional `updates` object and host telemetry include only the readings, without container names, image identifiers, package titles or raw daemon output. Demo requests use simulated data only.

### Network map labels

Open **Map** (Tailnet Constellation) and choose a label above the devices. The first line always shows the device name. **Host** adds its subtitle. Choose **IP**, **Wi-Fi**, **Latency** or **MAC** to replace the subtitle with a smaller reading on the second line. Use Tab and the arrow keys to switch labels. The browser remembers just the selection when local storage is available. Devices without a reading keep their name and subtitle. Connection lines show whether each link is Direct or Relay, with its latency when available. Select a device to see its details.

| Label | Source |
| --- | --- |
| Host | Device name and subtitle only |
| IP | Tailscale IPv4 address. A LAN-only device has no Tailscale IP. |
| Wi-Fi | Signal in dBm for the NodeHQ host’s default interface on Linux or macOS. Ethernet, remote devices and unavailable readings stay blank. |
| Latency | Online peer RTT from status or the map’s background Tailscale pings, valid for up to 30 seconds. Bright blue is below 25 ms, slate blue is 25–80 ms, and deep navy blue is above 80 ms. |
| MAC | The matching `lan_devices` entry’s `mac`, or the host’s default interface address when readable |

The live `/api/fleet` devices and `/api/fleet/topology` nodes include `hostname`, `ip`, `wifi_rssi_dbm`, `latency_ms` and `mac_address`. Missing values are `null`. Anyone with dashboard access can read these addresses. Interface checks run without sudo, use a 30-second cache and may take a refresh to appear. Demo uses masked sample addresses such as `100.64.x.12` and `xx:xx:xx:xx:xx:47`. It skips host checks and leaves the device Wi-Fi and latency overlays blank. Demo connection lines show simulated latency.

### Host and model telemetry

<img src="docs/media/pr-proof/v1.4-local-ai/demo-1440.jpg" width="1440" alt="Local AI demo with machine readings and paired workers">

The [read-only Local AI view](docs/LOCAL_AI.md) monitors the configured llama.cpp endpoint. Open it from Connections even when no model server is configured. The existing performance dashboard and its throughput test remain separate.

Live host telemetry, including the Windows telemetry endpoint, samples the machine running NodeHQ. Install the optional `psutil` extra with `.venv/bin/python -m pip install '.[telemetry]'` for host metrics such as CPU, memory, and disk usage. A peer card shows a dash when a measurement is unavailable.

The Local AI throughput probe requests a fixed token budget (300 for llama.cpp, 200 for Ollama) and measures generation in tokens per second. A model can finish early, and elapsed time depends on the model and hardware. Model switching and simulated service restarts are available in Demo.

### QR quick-share

Each device card has a QR button. In live mode, the code opens this NodeHQ dashboard and keeps the Serve port, then uses `#device=<slug>` to scroll to and highlight that device. Demo and hosted-demo codes open the public demo at `https://nodehq.apps.grok.bot/#device=<slug>`.

### macOS notch HUD

An optional native Swift companion lives in `companion/macos-notch/`. It shows a top-center pill with online NodeHQ devices, local LLM generation speed in tok/s, and unified RAM and swap. It is read-only.

From `companion/macos-notch/`:

```sh
swift build -c release
.build/release/nodehq-notch
```

`swift run nodehq-notch` also launches it. See [companion/macos-notch/README.md](companion/macos-notch/README.md) for settings and smoke flags.

## Privacy & Disclaimer

- **No telemetry or tracking:** NodeHQ runs locally on your own hardware and sends no analytics or usage telemetry to the author. If you configure an alert receiver, NodeHQ sends the documented messages to that receiver.
- **Public demo:** The hosted read-only demo at [nodehq.apps.grok.bot](https://nodehq.apps.grok.bot) serves simulated sample data only, requires no login, and stores no user input (standard hosting access logs may still apply on the hosting provider).
- **Use at your own risk:** NodeHQ is open-source software provided "as is" under the [MIT License](LICENSE), without warranty of any kind. You are solely responsible for securing your own machines, Tailscale network, and access controls.
- **Not affiliated with Tailscale:** NodeHQ is an independent open-source project and is not affiliated with, sponsored by, or endorsed by Tailscale Inc.

## Project information

[Security and private reporting](SECURITY.md) · [Development and tests](CONTRIBUTING.md) · [Artwork provenance](ASSETS.md) · [MIT license](LICENSE)
