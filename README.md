# NodeHQ

A self-hosted Tailscale fleet dashboard, Local AI telemetry monitor, and Add-to-Home-Screen phone app (iOS & Android) in one lightweight Python package.

**[Try the live read-only demo →](https://nodehq.apps.grok.bot)** (no install or Tailscale required).

![NodeHQ Desktop and Mobile](docs/media/nodehq-hero.png)

## Quick Start (30 seconds)

Try it instantly with [uvx](https://docs.astral.sh/uv/), no clone required:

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

Or install from a clone:

```sh
git clone https://github.com/tylerscott-scott/nodehq
cd nodehq
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
nodehq init
nodehq
```

After `nodehq init` finds Tailscale, `nodehq` starts the live dashboard on loopback. Opening `http://127.0.0.1:8840/` on that computer shows setup instructions instead of the dashboard, because a direct loopback request has no Tailscale identity. Run the printed `tailscale serve` command, then open the HTTPS Serve address, including the NodeHQ port, for example `https://<machine>.<tailnet>.ts.net:8840/`. If Tailscale is offline, `nodehq init` configures the local demo preview and prints the loopback preview command.


![NodeHQ Walkthrough](docs/media/nodehq-walkthrough.gif)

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

Open `http://127.0.0.1:8840/`. The preview supplies simulated devices, a temporary file share and a sandbox terminal. No-auth requires `NODEHQ_DEMO=1`. It accepts a loopback peer and a Host of `localhost`, `127.0.0.1` or `[::1]`, optionally with a port. Tailscale identity, Funnel and forwarded headers are rejected, even from a loopback connection. Live screen capture, pointer control and tmux are unavailable in this mode. Stop the preview with Ctrl+C before starting the live dashboard.

### Clipboard and pinned snippets

Open **Files & Clipboard** on two devices. Paste text or use **From this device**, then tap **Send**. The panel checks for changes every two seconds while visible. Pin a clip to keep it beyond the five recent items. Pinning removes its expiry, and unpinning returns it to the top of history without a timer.

**Sensitive** masks the preview until you choose **Reveal**. The timer defaults to five minutes in the UI. Anyone with access to the dashboard can reveal these clips. Live clips are stored as plain text in `state/clipboard.json` under the directory containing the fleet database. Keep that directory outside the shared folder. Local demo clips stay in memory, and the hosted demo rejects writes.

### Hosted read-only demo

Grok Build and other PaaS hosts can publish a public sample dashboard without Tailscale. Set `NODEHQ_DEMO=1`. When `PORT` is present, or when `NODEHQ_HOSTED_DEMO=1`, NodeHQ binds `0.0.0.0` on `PORT` (falling back to `NODEHQ_PORT`) and serves a strictly read-only demo: sanitized sample devices, in-memory sample files, simulated Local AI metrics, and no shell, host filesystem, or write mutations. The default live dashboard still binds loopback only when `NODEHQ_DEMO` is off. `app.py` is the hosted entrypoint and forces this read-only demo mode.

## Docker

Run NodeHQ in a container with Docker Compose. The image runs as a non-root user and keeps NodeHQ on loopback inside the container; Compose publishes it only on the host's loopback address.

```sh
git clone https://github.com/tylerscott-scott/nodehq
cd nodehq
cp .env.example .env
cp devices.local.example.json devices.local.json
docker compose up -d
```

For an instant local demo preview, set `NODEHQ_DEMO=1` and `NODEHQ_ALLOW_NO_AUTH=1` in `.env` (or uncomment those lines in `docker-compose.yml`). That preview is simulated, and demo uploads, clipboard, and terminal state can still be changed. For a strictly read-only demo, also set `NODEHQ_HOSTED_DEMO=1`, start the container, and open `http://127.0.0.1:8840/`. For live use, leave Demo off, set `TAILSCALE_ALLOWED_USERS` in `.env`, and run `tailscale serve --bg --https=8840 http://127.0.0.1:8840` on the Docker host. Edit `devices.local.json` and run `docker compose restart` to apply device changes. Check status with `docker compose ps`.

Keep the Compose port mapping on `127.0.0.1:8840` and never publish `8840` publicly: Docker's port forwarder makes outside traffic look like it came from loopback. Live Docker mode needs access to the host's Tailscale, and `tailscale serve` runs on the Docker host.

## Prerequisites

- Python 3.11 or newer. macOS has full host support, including local screen capture and pointer control. Linux has partial host support, including device monitoring, file sharing and tmux. Windows devices can be monitored as Tailscale peers.
- Tailscale running on the host and your client devices, with the `tailscale` CLI on PATH or the standard macOS Tailscale app installed. On macOS, NodeHQ also finds the App Store or standalone app CLI at `/Applications/Tailscale.app/Contents/MacOS/Tailscale`, plus Homebrew installs in `/opt/homebrew/bin` and `/usr/local/bin`, when they are missing from PATH. Enable MagicDNS and HTTPS certificates for the tailnet. [Tailscale Serve guide](https://tailscale.com/kb/1312/serve)
- A dedicated folder for `FILE_BROWSER_ROOT`. The default is `data/shared`. Keep personal files and secrets outside the share. Never use your home directory as the root.
- For live macOS screen capture, grant Screen Recording permission to the process running NodeHQ. Pointer input also requires Accessibility permission. Both features require an explicit opt-in.
- For a host shell, install `tmux` and configure an allowed Tailscale login. The default terminal runs a sandbox command set.

### Deploy on your tailnet

Set `TAILSCALE_ALLOWED_USERS` in `.env` to the comma-separated Tailscale logins allowed to use the dashboard. Keep the loopback defaults and leave the Demo and no-auth flags off. Start NodeHQ in one terminal, then configure Serve in a second terminal.

```sh
nodehq
```

```sh
tailscale serve --bg --https=8840 http://127.0.0.1:8840
```

Open the HTTPS address printed by Serve from a device on your tailnet. Serve forwards the browser’s Tailscale identity to NodeHQ. For programmatic access, set `NODEHQ_API_TOKEN` and send it to the HTTPS endpoint in an `Authorization: Bearer <token>` or `X-API-Token` header. Use a randomly generated ASCII token of at least 16 characters. Query-string tokens are rejected. Token clients can use the Serve endpoint without a Tailscale identity header. Browser mutations require an allowed Origin or same-origin Fetch Metadata.

## Configuration

The launcher reads environment variables and fills missing values from `.env`. Values such as `LOCAL_LLM_LABEL=Local AI` and single-line JSON objects can be written directly. [Example configuration](.env.example)

| Setting | Default | Purpose |
| --- | --- | --- |
| `NODEHQ_HOST`, `NODEHQ_PORT` | `127.0.0.1`, `8840` | Loopback upstream for Serve. |
| `NODEHQ_ALLOW_NON_LOOPBACK` | `0` | Leave off for the supported deployment. |
| `TAILSCALE_ALLOWED_USERS`, `NODEHQ_API_TOKEN` | empty | Browser login allowlist and optional API credential. |
| `NODEHQ_ALLOWED_ORIGINS` | same origin | Add comma-separated browser origins (scheme and host) to the dashboard’s own origin. |
| `NODEHQ_DEMO` (`DEMO`) | `0` | Force Demo for every request. |
| `NODEHQ_ALLOW_NO_AUTH` | `0` | Permit a direct loopback preview with `NODEHQ_DEMO=1`. |
| `NODEHQ_DB_PATH` | `data/nodehq.db` | SQLite store for rolling token counts. |
| `NODEHQ_AUDIT_LOG` | `audit.jsonl` alongside the token database (normally `data/audit.jsonl`) | Private JSON-lines audit file for screen and live terminal activity. Events include actor, peer and result. |
| `NODEHQ_ALIASES`, `NODEHQ_DEVICES_FILE` | empty, `devices.local.json` | JSON hostname-to-label overrides and the local device configuration. |
| `NODEHQ_ENABLE_DOCS` | `0` | Enable authenticated `/docs`, `/redoc` and `/openapi.json`. Interactive docs load their UI assets from jsDelivr under a route-specific CSP. |
| `NODEHQ_ENABLE_SCREEN_CONTROL` | `0` | Enable macOS snapshots and pointer input. |
| `FILE_BROWSER_ROOT` | `data/shared` | Dedicated folder for browsing, downloads and checksummed uploads. |
| `TERMINAL_MODE` | `sandbox` | Set to `tmux` for sessions on the NodeHQ host. |
| `LOCAL_LLM_URL`, `LOCAL_LLM_LABEL` | empty, `Local AI` | Enable and name the optional llama.cpp or Ollama panel. `LLAMA_SERVER_URL` is a fallback for the URL. |
| `LLAMA_MODEL_ALIAS` | empty | Friendly name for a model identified by a raw blob hash. |
| `CLOUD_INPUT_USD_PER_1M`, `CLOUD_OUTPUT_USD_PER_1M` | `3.0`, `15.0` | Prices for estimated savings per million observed prompt and completion tokens. |
| `WINDOWS_AGENT_HOSTNAME` | `Windows PC` | Windows telemetry display name. |
| `SCREEN_VNC_URL`, `SCREEN_VNC_LABEL` | empty, `macOS Screen Sharing (Tailscale)` | Screen-sharing link and display label. |
| `WOL_ALLOWLIST_JSON`, `WOL_DEVICES_JSON` | empty | JSON objects mapping device IDs to MAC addresses. |
| `BLENDER_RENDER_DIR`, `BLENDER_LOG_PATH`, `BLENDER_TOTAL_FRAMES` | empty, empty, `240` | Render frame directory, optional progress log and expected frame count. |
| `NODEHQ_TESTING` | unset | Reserved for pytest’s synthetic transport identities. |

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

### Devices and Wake-on-LAN

Edit the wizard’s `devices.local.json`, or copy `devices.local.example.json` for manual setup, to customize names, icons, and the primary device group. Add a LAN device under `lan_devices` with a stable `id`, exact hostname matches (case-insensitive), and its MAC address to allow Wake-on-LAN for that device. You can also supply a device-ID-to-MAC map in `WOL_ALLOWLIST_JSON` or `WOL_DEVICES_JSON`. The server loads these targets at startup. Clients request a wake by ID. The server looks up the destination in its own allowlist. Replace the example’s documentation-only address and placeholder MAC with the device’s actual LAN settings. Keep the local device file private. [Example device file](devices.local.example.json)

### Host and model telemetry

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

## Roadmap

1. An optional lightweight telemetry helper for live CPU, RAM, GPU, and disk readings from other Macs, Windows PCs, and Linux machines on your tailnet.
2. Real service controls and a live log viewer for Docker, systemd, and launchd.

## Privacy & Disclaimer

- **No telemetry or tracking:** NodeHQ runs locally on your own hardware and sends no analytics, usage telemetry, or personal data to the author or third parties.
- **Public demo:** The hosted read-only demo at [nodehq.apps.grok.bot](https://nodehq.apps.grok.bot) serves simulated sample data only, requires no login, and stores no user input (standard hosting access logs may still apply on the hosting provider).
- **Use at your own risk:** NodeHQ is open-source software provided "as is" under the [MIT License](LICENSE), without warranty of any kind. You are solely responsible for securing your own machines, Tailscale network, and access controls.
- **Not affiliated with Tailscale:** NodeHQ is an independent open-source project and is not affiliated with, sponsored by, or endorsed by Tailscale Inc.

## Project information

[Security and private reporting](SECURITY.md) · [Development and tests](CONTRIBUTING.md) · [Artwork provenance](ASSETS.md) · [MIT license](LICENSE)
