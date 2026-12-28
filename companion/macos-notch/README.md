# NodeHQ Notch HUD (`nodehq-notch`)

An optional, native macOS notch companion for NodeHQ built in pure Swift (SwiftUI + AppKit + Darwin).

- **Zero third-party dependencies** — compiles cleanly with Swift Package Manager using only Foundation, AppKit, SwiftUI, and Darwin.
- **Zero macOS permissions required** — no Accessibility, Screen Recording, or Full Disk Access prompts.
- **Strictly read-only** — polls NodeHQ `GET` endpoints, optional local LLM runtime stats (`llama-server` / Ollama), and native Darwin memory/swap counters.
- **Works with or without a notch** — adapts automatically to MacBook hardware notches (`safeAreaInsets.top` / `auxiliaryTopLeftArea` / `auxiliaryTopRightArea`) and renders a clean top-center glass pill on Mac Studio and external displays.
- **Apple Glacier Liquid Glass UI** — light frosted glacier-glass surface with accessible fallbacks for **Reduce Transparency** and **Reduce Motion**.

## Prerequisites

- macOS 14 (Sonoma) or newer
- Xcode Command Line Tools or Xcode with Swift 6 (`swift --version`)
- Optional: a running NodeHQ instance (default `http://127.0.0.1:8840`) and/or local `llama-server` / Ollama runtime (default `http://127.0.0.1:11435`)

## Build

From `companion/macos-notch/`:

```sh
swift build -c release
```

The release binary is written to `.build/release/nodehq-notch`.

## Run

Launch the floating notch HUD:

```sh
swift run nodehq-notch
```

Or run the release binary directly:

```sh
.build/release/nodehq-notch
```

Hover over or click the top-center pill to expand Fleet Pulse, Local LLM Runtime, Unified Memory, and quick actions (**Open NodeHQ**, **Refresh**, **Settings**, **Quit**). Click the pin icon in the expanded header to keep the panel open.

## CLI Smoke Flags

Check the installed version:

```sh
swift run nodehq-notch --version
# nodehq-notch 1.1.0
```

Run a single non-interactive telemetry snapshot as JSON (exits `0` even if servers are offline or return `401`/`403`):

```sh
swift run nodehq-notch --check
# alias:
swift run nodehq-notch --dry-run
```

## Configuration

Settings edited in the HUD **Settings** popover are saved in `UserDefaults`. Environment variables always take precedence when set: while a variable is set, the matching Settings field is disabled and saving Settings leaves that value unchanged.

| Variable | Default | Purpose |
| --- | --- | --- |
| `NODEHQ_URL` | `http://127.0.0.1:8840` | NodeHQ base URL (e.g. `http://127.0.0.1:8840` or `https://mac-studio.tailnet.ts.net`) |
| `NODEHQ_LLM_URL` | `http://127.0.0.1:11435` | Local `llama-server` or Ollama base URL |
| `NODEHQ_API_TOKEN` | *(unset)* | Optional Bearer token sent as `Authorization: Bearer <token>` to NodeHQ; kept in memory only, never persisted or logged. Bound to the NodeHQ origin (scheme, host, port) used at launch: if Settings changes the NodeHQ URL to a different origin, the token is not sent there |
| `NODEHQ_POLL_INTERVAL` | `3` | Telemetry poll interval in seconds (`1`–`60`) |
| `LLAMA_MODEL_ALIAS` | *(unset)* | Optional friendly model label when `llama-server` loads a raw `sha256-...` blob |

Direct requests to `http://127.0.0.1:8840` can return `401` for `/api/meta`, `/api/fleet`, and `/api/local-ai` when NodeHQ requires a Tailscale identity. `/api/health` stays public, and the HUD shows an **Auth needed** state instead of crashing. To load fleet and NodeHQ local-AI stats, either set `NODEHQ_API_TOKEN`, or point `NODEHQ_URL` at the Tailscale Serve URL for NodeHQ so Serve can attach the tailnet identity. Do not put the token in the repo.

Example with token and the HTTPS Tailscale Serve URL:

```sh
NODEHQ_URL="https://mac-studio.tailnet.ts.net" \
NODEHQ_API_TOKEN="your-api-token" \
.build/release/nodehq-notch --check
```

Do not send `NODEHQ_API_TOKEN` over plain `http://` to a non-local host: the Bearer token would travel unencrypted. Use an `https://` URL such as the Tailscale Serve URL, or `http://127.0.0.1:8840` on the same Mac. Settings shows a warning when a token is configured and the NodeHQ URL is non-local plain HTTP. URLs that include `user:pass@`, a query, or a fragment are stored and displayed without those parts.

## Optional Installation

### Install CLI binary to `/usr/local/bin`

```sh
swift build -c release
install -m 755 .build/release/nodehq-notch /usr/local/bin/nodehq-notch
```

### Wrap as a minimal app bundle in `~/Applications`

```sh
swift build -c release
APP="$HOME/Applications/NodeHQ Notch.app"
mkdir -p "$APP/Contents/MacOS"
cp .build/release/nodehq-notch "$APP/Contents/MacOS/nodehq-notch"
cat > "$APP/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleExecutable</key><string>nodehq-notch</string>
  <key>CFBundleIdentifier</key><string>dev.nodehq.notch</string>
  <key>CFBundleName</key><string>NodeHQ Notch</string>
  <key>CFBundleShortVersionString</key><string>1.1.0</string>
  <key>LSUIElement</key><true/>
</dict>
</plist>
EOF
open "$APP"
```

## Testing

```sh
swift test
```

## Privacy & Read-Only Guarantees

- **Read-only HTTP**: Only issues `GET` requests (`/api/health`, `/api/meta`, `/api/fleet`, `/api/local-ai`, plus local LLM `/health`, `/props`, `/slots`, `/metrics`, `/v1/models`, and Ollama `/api/ps`). Never mutates NodeHQ state, files, services, or models.
- **No token persistence or logging**: `NODEHQ_API_TOKEN` is read solely from the process environment, never saved to `UserDefaults`, and never printed in `--check` output.
- **Token bound to one origin**: the token is sent only to the NodeHQ origin active at launch, and redirects to a different origin are not followed.
- **Response size cap**: each HTTP response body is limited to 2 MiB.
- **Native Darwin memory stats**: Reads unified RAM and swap directly via `host_statistics64` and `sysctlbyname` without spawning external commands (`vm_stat`, `sysctl`, etc.).
- **No external telemetry**: Connects only to your configured `NODEHQ_URL` and `NODEHQ_LLM_URL`.
