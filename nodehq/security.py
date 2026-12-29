from __future__ import annotations

import fnmatch
import hmac
import ipaddress
import os
import re
import stat
import sys
from collections.abc import Mapping
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection

from fastapi import HTTPException, WebSocket

from nodehq import winfiles
from nodehq.config import LOOPBACK_HOSTS, Settings
from nodehq.devices import devices_path

LOOPBACK_PEERS = {"127.0.0.1", "::1"}
DENIED_FILE_PATTERNS = ("*.pem", "*.key", "id_*", "*.db", "*.sqlite", "*.sqlite3",
                        "credentials", "credentials.json", "service-account*.json", "*.asc", "*.age",
                        "*.p12", "*.pfx", "*.jks", "*.keystore",
                        "secrets.*", "*.env", "authorized_keys", "*.ppk", "*.kdbx", "*.ovpn",
                        "*.gpg", "*.tfstate", "*.tfstate.backup", "kubeconfig", "wallet.dat",
                        "audit.jsonl", "devices.local.json") + tuple(
    f"*.{ext}-{suffix}" for ext in ("db", "sqlite", "sqlite3") for suffix in ("wal", "shm", "journal")
)


class PathTraversalError(ValueError):
    """Raised when a requested path escapes root or hits the secret/dotfile deny-list."""


def is_denied_path_segment(name: str) -> bool:
    """Block dotfiles/dotdirs and sensitive secret/database filenames."""
    if not name:
        return False
    if name.startswith("."):
        return True
    low = name.lower()
    return any(fnmatch.fnmatch(low, pat) for pat in DENIED_FILE_PATTERNS)


def check_device_config(target: Path, info: os.stat_result | None = None) -> None:
    """Protect config symlink targets and aliases, including Windows short names."""
    config = devices_path()
    try:
        actual, private = target.resolve(), config.resolve()
        # Also reserve a not-yet-created upload destination, including a
        # dangling config symlink and case variants on common Mac volumes.
        if (actual == private or (sys.platform == "darwin"
                                  and str(actual).casefold() == str(private).casefold())):
            raise PathTraversalError("Device configuration is private")
        if os.path.samestat(info if info is not None else target.stat(), config.stat()):
            raise PathTraversalError("Device configuration is private")
    except FileNotFoundError:
        return  # No existing identity to compare.
    except (OSError, RuntimeError) as exc:
        raise PathTraversalError("Cannot verify device configuration") from exc


def resolve_safe_path(root: Path, rel_path: str = "", *, packaged: bool = False) -> Path:
    """Validate relative components before joining them beneath the resolved root.

    Rejects null bytes, absolute paths, '..' escapes, symlinks escaping root,
    dotfiles/dotdirs, and secret/key/db files.
    """
    if "\x00" in rel_path:
        raise PathTraversalError("Null byte in path")

    cleaned = rel_path.strip()
    if cleaned.startswith(("/", "\\")) or PureWindowsPath(cleaned).drive:
        raise PathTraversalError("Absolute paths are not permitted")

    if cleaned:
        norm_parts = cleaned.replace("\\", "/").split("/")
        for part in norm_parts:
            if part in {"", "."}:
                continue
            if part == "..":
                raise PathTraversalError("Parent traversal is not permitted")
            if winfiles.reserved(part):
                raise PathTraversalError("Reserved path component")
            if is_denied_path_segment(part):
                raise PathTraversalError(f"Access to restricted file or dotfile '{part}' is denied")

    candidate = root.resolve()
    for part in Path(cleaned).parts:
        candidate /= part
        try:
            if winfiles.is_link(os.lstat(candidate)):
                raise PathTraversalError("Links and reparse points are restricted")
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise PathTraversalError("Cannot verify path component") from exc
    try:
        info = candidate.stat()
    except FileNotFoundError:
        return candidate
    if not stat.S_ISDIR(info.st_mode) and (
        not stat.S_ISREG(info.st_mode) or (not packaged and info.st_nlink != 1)
    ):
        raise PathTraversalError("Restricted file type or link count")
    if stat.S_ISREG(info.st_mode):
        check_device_config(candidate, info)
    return candidate


def _loopback_peer(host: str | None) -> bool:
    return host in LOOPBACK_PEERS or (host == "testclient" and os.getenv("NODEHQ_TESTING") == "1")


def _normalize_origin(origin: str) -> str | None:
    if not re.fullmatch(r"https?://(?:\[[0-9a-fA-F:]+\]|[a-zA-Z0-9.-]+)(?::[0-9]+)?", origin):
        return None
    try:
        parsed = urlsplit(origin)
        host = parsed.hostname
        if not host:
            return None
        port = parsed.port
        if ":" in host:
            host = f"[{host}]"
        default = 443 if parsed.scheme == "https" else 80
        return f"{parsed.scheme}://{host}" + (f":{port}" if port not in {None, default} else "")
    except ValueError:
        return None


def verify_host(conn: HTTPConnection, settings: Settings) -> str:
    headers = conn.headers
    if "tailscale-funnel-request" in headers:
        raise HTTPException(403, "Tailscale Funnel requests are not permitted")
    peer = conn.client.host if conn.client else None
    proxy = _loopback_peer(peer) and headers.getlist("x-forwarded-proto") == ["https"]
    scheme = "https" if proxy or conn.scope["scheme"] in {"https", "wss"} else "http"
    hosts = headers.getlist("host")
    origin = _normalize_origin(f"{scheme}://{hosts[0]}") if len(hosts) == 1 else None
    if origin:
        host = urlsplit(origin).hostname
        if settings.hosted_demo:
            return origin
        if settings.allow_no_auth:
            forwarded = any(key == "forwarded" or key.startswith(("tailscale-user-", "x-forwarded-"))
                            for key in map(str.lower, headers.keys()))
            if host not in LOOPBACK_HOSTS or not _loopback_peer(peer) or forwarded:
                raise HTTPException(403, "No-auth preview requires a direct loopback request")
            return origin
        if host.endswith(".ts.net"):
            if proxy:
                return origin
            raise HTTPException(403, "Serve requires an HTTPS loopback proxy")
        if (host in LOOPBACK_HOSTS or host == settings.host
                or origin in {_normalize_origin(o) for o in settings.allowed_origins}):
            return origin
    raise HTTPException(403, "Untrusted Host header")


def _has_valid_token(headers: Mapping[str, str], settings: Settings) -> bool:
    if not settings.api_token or not settings.api_token.isascii():
        return False
    scheme, _, bearer = headers.get("authorization", "").partition(" ")
    tokens = [headers.get("x-api-token", "")]
    if scheme.lower() == "bearer":
        tokens.append(bearer.strip())
    return any(t and t.isascii() and hmac.compare_digest(t, settings.api_token) for t in tokens)


def verify_tailscale_user(headers: Mapping[str, str], settings: Settings,
                          peer_host: str | None = None) -> tuple[bool, int, str]:
    if not _loopback_peer(peer_host):
        return False, 403, "Tailscale identity requires a loopback peer"
    if not settings.tailscale_allowed_users:
        if settings.allow_no_auth and not settings.api_token:
            return True, 200, "ok"
        if settings.api_token:
            return False, 401, "API token required"
        return False, 503, "No authentication credentials configured"
    login = next((v.strip().lower() for k, v in headers.items() if k.lower() == "tailscale-user-login"), "")
    if not login:
        return False, 401, "Missing Tailscale identity or API token"
    if login not in settings.tailscale_allowed_users:
        return False, 403, "Tailscale user not in allowlist"
    return True, 200, "ok"


def verify_request_access(conn: HTTPConnection, settings: Settings) -> str:
    if settings.hosted_demo:
        return "hosted-demo"
    peer = conn.client.host if conn.client else None
    if not _loopback_peer(peer):
        try:
            ipaddress.ip_address(peer)
        except ValueError:
            raise HTTPException(403, "Unknown transport peer") from None
        if settings.host in LOOPBACK_HOSTS or settings.allow_no_auth:
            raise HTTPException(403, "Loopback peer required")
    if "token" in conn.query_params:
        raise HTTPException(401, "Use a token header")
    if _has_valid_token(conn.headers, settings):
        return "token"
    ok, code, detail = verify_tailscale_user(conn.headers, settings, peer)
    if not ok:
        raise HTTPException(code, detail)
    return conn.headers.get("tailscale-user-login", "").strip().lower() or "no-auth"


def verify_mutating_origin(conn: HTTPConnection, settings: Settings, expected: str) -> None:
    origins = conn.headers.getlist("origin")
    if not origins:
        same_site = (conn.scope["type"] == "http"
                     and conn.headers.getlist("sec-fetch-site") == ["same-origin"])
        if not same_site and not _has_valid_token(conn.headers, settings):
            raise HTTPException(403, "Missing Origin header")
        return
    origin = _normalize_origin(origins[0]) if len(origins) == 1 else None
    allowed = {expected, *(_normalize_origin(o) for o in settings.allowed_origins)}
    if not origin or origin not in allowed:
        raise HTTPException(403, "Origin not allowed")


def verify_ws_access(websocket: WebSocket, settings: Settings) -> tuple[bool, int, str]:
    try:
        expected = verify_host(websocket, settings)
        websocket.state.actor = verify_request_access(websocket, settings)
        if settings.hosted_demo:
            origins = websocket.headers.getlist("origin")
            if origins and (len(origins) != 1 or _normalize_origin(origins[0]) is None):
                raise HTTPException(403, "Origin not allowed")
        else:
            verify_mutating_origin(websocket, settings, expected)
    except HTTPException as exc:
        return False, 4000 + exc.status_code, exc.detail
    return True, 1000, "ok"
