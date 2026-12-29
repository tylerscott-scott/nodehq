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

## Roadmap (Coming in v1.2)

1. An optional lightweight telemetry helper for live CPU, RAM, GPU, and disk readings from other Macs, Windows PCs, and Linux machines on your tailnet.
2. Real service controls and a live log viewer for Docker, systemd, and launchd.
3. Offline, render, and disk push alerts (Add-to-Home-Screen phone PWA is already shipped in v1.0).

## Privacy & Disclaimer

- **No telemetry or tracking:** NodeHQ runs locally on your own hardware and sends no analytics, usage telemetry, or personal data to the author or third parties.
- **Public demo:** The hosted read-only demo at [nodehq.apps.grok.bot](https://nodehq.apps.grok.bot) serves simulated sample data only, requires no login, and stores no user input (standard hosting access logs may still apply on the hosting provider).
- **Use at your own risk:** NodeHQ is open-source software provided "as is" under the [MIT License](LICENSE), without warranty of any kind. You are solely responsible for securing your own machines, Tailscale network, and access controls.
- **Not affiliated with Tailscale:** NodeHQ is an independent open-source project and is not affiliated with, sponsored by, or endorsed by Tailscale Inc.

## Project information

[Security and private reporting](SECURITY.md) · [Development and tests](CONTRIBUTING.md) · [Artwork provenance](ASSETS.md) · [MIT license](LICENSE)
