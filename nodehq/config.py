from __future__ import annotations

import hmac
import ipaddress
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from nodehq.devices import load_wol_allowlist

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def enabled(*names: str) -> bool:
    value = next((os.environ[name] for name in names if name in os.environ), "")
    return value.strip().lower() in {"1", "yes", "true"}


def validate_bind(host: str, allow_no_auth: bool, allow_non_loopback: bool, hosted_demo: bool = False) -> None:
    if hosted_demo:
        return
    if host not in LOOPBACK_HOSTS and (allow_no_auth or not allow_non_loopback):
        raise ValueError("Refusing non-loopback bind. Use loopback for no-auth mode. "
                         "Authenticated non-loopback binds require NODEHQ_ALLOW_NON_LOOPBACK=1.")


def _listen_port(hosted_demo: bool) -> int:
    if hosted_demo and os.environ.get("PORT", "").strip():
        return numeric_env("PORT", 8840, 1, 65535)
    return numeric_env("NODEHQ_PORT", 8840, 1, 65535)


def numeric_env(name: str, default: int | float, minimum: int, maximum: int | None = None):
    raw = os.getenv(name, "").strip()
    try:
        value = type(default)(raw) if raw else default
        if not math.isfinite(value) or value < minimum or (maximum is not None and value > maximum):
            raise ValueError
    except (ValueError, OverflowError):
        raise ValueError(f"Invalid {name}. Expected {type(default).__name__} >= {minimum}"
                         + (f" and <= {maximum}." if maximum is not None else ".")) from None
    return value


def llm_endpoint(url: str) -> str:
    """Validate the configured HTTP base and return its public host:port label."""
    if not url:
        return ""
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or any(c.isspace() for c in url)):
            raise ValueError
        host = parsed.hostname
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    except ValueError:
        raise ValueError("Invalid LOCAL_LLM_URL. Expected an HTTP or HTTPS endpoint.") from None


def load_dotenv_file(dotenv_path: Path | None = None) -> set[str] | None:
    """Load .env. Returns the variable names set before the file was read, or None if skipped."""
    if dotenv_path is None and os.getenv("NODEHQ_TESTING") == "1":
        return None
    path = dotenv_path or (Path.cwd() / ".env")
    if not path.is_file():
        return None
    preexisting = set(os.environ)
    try:
        for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export") and line[6:7].isspace():
                line = line[6:].lstrip()
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            # Keep hashes and interior quotes written by the setup wizard literal.
            quoted = re.fullmatch(r"""(['"])(.*?)\1(?:\s+#.*)?""", val)
            if quoted:
                val = quoted[2]
            else:
                # Drop an unquoted inline comment (" #" or a leading "#").
                if val.startswith("#"):
                    val = ""
                else:
                    for i in range(1, len(val)):
                        if val[i] == "#" and val[i - 1].isspace():
                            val = val[:i]
                            break
                val = val.strip()
            if key and key not in os.environ:
                os.environ[key] = val
    except OSError:
        return preexisting
    return preexisting


def demo_enabled(preexisting: set[str] | None) -> bool:
    """NODEHQ_DEMO, or its short alias DEMO.

    A DEMO value passed on the command line wins over NODEHQ_DEMO that only came
    from .env (where the generated default is NODEHQ_DEMO=0). An explicit
    NODEHQ_DEMO in the process environment still wins.
    """
    if (preexisting is not None and "DEMO" in preexisting and "NODEHQ_DEMO" not in preexisting
            and "NODEHQ_DEMO" in os.environ):
        return enabled("DEMO")
    return enabled("NODEHQ_DEMO", "DEMO")


def device_address(value: str) -> str:
    """Use one exact representation for both configured and observed addresses."""
    address = ipaddress.ip_address(value)
    if isinstance(address, ipaddress.IPv6Address):
        if address.scope_id is not None:
            raise ValueError("Scoped device address")
        address = address.ipv4_mapped or address
    return str(address)


def _device_addresses(entries: tuple[str, ...]) -> tuple[str, ...]:
    # TAILSCALE_ALLOWED_DEVICES pattern credited to IgorLipo/nodehq (MIT).
    addresses = []
    for position, entry in enumerate(entries, 1):
        try:
            address = device_address(entry.strip())
        except ValueError:
            raise ValueError(
                f"Invalid TAILSCALE_ALLOWED_DEVICES entry {position}. Expected a single IPv4 or IPv6 address."
            ) from None
        addresses.append(address)
    return tuple(dict.fromkeys(addresses))


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    tailscale_allowed_users: tuple[str, ...]
    api_token: str = field(repr=False)
    demo_mode: bool
    llama_server_url: str
    file_browser_root: Path
    terminal_mode: str
    screen_vnc_url: str
    screen_vnc_label: str
    allowed_origins: tuple[str, ...]
    fleet_db_path: Path = Path("data/nodehq.db")
    cloud_input_usd_per_1m: float = 3.0
    cloud_output_usd_per_1m: float = 15.0
    windows_agent_hostname: str = "Windows PC"
    local_llm_label: str = "Local AI"
    local_llm_configured: bool = False
    allow_no_auth: bool = False
    screen_control_enabled: bool = False
    allow_non_loopback: bool = False
    hosted_demo: bool = False
    blender_render_dir: Path | None = None
    blender_log_path: Path | None = None
    blender_total_frames: int = 240
    wol_allowlist: tuple[tuple[str, str], ...] = ()
    audit_log: Path | None = None
    job_stall_seconds: int = 600
    tailscale_allowed_devices: tuple[str, ...] = ()
    tailscale_viewer_users: tuple[str, ...] = ()
    viewer_token: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if self.allow_no_auth and not self.demo_mode:
            raise ValueError("NODEHQ_ALLOW_NO_AUTH requires NODEHQ_DEMO=1")
        if self.hosted_demo and not self.demo_mode:
            raise ValueError("Hosted demo requires NODEHQ_DEMO=1")
        for name in ("api_token", "viewer_token"):
            raw = getattr(self, name)
            if raw and (not raw.isascii() or len(raw.strip()) < 16):
                raise ValueError(f"NODEHQ_{name.upper()} must contain at least 16 ASCII characters")
            object.__setattr__(self, name, raw.strip())
        if self.viewer_token and hmac.compare_digest(self.api_token, self.viewer_token):
            raise ValueError("NODEHQ_VIEWER_TOKEN must differ from NODEHQ_API_TOKEN")
        for name in ("tailscale_allowed_users", "tailscale_viewer_users"):
            users = tuple(u.strip().lower() for u in getattr(self, name) if u.strip())
            object.__setattr__(self, name, users)
        object.__setattr__(self, "tailscale_allowed_devices", _device_addresses(self.tailscale_allowed_devices))


def load_settings(dotenv_path: Path | None = None) -> Settings:
    preexisting = load_dotenv_file(dotenv_path)

    demo_mode = demo_enabled(preexisting)
    hosted_demo = demo_mode and (enabled("NODEHQ_HOSTED_DEMO") or bool(os.environ.get("PORT", "").strip()))
    if hosted_demo:
        host = os.environ.get("NODEHQ_HOST", "").strip() or "0.0.0.0"
        allow_non_loopback = True
        allow_no_auth = False
    else:
        host = os.environ.get("NODEHQ_HOST", "127.0.0.1").strip() or "127.0.0.1"
        allow_non_loopback = enabled("NODEHQ_ALLOW_NON_LOOPBACK")
        allow_no_auth = enabled("NODEHQ_ALLOW_NO_AUTH")
    validate_bind(host, allow_no_auth, allow_non_loopback, hosted_demo=hosted_demo)

    if allow_no_auth and not demo_mode:
        raise ValueError("NODEHQ_ALLOW_NO_AUTH requires NODEHQ_DEMO=1")
    default_root = (Path.cwd() / "data" / "shared").resolve()
    root_path = Path(os.getenv("FILE_BROWSER_ROOT", "").strip() or default_root).resolve()
    if not demo_mode and root_path == default_root:
        root_path.mkdir(parents=True, exist_ok=True)

    raw_db = os.environ.get("NODEHQ_DB_PATH", "data/nodehq.db").strip() or "data/nodehq.db"
    db_path = Path(raw_db) if raw_db == ":memory:" else Path(raw_db).resolve()

    devices_raw = os.getenv("TAILSCALE_ALLOWED_DEVICES", "").strip()

    origins_raw = os.environ.get("NODEHQ_ALLOWED_ORIGINS", "").strip()
    allowed_origins = tuple(o.strip() for o in origins_raw.split(",") if o.strip())

    blender_dir_raw = os.environ.get("BLENDER_RENDER_DIR", "").strip()
    blender_log_raw = os.environ.get("BLENDER_LOG_PATH", "").strip()

    llm_url = (os.getenv("LOCAL_LLM_URL", "").strip() or os.getenv("LLAMA_SERVER_URL", "").strip()).rstrip("/")
    llm_endpoint(llm_url)
    return Settings(
        host=host,
        port=_listen_port(hosted_demo),
        tailscale_allowed_users=tuple(os.getenv("TAILSCALE_ALLOWED_USERS", "").split(",")),
        tailscale_viewer_users=tuple(os.getenv("TAILSCALE_VIEWER_USERS", "").split(",")),
        tailscale_allowed_devices=tuple(devices_raw.split(",")) if devices_raw else (),
        api_token=os.environ.get("NODEHQ_API_TOKEN", ""),
        viewer_token=os.getenv("NODEHQ_VIEWER_TOKEN", ""),
        demo_mode=demo_mode,
        llama_server_url=llm_url,
        file_browser_root=root_path,
        terminal_mode="sandbox" if hosted_demo else os.environ.get("TERMINAL_MODE", "sandbox").strip().lower(),
        screen_vnc_url=os.environ.get("SCREEN_VNC_URL", "").strip(),
        screen_vnc_label=os.environ.get("SCREEN_VNC_LABEL", "macOS Screen Sharing (Tailscale)").strip(),
        allowed_origins=allowed_origins,
        fleet_db_path=db_path,
        cloud_input_usd_per_1m=numeric_env("CLOUD_INPUT_USD_PER_1M", 3.0, 0),
        cloud_output_usd_per_1m=numeric_env("CLOUD_OUTPUT_USD_PER_1M", 15.0, 0),
        windows_agent_hostname=os.environ.get("WINDOWS_AGENT_HOSTNAME", "Windows PC").strip() or "Windows PC",
        allow_no_auth=allow_no_auth,
        screen_control_enabled=enabled("NODEHQ_ENABLE_SCREEN_CONTROL") and not allow_no_auth and not hosted_demo,
        audit_log=Path(os.environ["NODEHQ_AUDIT_LOG"]) if os.getenv("NODEHQ_AUDIT_LOG") else None,
        allow_non_loopback=allow_non_loopback,
        hosted_demo=hosted_demo,
        blender_render_dir=Path(blender_dir_raw).resolve() if blender_dir_raw else None,
        blender_log_path=Path(blender_log_raw).resolve() if blender_log_raw else None,
        blender_total_frames=numeric_env("BLENDER_TOTAL_FRAMES", 240, 1),
        job_stall_seconds=numeric_env("NODEHQ_JOB_STALL_SECONDS", 600, 1),
        wol_allowlist=() if hosted_demo else tuple(load_wol_allowlist().items()),
        local_llm_label=os.environ.get("LOCAL_LLM_LABEL", "").strip() or "Local AI",
        local_llm_configured=bool(llm_url),
    )
