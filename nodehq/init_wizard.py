"""Interactive first-run configuration. All discovery is read-only."""

import http.client
import json
import os
from pathlib import Path
import shlex
import tempfile

from nodehq.config import llm_endpoint
from nodehq.services.tailscale import MAC_APP_CLI, read_status, tailscale_cli


def detect_llm() -> str:
    for port in (11434, 11435, 8080):
        for path, key in (("/api/tags", "models"), ("/v1/models", "data")):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.25)
            try:
                conn.request("GET", path)
                response = conn.getresponse()
                if response.status == 200:
                    payload = json.loads(response.read(131072))
                    if isinstance(payload, dict) and isinstance(payload.get(key), list):
                        return f"http://127.0.0.1:{port}"
            except (OSError, ValueError, http.client.HTTPException):
                pass
            finally:
                conn.close()
    return ""


def starter_devices(status: dict | None) -> dict:
    if not status:
        # Example aliases are inert until a matching device joins.
        return {"aliases": {"build-node": "Build Server"}, "icons": {"build-node": "linux"},
                "primary": ["build-node"], "lan_devices": []}
    aliases = {}
    for peer in [status["Self"], *(status.get("Peer") or {}).values()]:
        if isinstance(peer, dict):
            hostname = peer.get("HostName") or peer.get("DNSName", "").rstrip(".")
            if hostname:
                aliases[hostname] = hostname
    return {"aliases": aliases, "icons": {}, "primary": [], "lan_devices": []}


def dotenv_line(key: str, value: str) -> str:
    # The launcher removes exactly one pair of outer quotes. Interior quotes,
    # backslashes, dollar signs and spaces are literal.
    if len(("x" + value + "x").splitlines()) != 1 or "\0" in value:
        raise ValueError(f"{key} must be a single line")
    return f'{key}="{value}"\n'


def write_private(path: Path, content: str, replace: bool) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content)
            f.flush()
            os.fchmod(f.fileno(), 0o600)
            if replace:
                os.replace(tmp, path)
            else:
                os.link(tmp, path)  # Create exclusively, even if another init raced us.
        finally:
            tmp.unlink(missing_ok=True)


def initialize(directory: Path, non_interactive: bool, force: bool) -> None:
    directory = directory.expanduser().resolve()
    env = directory / ".env"
    devices = directory / "devices.local.json"
    for path in (env, devices):
        if path.is_dir():
            raise ValueError(f"Expected a configuration file at {path}, found a directory.")
    overwrite_env = force
    if not force and os.path.lexists(env):
        if non_interactive or input(f"Replace {env}? [y/N] ").strip().lower() not in {"y", "yes"}:
            raise ValueError(f"{env} already exists. Use --force to replace it.")
        overwrite_env = True

    def ask(label: str, default: str) -> str:
        if non_interactive:
            return default
        return input(f"{label} [{default}]: ").strip() or default

    status = read_status()
    login = ""
    if status:
        host = status["Self"]
        login = ((status.get("User") or {}).get(str(host.get("UserID"))) or {}).get("LoginName") or ""
        print(f"Found {host.get('HostName') or 'this host'} and {len(status.get('Peer') or {})} peers.")
    else:
        print("Tailscale is unavailable on this host.")

    demo = False
    if not status or not login:
        answer = ask("Use the local demo preview? (yes/no)", "yes").lower()
        if answer not in {"yes", "y", "no", "n"}:
            raise ValueError("Choose yes or no for demo preview.")
        demo = answer in {"yes", "y"}
    port = int(ask("Host port", "8840"))
    if not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535.")
    users = "" if demo else ask("Allowed Tailscale logins, separated by commas", login)
    if not demo and not any(user.strip() for user in users.split(",")):
        raise ValueError("Live setup needs at least one allowed Tailscale login.")
    endpoint = "" if demo else ask("Local AI URL (enter - to disable)", detect_llm())
    if endpoint == "-":
        endpoint = ""
    llm_endpoint(endpoint)
    shared = str(Path(ask("Shared files folder", "data/shared")).expanduser())
    values = {"NODEHQ_HOST": "127.0.0.1", "NODEHQ_PORT": str(port), "NODEHQ_DEMO": str(int(demo)),
              "NODEHQ_ALLOW_NO_AUTH": str(int(demo)), "TAILSCALE_ALLOWED_USERS": users,
              "LOCAL_LLM_URL": endpoint, "FILE_BROWSER_ROOT": shared}
    content = "".join(dotenv_line(key, val) for key, val in values.items())
    directory.mkdir(parents=True, exist_ok=True)
    if not demo:
        (directory / shared).mkdir(parents=True, exist_ok=True)
    if force or not os.path.lexists(devices):
        write_private(devices, json.dumps(starter_devices(status), indent=2) + "\n", force)
    else:
        print(f"Keeping {devices}")
    write_private(env, content, overwrite_env)

    print(f"Configuration saved in {directory}.")
    if directory != Path.cwd():
        print("cd " + shlex.quote(str(directory)))
    print("NODEHQ_DEMO=1 NODEHQ_ALLOW_NO_AUTH=1 nodehq" if demo else "nodehq")
    if demo:
        print(f"Open http://127.0.0.1:{port}/")
        print("After configuring live mode, share it on your tailnet with:")
    else:
        print(f"On this computer, http://127.0.0.1:{port}/ shows setup instructions until Serve is running.")
        print("In another terminal, run:")
    cli = MAC_APP_CLI if tailscale_cli() == MAC_APP_CLI else "tailscale"
    print(f"{cli} serve --bg --https={port} http://127.0.0.1:{port}")
    if not demo:
        print(f"Then open the HTTPS Serve address, including port {port}, for example https://<machine>.<tailnet>.ts.net:{port}/")
