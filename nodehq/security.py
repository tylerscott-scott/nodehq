from __future__ import annotations

import asyncio
import fnmatch
from contextlib import contextmanager
from contextvars import ContextVar
import hmac
import ipaddress
import os
import re
import stat
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, NamedTuple
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Receive, Scope, Send

from fastapi import HTTPException, WebSocket

from nodehq import winfiles
from nodehq.audit import record
from nodehq.config import LOOPBACK_HOSTS, Settings, device_address
from nodehq.devices import devices_path

LOOPBACK_PEERS = {"127.0.0.1", "::1"}

# Exact reads only. New endpoints (including GETs) and sockets require admin by default.
VIEWER_READS = frozenset({
    "/", "/api/auth/me", "/api/meta", "/api/fleet", "/api/fleet/helpers", "/api/fleet/topology",
    "/api/services", "/api/telemetry/windows", "/api/local-ai", "/api/local-ai/models",
})


class Identity(NamedTuple):
    actor: str
    role: Literal["admin", "viewer", "demo"]


DENIED_FILE_PATTERNS = ("*.pem", "*.key", "id_*", "*.db", "*.sqlite", "*.sqlite3",
                        "credentials", "credentials.json", "service-account*.json", "*.asc", "*.age",
                        "*.p12", "*.pfx", "*.jks", "*.keystore",
                        "secrets.*", "*.env", "authorized_keys", "*.ppk", "*.kdbx", "*.ovpn",
                        "*.gpg", "*.tfstate", "*.tfstate.backup", "kubeconfig", "wallet.dat",
                        "audit.jsonl", "audit.jsonl.*", "devices.local.json") + tuple(
    f"*.{ext}-{suffix}" for ext in ("db", "sqlite", "sqlite3") for suffix in ("wal", "shm", "journal")
)


class PathTraversalError(ValueError):
    """Raised when a requested path escapes root or hits the secret/dotfile deny-list."""


class ConfigInspectionError(PathTraversalError):
    """The config identity is unknown, so only verified package bytes are safe."""



_listing_config: ContextVar[tuple[Path, os.stat_result | None] | None] = ContextVar(
    "listing_config", default=None)
_listing_resolved: ContextVar[dict[Path, Path] | None] = ContextVar(
    "listing_resolved", default=None)


def _config_identity() -> tuple[Path, os.stat_result | None]:
    config = devices_path()
    try:
        return config, config.stat()
    except (FileNotFoundError, NotADirectoryError):
        return config, None


@contextmanager
def cached_config_checks():
    """Reuse one configuration identity for every file in a directory listing."""
    token = _listing_config.set(_config_identity())
    resolved_token = _listing_resolved.set({})
    try:
        yield
    finally:
        _listing_resolved.reset(resolved_token)
        _listing_config.reset(token)


def config_identity_changed() -> bool:
    cached = _listing_config.get()
    if cached is None:
        return False
    config, info = _config_identity()
    if config != cached[0]:
        return True
    if (info is None) != (cached[1] is None):
        return True
    if info is not None and cached[1] is not None and not os.path.samestat(info, cached[1]):
        return True
    resolved = _listing_resolved.get()
    if resolved and config in resolved:
        try:
            return config.resolve() != resolved[config]
        except (OSError, RuntimeError):
            return True
    return False


def is_denied_path_segment(name: str) -> bool:
    """Block dotfiles/dotdirs and sensitive secret/database filenames."""
    if not name:
        return False
    if name.startswith(".") or winfiles.reserved(name):
        return True
    low = name.lower()
    return any(fnmatch.fnmatch(low, pat) for pat in DENIED_FILE_PATTERNS)


def check_device_config(target: Path, info: os.stat_result | None = None) -> None:
    """Protect config symlink targets and aliases, including Windows short names."""
    cached = _listing_config.get()
    config = cached[0] if cached is not None else devices_path()
    try:
        actual = target.resolve()
        resolved = _listing_resolved.get() if cached is not None else None
        if resolved is not None and config in resolved:
            private = resolved[config]
        else:
            private = config.resolve()
            if resolved is not None:
                resolved[config] = private
        # Also reserve a not-yet-created upload destination, including a
        # dangling config symlink and case variants on common Mac volumes.
        if (actual == private or (sys.platform == "darwin"
                                  and str(actual).casefold() == str(private).casefold())):
            raise PathTraversalError("Device configuration is private")
        config_info = cached[1] if cached is not None else config.stat()
        if config_info is None:
            return
        if os.path.samestat(config_info, info if info is not None else target.stat()):
            raise PathTraversalError("Device configuration is private")
    except (FileNotFoundError, NotADirectoryError):
        return  # No existing identity to compare.
    except (OSError, RuntimeError) as exc:
        raise ConfigInspectionError("Cannot verify device configuration") from exc


def check_upload_destination(root: Path, destination: Path) -> None:
    """Recheck the actual collision name immediately before exclusive publication."""
    if destination.parent != root or is_denied_path_segment(destination.name):
        raise PathTraversalError("Invalid upload destination")
    try:
        if destination.resolve().parent != root.resolve():
            raise PathTraversalError("Invalid upload destination")
    except (OSError, RuntimeError) as exc:
        raise PathTraversalError("Cannot verify upload destination") from exc
    check_device_config(destination)


def resolve_safe_path(root: Path, rel_path: str = "", *, packaged: bool = False) -> Path:
    """Validate relative components before joining them beneath the resolved root.

    Rejects null bytes, absolute paths, '..' escapes, symlinks escaping root,
    dotfiles/dotdirs, and secret/key/db files.
    """
    if "\x00" in rel_path:
        raise PathTraversalError("Null byte in path")

    cleaned = rel_path if winfiles.WINDOWS else rel_path.strip()
    if cleaned.startswith(("/", "\\")):
        raise PathTraversalError("Absolute paths are not permitted")

    if cleaned:
        norm_parts = cleaned.replace("\\", "/").split("/")
        for part in norm_parts:
            if part in {"", "."}:
                continue
            if part == "..":
                raise PathTraversalError("Parent traversal is not permitted")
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
    # Package files are checked on the opened handle, including RECORD fallback.
    if not packaged and stat.S_ISREG(info.st_mode):
        check_device_config(candidate, info)
    return candidate


def _loopback_peer(host: str | None) -> bool:
    if host == "testclient" and os.getenv("NODEHQ_TESTING") == "1":
        return True
    try:
        return bool(host) and device_address(host) in LOOPBACK_PEERS
    except ValueError:
        return False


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


def _forwarded(headers: Headers) -> bool:
    return any(key == "forwarded" or key.startswith(("tailscale-user-", "x-forwarded-"))
               for key in map(str.lower, headers.keys()))


async def _verify_device(conn: HTTPConnection, settings: Settings, peer: str | None, proxy: bool) -> None:
    if not settings.tailscale_allowed_devices:
        return
    # Serve replaces X-Forwarded-For with a single address. Never pick a
    # position in a forwarded chain or let a remote header replace the peer.
    if proxy:
        forwarded = conn.headers.getlist("x-forwarded-for")
        peer = forwarded[0].strip() if len(forwarded) == 1 else None
    elif _loopback_peer(peer) and _forwarded(conn.headers):
        # The Docker probe is direct. A partial or ambiguous Serve request
        # must never inherit the probe's listed loopback address.
        peer = None
    client_ip = None
    if peer:
        try:
            client_ip = device_address(peer)
        except ValueError:
            pass
    if client_ip in settings.tailscale_allowed_devices:
        return
    # Flush the denial before returning without blocking the ASGI event loop on file rotation.
    await asyncio.to_thread(record, conn, "auth.device", "denied", client_ip=client_ip)
    raise HTTPException(403, "Device not in allowlist")


async def verify_host(conn: HTTPConnection, settings: Settings) -> str:
    headers = conn.headers
    if "tailscale-funnel-request" in headers:
        raise HTTPException(403, "Tailscale Funnel requests are not permitted")
    peer = conn.client.host if conn.client else None
    proxy = _loopback_peer(peer) and headers.getlist("x-forwarded-proto") == ["https"]
    await _verify_device(conn, settings, peer, proxy)
    scheme = "https" if proxy or conn.scope["scheme"] in {"https", "wss"} else "http"
    hosts = headers.getlist("host")
    origin = _normalize_origin(f"{scheme}://{hosts[0]}") if len(hosts) == 1 else None
    if origin:
        host = urlsplit(origin).hostname
        if settings.hosted_demo:
            return origin
        if settings.allow_no_auth:
            if host not in LOOPBACK_HOSTS or not _loopback_peer(peer) or _forwarded(headers):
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


def _token_role(headers: Headers, settings: Settings) -> Literal["admin", "viewer"] | None:
    # Only an absent credential permits fallback to the Serve identity.
    tokens = headers.getlist("x-api-token")
    for authorization in headers.getlist("authorization"):
        scheme, _, bearer = authorization.partition(" ")
        if scheme.lower() != "bearer":
            raise HTTPException(401, "Expected Bearer authorization")
        tokens.append(bearer.strip())
    if not tokens:
        return None
    if len(tokens) == 1 and tokens[0] and tokens[0].isascii():
        token = tokens[0]
        if settings.api_token and hmac.compare_digest(token, settings.api_token):
            return "admin"
        if settings.viewer_token and hmac.compare_digest(token, settings.viewer_token):
            return "viewer"
    raise HTTPException(401, "Invalid API token")


def verify_tailscale_user(headers: Mapping[str, str], settings: Settings,
                          peer_host: str | None = None) -> tuple[bool, int, str]:
    if not _loopback_peer(peer_host):
        return False, 403, "Tailscale identity requires a loopback peer"
    if not settings.tailscale_allowed_users and not settings.tailscale_viewer_users:
        if settings.allow_no_auth and not (settings.api_token or settings.viewer_token):
            return True, 200, "ok"
        if settings.api_token or settings.viewer_token:
            return False, 401, "API token required"
        return False, 503, "No authentication credentials configured"
    login = next((v.strip().lower() for k, v in headers.items() if k.lower() == "tailscale-user-login"), "")
    if not login:
        return False, 401, "Missing Tailscale identity or API token"
    if login not in settings.tailscale_allowed_users and login not in settings.tailscale_viewer_users:
        return False, 403, "Tailscale user not in allowlist"
    return True, 200, "ok"


def _authenticate(conn: HTTPConnection, settings: Settings) -> Identity:
    if settings.hosted_demo:
        return Identity("hosted-demo", "demo")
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
    role = _token_role(conn.headers, settings)
    if role:
        return Identity("token", role)
    ok, code, detail = verify_tailscale_user(conn.headers, settings, peer)
    if not ok:
        raise HTTPException(code, detail)
    login = conn.headers.get("tailscale-user-login", "").strip().lower()
    if not login:
        return Identity("no-auth", "demo")
    return Identity(login, "admin" if login in settings.tailscale_allowed_users else "viewer")


def verify_request_access(conn: HTTPConnection, settings: Settings) -> None:
    identity = _authenticate(conn, settings)
    conn.state.actor = identity.actor
    conn.state.role = identity.role
    conn.state.read_only = settings.hosted_demo or identity.role == "viewer"
    if identity.role == "viewer" and not (
        conn.scope["type"] == "http" and conn.scope["method"] == "GET" and conn.scope["path"] in VIEWER_READS
    ):
        raise HTTPException(403, "View only access")


def verify_mutating_origin(conn: HTTPConnection, settings: Settings, expected: str) -> None:
    origins = conn.headers.getlist("origin")
    if not origins:
        same_site = (conn.scope["type"] == "http"
                     and conn.headers.getlist("sec-fetch-site") == ["same-origin"])
        if not same_site and _token_role(conn.headers, settings) != "admin":
            raise HTTPException(403, "Missing Origin header")
        return
    origin = _normalize_origin(origins[0]) if len(origins) == 1 else None
    allowed = {expected, *(_normalize_origin(o) for o in settings.allowed_origins)}
    if not origin or origin not in allowed:
        raise HTTPException(403, "Origin not allowed")


async def verify_ws_access(websocket: WebSocket, settings: Settings) -> tuple[bool, int, str]:
    try:
        expected = await verify_host(websocket, settings)
        verify_request_access(websocket, settings)
        if settings.hosted_demo:
            origins = websocket.headers.getlist("origin")
            if origins and (len(origins) != 1 or _normalize_origin(origins[0]) is None):
                raise HTTPException(403, "Origin not allowed")
        else:
            verify_mutating_origin(websocket, settings, expected)
    except HTTPException as exc:
        return False, 4000 + exc.status_code, exc.detail
    return True, 1000, "ok"


class WebSocketAccess:
    """Authorize every handshake before routing, parameter validation or acceptance."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            socket = WebSocket(scope, receive, send)
            ok, code, reason = await verify_ws_access(socket, self.settings)
            if not ok:
                await socket.close(code=code, reason=reason)
                return
        await self.app(scope, receive, send)
