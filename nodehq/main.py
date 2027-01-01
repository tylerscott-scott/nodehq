from __future__ import annotations

import asyncio
import html
import os
import json
import logging
import secrets
import socket
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import ExitStack, asynccontextmanager, contextmanager, suppress
from urllib.parse import quote
from pathlib import Path
from typing import Annotated, Any, BinaryIO

from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr
from starlette.background import BackgroundTask
from starlette.convertors import PathConvertor, register_url_convertor
from starlette.requests import HTTPConnection
from starlette.staticfiles import NotModifiedResponse, StaticFiles
from starlette.types import Receive, Scope, Send

from nodehq import __version__, viewer
from nodehq.audit import configure_audit, record
from nodehq.config import Settings, enabled, load_settings, validate_bind
from nodehq.helper.updates import collect_updates
from nodehq.security import (
    PathTraversalError, WebSocketAccess, is_denied_path_segment, verify_host, verify_mutating_origin,
    verify_request_access,
)
from nodehq.services import updates
from nodehq.services.activity import Activity, ActivityHandler, LIMIT
from nodehq.services.ai_fleet import Collector, LlamaCollector, Machine, demo_machines
from nodehq.services.alerts import AlertConfig, Alerts
from nodehq.services.clipboard import ClipNotFound, Kind
from nodehq.services.files import list_directory, open_asset, open_shared_file, preview_file
from nodehq.services.device_settings import (
    DeviceSettingsConflictError,
    DeviceSettingsValidationError,
    get_device_settings,
    save_device_settings,
)
from nodehq.services.fleet import get_fleet_status
from nodehq.services.local_ai import LocalAITelemetryService
from nodehq.services.metrics_history import MAX_SPARK_POINTS, MetricsHistory, WINDOWS, valid_id
from nodehq.services.remote_helper import HelperStats
from nodehq.services.screen import capture_live_screen, get_screen_info, render_demo_snapshot_png
from nodehq.services.telemetry import HostReadings, demo_hardware, collect_host_stats
from nodehq.services.terminal import LivePane, TerminalManager, TmuxListingError
from nodehq.services.transfers import TransferError, TransferStore
from nodehq.services.token_store import TokenUsageStore
from nodehq.services.v2_hub import ScreenRateLimitError, SpeedtestBusyError, SpeedtestUnavailableError, NodeHQV2Manager
from nodehq.services.v2_services import NodeHQError, UnknownDeviceError
from nodehq.services.windows_telemetry import DEFAULT_HOSTNAME, get_windows_telemetry

STATIC_DIR = Path(__file__).resolve().parent / "static"
CLIPBOARD_SWEEP_SECONDS = 60
TRANSFER_SWEEP_SECONDS = 3600
SETTINGS_MAX_BYTES = 256 * 1024
TERMINAL_MAX_BYTES = 16 * 1024
TERMINAL_MESSAGES_PER_SECOND = 30
DOCS_PAGES = {"/docs", "/docs/oauth2-redirect", "/redoc"}
PUBLIC_READS = {"/", "/api/health", "/favicon.ico", "/og.jpg"}


class SessionNameConvertor(PathConvertor):
    # Route decoded line breaks to the same strict name validation as other input.
    regex = r"[\s\S]*"


register_url_convertor("nodehq_session", SessionNameConvertor())


class ClipboardPush(BaseModel):
    text: StrictStr | None = None
    body: StrictStr | None = None
    kind: Kind | None = None
    ttl_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False, strict=True)
    sensitive: StrictBool = False
    source_device: StrictStr = "Browser"


class ClipboardEdit(BaseModel):
    body: StrictStr
    kind: Kind | None = None


class UploadInit(BaseModel):
    filename: StrictStr
    total_size: StrictInt
    chunk_size: StrictInt = 1024 * 1024


class UploadComplete(BaseModel):
    upload_id: StrictStr
    sha256: StrictStr


class TransferInit(BaseModel):
    name: StrictStr
    size: StrictInt
    sha256: StrictStr | None = None


class TransferComplete(BaseModel):
    sha256: StrictStr


class TerminalKey(BaseModel):
    session: StrictStr
    key: StrictStr
    session_id: StrictStr | None = None
    generation: StrictStr | None = None
    pane_id: StrictStr | None = None


def _parse_range(header: str, size: int) -> tuple[int, int] | None:
    """Parse one RFC 9110 byte range. None means unsatisfiable or unsupported."""
    unit, _, spec = header.strip().partition("=")
    if unit.strip().lower() != "bytes" or "," in spec or "-" not in spec or size <= 0:
        return None
    first, _, last = spec.strip().partition("-")
    first, last = first.strip(), last.strip()
    if not first and not last:
        return None
    if any(len(part) > 20 or not part.isascii() or not part.isdecimal()
           for part in (first, last) if part):
        return None
    if not first:
        if int(last) == 0:
            return None
        length = min(int(last), size)
        return size - length, size - 1
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start >= size or end < start:
        return None
    return start, end


def _asset_ranges(header: str, size: int) -> list[tuple[int, int]]:
    """Bound work and merge overlaps so a response reads at most the asset size."""
    unit, _, value = header.partition("=")
    if unit.strip().lower() != "bytes" or value.count(",") >= 100:
        return []
    spans = sorted(span for part in value.split(",")
                   if (span := _parse_range("bytes=" + part, size)) is not None)
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


class _AssetStream(StreamingResponse):
    """Own the verified descriptor throughout ASGI delivery, including cancellation."""

    def __init__(self, handle: BinaryIO, spans: list[tuple[int, int]], size: int,
                 headers: dict[str, str], status: int) -> None:
        self.handle = handle
        prefixes: list[bytes] = []
        closing = b""
        if len(spans) > 1:
            boundary = secrets.token_hex(16)
            closing = f"--{boundary}--\r\n".encode("ascii")
            length = len(closing)
            for start, end in spans:
                prefix = (f"--{boundary}\r\nContent-Type: {headers['content-type']}\r\n"
                          f"Content-Range: bytes {start}-{end}/{size}\r\n\r\n").encode("ascii")
                prefixes.append(prefix)
                length += len(prefix) + (end - start + 1) + 2
            headers["content-length"] = str(length)
            headers["content-type"] = f"multipart/byteranges; boundary={boundary}"

        def chunks() -> Iterator[bytes]:
            for index, (start, end) in enumerate(spans):
                if prefixes:
                    yield prefixes[index]
                handle.seek(start)
                remaining = end - start + 1
                while remaining:
                    data = handle.read(min(remaining, 65536))
                    if not data:
                        return
                    remaining -= len(data)
                    yield data
                if prefixes:
                    yield b"\r\n"
            if prefixes:
                yield closing

        super().__init__(chunks(), status_code=status, headers=headers)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        with self.handle:
            await super().__call__(scope, receive, send)


SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; "
        "base-uri 'self'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}

# FastAPI's interactive docs load their versioned UI bundles from jsDelivr.
DOCS_CSP = ("default-src 'self'; script-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
            "style-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; worker-src 'self' blob:; "
            "img-src 'self' data: https://fastapi.tiangolo.com; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'")



def _direct_loopback_live_browser(request: Request, cfg: Settings) -> bool:
    """True for a local browser opening the live dashboard on loopback.

    Tailscale Serve reaches the same loopback socket, but it adds forwarded
    headers and uses the MagicDNS Host. Those requests stay on the normal
    identity check. A direct loopback page is only a setup guide.
    """
    if cfg.demo_mode or cfg.hosted_demo or cfg.allow_no_auth:
        return False
    peer = request.client.host if request.client else None
    if peer not in {"127.0.0.1", "::1"}:
        return False
    host = (request.headers.get("host") or "").split("%")[0]
    hostname = host.rsplit(":", 1)[0].strip("[]").lower() if not host.startswith("[") else host[1:].split("]")[0].lower()
    if hostname not in {"127.0.0.1", "localhost", "::1"}:
        return False
    forwarded = any(
        key == "forwarded" or key.startswith(("tailscale-user-", "x-forwarded-", "tailscale-funnel-"))
        for key in map(str.lower, request.headers.keys())
    )
    if forwarded:
        return False
    try:
        verify_request_access(request, cfg)
    except HTTPException:
        return True
    return False


def _serve_setup_page(cfg: Settings) -> str:
    from nodehq.services.tailscale import read_status
    dns = ""
    try:
        status = read_status() or {}
        dns = str((status.get("Self") or {}).get("DNSName") or "").rstrip(".")
    except Exception:
        dns = ""
    port = cfg.port
    if dns and all(part and part.replace("-", "").isalnum() for part in dns.split(".")):
        serve_url = f"https://{dns}:{port}/"
        safe = html.escape(serve_url, quote=True)
        target = f'<p>Open <a href="{safe}">{safe}</a> from a device signed in to your tailnet.</p>'
    else:
        target = "<p>Open the HTTPS address printed by Serve. Keep the NodeHQ port in that address.</p>"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>NodeHQ · Open the Serve URL</title></head>
<body>
<h1>NodeHQ is running</h1>
<p>This live dashboard is opened through Tailscale Serve, which adds your Tailscale identity. A direct loopback visit does not include that identity, so the dashboard itself is not shown here.</p>
<p>In another terminal, run <code>tailscale serve --bg --https={int(port)} http://127.0.0.1:{int(port)}</code>.</p>
{target}
<p>For a local preview without Tailscale, stop this server and start <code>NODEHQ_DEMO=1 NODEHQ_ALLOW_NO_AUTH=1 nodehq</code>.</p>
</body></html>"""


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or load_settings()
    validate_bind(cfg.host, cfg.allow_no_auth, cfg.allow_non_loopback, hosted_demo=cfg.hosted_demo)
    if settings is None and cfg.allow_no_auth:
        # Only the launcher controls both the actual listener and proxy-header handling.
        raise ValueError("Launch the no-auth preview with python -m nodehq or nodehq")
    docs = enabled("NODEHQ_ENABLE_DOCS")
    demo_alerts = Alerts(Activity.demo(), AlertConfig())
    alerts = demo_alerts if cfg.demo_mode or cfg.hosted_demo else Alerts(Activity.live(cfg), AlertConfig.from_env())
    audit = configure_audit(cfg)
    if not cfg.demo_mode:
        activity_handler = ActivityHandler(alerts.activity)
        activity_handler.addFilter(lambda entry: not getattr(entry, "simulated", False))
        audit.addHandler(activity_handler)

    async def sweep_transfers() -> None:
        while True:
            await asyncio.sleep(TRANSFER_SWEEP_SECONDS)
            store = app.state.transfers
            if store is None:
                continue
            try:
                await asyncio.to_thread(store.janitor)
            except OSError:
                logging.getLogger(__name__).warning("Transfer spool cleanup failed")

    async def sweep_clipboards() -> None:
        while True:
            await asyncio.sleep(CLIPBOARD_SWEEP_SECONDS)
            try:
                await asyncio.to_thread(app.state.v2.sweep_clipboards)
            except OSError:
                logging.getLogger(__name__).warning("Clipboard expiry could not be saved")

    @asynccontextmanager
    async def lifespan(app):
        sweep = asyncio.create_task(sweep_clipboards())
        transfer_sweep = asyncio.create_task(sweep_transfers())
        monitor = asyncio.create_task(alerts.monitor(cfg))
        try:
            async with alerts.deliveries.running():
                yield
        finally:
            await helpers.close()
            for task in (sweep, transfer_sweep, monitor):
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            for handler in audit.handlers:
                handler.close()

    app = FastAPI(title="NodeHQ", version=__version__, docs_url="/docs" if docs else None,
                  redoc_url="/redoc" if docs else None, openapi_url="/openapi.json" if docs else None,
                  lifespan=lifespan)
    app.add_middleware(WebSocketAccess, settings=cfg)
    app.state.audit = audit
    app.state.alerts = alerts
    app.state.settings = cfg
    app.state.token_store = None if cfg.demo_mode or cfg.hosted_demo else TokenUsageStore(cfg.fleet_db_path)
    host_readings = HostReadings()
    ai_collectors: list[Collector] = []
    if cfg.local_llm_configured and cfg.llama_server_url and not (cfg.demo_mode or cfg.hosted_demo):
        ai_collectors.append(LlamaCollector(cfg.llama_server_url, host_readings, cfg.job_stall_seconds))
    app.state.local_ai = LocalAITelemetryService(
        "" if cfg.demo_mode or cfg.hosted_demo else cfg.llama_server_url,
        host_readings=host_readings,
        token_store=app.state.token_store,
        cloud_input_usd_per_1m=cfg.cloud_input_usd_per_1m,
        cloud_output_usd_per_1m=cfg.cloud_output_usd_per_1m,
        job_stall_seconds=cfg.job_stall_seconds,
    )
    if cfg.demo_mode or cfg.hosted_demo:
        app.state.token_store = app.state.local_ai._demo_store
    app.state.terminal = TerminalManager(
        "sandbox" if cfg.demo_mode else cfg.terminal_mode,
        allowlist_configured=bool(cfg.tailscale_allowed_users),
        local_ai_configured=cfg.local_llm_configured,
        job_stall_seconds=cfg.job_stall_seconds,
    )
    app.state.v2 = NodeHQV2Manager(cfg, audit)
    # Demo servers never get a spool, so no transfer route can touch disk there.
    app.state.transfers = None if (cfg.demo_mode or cfg.hosted_demo) else TransferStore(cfg.file_browser_root)
    if app.state.transfers is not None:
        try:
            app.state.transfers.janitor()
        except OSError:
            logging.getLogger(__name__).warning("Transfer spool cleanup failed")

    def requested_demo(conn: HTTPConnection) -> bool:
        return any(value.lower() in {"1", "true", "yes", "on", "t", "y"}
                   for value in conn.query_params.getlist("demo"))

    @app.middleware("http")
    async def http_boundary(request: Request, call_next):
        path = request.scope["path"]
        is_docs_page = docs and path in DOCS_PAGES
        is_doc = is_docs_page or (docs and path == "/openapi.json")
        mutating = request.method not in {"GET", "HEAD", "OPTIONS"}
        # FastAPI binds scalar parameters to the last occurrence. A trailing
        # false must never undo a demo request on the way to a live adapter.
        query_demo = requested_demo(request)
        if query_demo and len(request.query_params.getlist("demo")) > 1:
            request.scope["query_string"] += b"&demo=1"
        # Reject live-only operations before parsing their request bodies.
        # The local demo still supports simulated clipboard posts and uploads.
        readonly_demo = mutating and _is_demo(query_demo) and (
            path.startswith(("/api/clipboard/", "/api/transfers/"))
            or path in {"/api/settings/devices", "/api/terminal/key", "/api/transfers"}
        )
        try:
            expected = await verify_host(request, cfg)
            if "token" in request.query_params:
                raise HTTPException(401, "Use a token header")
            if cfg.hosted_demo and mutating:
                raise HTTPException(403, "Read-only demo")
            # Keep the setup page, UI assets and liveness probe public behind
            # the host/device checks. Disabled documentation still returns 404.
            public_read = request.method in {"GET", "HEAD"} and (
                path in PUBLIC_READS or path.startswith("/static/")
                or (not docs and (path in DOCS_PAGES or path == "/openapi.json"))
            )
            if not public_read:
                verify_request_access(request, cfg)
                if mutating:
                    verify_mutating_origin(request, cfg, expected)
                    if readonly_demo:
                        if path == "/api/terminal/key":
                            raise HTTPException(403, "Terminal keys require live tmux")
                        raise HTTPException(403, "Read-only demo")
        except HTTPException as exc:
            error = {"detail": exc.detail}
            if readonly_demo and exc.status_code == 403 and exc.detail == "Read-only demo":
                error["error"] = "demo_readonly"
            response = JSONResponse(error, status_code=exc.status_code)
        else:
            response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        if is_docs_page and response.status_code == 200:
            response.headers["Content-Security-Policy"] = DOCS_CSP
        if path.startswith("/api/") or is_doc:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        if request.scope["path"].startswith("/api/clipboard"):
            return JSONResponse({"detail": "Invalid clipboard parameters"}, status_code=400)
        if request.scope["path"].startswith("/api/files/upload/"):
            return JSONResponse({"detail": "Invalid upload parameters"}, status_code=400)
        if request.scope["path"].startswith("/api/transfers"):
            return JSONResponse({"detail": "Invalid transfer parameters"}, status_code=400)
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(PathTraversalError)
    async def restricted_path(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.exception_handler(NodeHQError)
    async def service_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    def _is_demo(demo: bool | None) -> bool:
        return cfg.demo_mode or cfg.hosted_demo or bool(demo)

    @app.get("/api/health")
    async def api_health():
        return {"status": "ok"}

    @app.get("/api/auth/me")
    async def api_auth_me(request: Request):
        return {"role": request.state.role, "read_only": request.state.read_only}

    @app.get("/api/meta")
    async def api_meta(request: Request, demo: bool = False):
        effective = _is_demo(demo)
        terminal_mode = "demo" if effective else cfg.terminal_mode
        return {"demo_mode": cfg.demo_mode or cfg.hosted_demo, "version": __version__,
                "blender_configured": effective or cfg.blender_render_dir is not None,
                "terminal_mode": "disabled" if request.state.role == "viewer" else terminal_mode,
                "local_ai_configured": effective or cfg.local_llm_configured,
                "local_llm_label": "Local AI" if effective else cfg.local_llm_label,
                "screen_control_enabled": (not effective and cfg.screen_control_enabled
                                           and not cfg.allow_no_auth and not request.state.read_only),
                "role": request.state.role, "read_only": request.state.read_only}

    @app.get("/api/alerts")
    def api_alerts(demo: bool = False):
        feed = demo_alerts if _is_demo(demo) else alerts
        return {"mode": "demo" if _is_demo(demo) else "live", **feed.summary()}

    @app.post("/api/alerts/test")
    async def api_alert_test(demo: bool = False):
        if _is_demo(demo):
            raise HTTPException(403, "Read-only demo")
        return await alerts.send_test()

    @app.post("/api/alerts/{id}/ack")
    def api_alert_ack(id: str, demo: bool = False):
        if _is_demo(demo):
            raise HTTPException(403, "Read-only demo")
        alert = alerts.activity.acknowledge(id)
        if alert is None:
            raise HTTPException(404, "Alert not found")
        return {"alert": alert}

    @app.get("/api/timeline")
    def api_timeline(limit: int = Query(100, ge=1, le=LIMIT), kind: str | None = None,
                     device_id: str | None = None, demo: bool = False):
        feed = demo_alerts if _is_demo(demo) else alerts
        return {"mode": "demo" if _is_demo(demo) else "live",
                "events": feed.timeline(limit, kind or None, device_id or None)}
    # --- Device Settings (names, icons, primary/groups) ---
    @app.get("/api/settings/devices")
    async def api_settings_devices_get(demo: bool | None = Query(default=None)) -> dict[str, Any]:
        return await asyncio.to_thread(
            get_device_settings,
            demo=_is_demo(demo),
            windows_hostname=app.state.settings.windows_agent_hostname,
            wol_allowlist=cfg.wol_allowlist,
        )

    @app.put("/api/settings/devices")
    async def api_settings_devices_put(request: Request, demo: bool | None = Query(default=None)):
        blocked = _demo_readonly(bool(demo))
        if blocked is not None:
            return blocked
        actor = getattr(request.state, "actor", None)
        if cfg.allow_no_auth or not actor or actor in {"no-auth", "hosted-demo"}:
            raise HTTPException(403, "Authenticated admin access required")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > SETTINGS_MAX_BYTES:
                record(request, "settings.devices.save", "rejected")
                raise HTTPException(413, "Device settings payload too large")
            body.extend(chunk)
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            record(request, "settings.devices.save", "rejected")
            raise HTTPException(400, "Invalid JSON payload") from None
        try:
            await asyncio.to_thread(save_device_settings, payload)
        except DeviceSettingsValidationError as exc:
            record(request, "settings.devices.save", "rejected")
            raise HTTPException(400, str(exc)) from exc
        except DeviceSettingsConflictError as exc:
            record(request, "settings.devices.save", "failed")
            raise HTTPException(409, str(exc)) from exc
        except OSError:
            record(request, "settings.devices.save", "failed")
            raise HTTPException(500, "Could not save device settings") from None
        record(request, "settings.devices.save", "ok")
        result = await asyncio.to_thread(
            get_device_settings,
            demo=False,
            windows_hostname=app.state.settings.windows_agent_hostname,
            wol_allowlist=cfg.wol_allowlist,
        )
        return {"ok": True, "saved": True, **result}

    # --- Fleet & Constellation & WoL ---
    history = MetricsHistory()
    helpers = HelperStats(cfg.file_browser_root, STATIC_DIR, history=history)
    last_fleet_start = 0
    discovery_retry = asyncio.Lock()

    @app.get("/api/fleet")
    async def api_fleet(
        request: Request,
        demo: Annotated[bool | None, Query()] = None,
        points: Annotated[int, Query(ge=1, le=MAX_SPARK_POINTS)] = 24,
    ) -> dict[str, Any]:
        limited = request.state.role == "viewer"
        fleet = await load_fleet(demo, points, counts=not limited)
        return viewer.fleet(fleet) if limited else fleet

    async def load_fleet(
        demo: bool | None, points: int = 24, *, counts: bool = True,
    ) -> dict[str, Any]:
        nonlocal last_fleet_start
        started = time.monotonic_ns()
        simulated = _is_demo(demo)
        discovery = None if simulated else helpers.begin_discovery()
        try:
            # Leave time for the client to handle a failure before its 12s deadline.
            async with asyncio.timeout(10):
                if simulated:
                    fleet, snapshot = get_fleet_status(demo=True)
                else:
                    fleet, snapshot, _ = await helpers.config_call(alerts.collect_fleet, cfg)
        except TimeoutError:
            raise HTTPException(status_code=503, detail="Fleet data unavailable") from None
        if simulated:
            if counts:
                updates.attach_counts(fleet["devices"], demo=True)
            history.attach_sparklines(fleet["devices"], points, demo=True)
            return fleet
        fleet["hardware"] = host_readings.snapshot()
        for device in fleet["devices"]:
            if "latency_ms" in device:
                ping = app.state.v2.peer_ping(device)
                device["latency_ms"] = ping["latency_ms"]
                device["latency_updated_at"] = ping["latency_updated_at"]
        # A delayed status lookup must not restore an older fleet after a
        # newer request has suspended or replaced its associations.
        if started < last_fleet_start:
            fleet["helpers_unavailable"] = True
            for device in fleet["devices"]:
                device.pop("_stable_id", None)
            return fleet
        last_fleet_start = started
        available = not fleet.get("fleet_unavailable") and fleet.get("tailnet") != "unavailable"
        if not available:
            fleet["helpers_unavailable"] = True
            history.suspend()
        elif snapshot is None:
            helpers.invalidate_changed_devices(fleet["devices"])
        if snapshot is not None:
            fleet.update(await helpers.attach(fleet["devices"], discovery_available=available,
                                              discovery=discovery, snapshot=snapshot))
        if fleet.get("helpers_pending"):
            history.suspend()
            fleet["helpers_unavailable"] = True
        for device in fleet["devices"]:
            device.pop("_stable_id", None)
        if helpers.suspended or started != last_fleet_start:
            fleet["helpers_unavailable"] = True
        if available and started == last_fleet_start and not fleet.get("helpers_pending"):
            host_id = next((device["id"] for device in fleet["devices"]
                            if device.get("is_self") and device.get("history_available", True)), None)
            history.set_host_id(host_id, resume=not helpers.suspended)
            if not helpers.suspended:
                history.attach_sparklines(fleet["devices"], points, demo=False)
        if counts:
            await asyncio.to_thread(updates.attach_counts, fleet["devices"], demo=False)
        return fleet

    async def retry_discovery() -> None:
        # A different client may have suspended discovery. Existing Live tabs
        # only poll helpers or host counters. Share one retry per five seconds.
        if (helpers.discovery_available or discovery_retry.locked()
                or time.monotonic_ns() - last_fleet_start < 5_000_000_000):
            return
        async with discovery_retry:
            await load_fleet(demo=False, counts=False)

    @app.get("/api/fleet/{device_id}/updates")
    async def api_device_updates(device_id: str, demo: bool | None = Query(default=None)) -> dict[str, Any]:
        simulated = _is_demo(demo)
        fleet = await load_fleet(simulated, counts=False)

        def require_inventory() -> None:
            # A missing helper is an unpairing only after a conclusive discovery.
            if not simulated and (fleet.get("helpers_unavailable") or fleet.get("helpers_pending")
                                  or helpers.suspended or not helpers.discovery_available):
                raise HTTPException(503, "Fleet data unavailable", headers={"Retry-After": "5"})

        require_inventory()
        matches = [d for d in fleet["devices"] if d["id"] == device_id]
        if len(matches) != 1:
            raise HTTPException(404, "Device unavailable")
        device = matches[0]
        if not simulated and not device.get("is_self") and "helper" in device:
            # Library and compact views don't run the Live card polling loop.
            if device["helper"]["state"] != "live":
                device["helper"] = (await helpers.poll()).get(device_id, {})
        info = await asyncio.to_thread(updates.for_device, device, demo=simulated, timeout=1.5)
        require_inventory()
        helper = device.get("helper", {}) if not simulated and not device.get("is_self") else {}
        freshness = {key: helper[key] for key in ("state", "series", "timestamp", "fresh_ms") if key in helper}
        return {"mode": fleet["mode"], "device_id": device_id,
                "helper": freshness or None, "update_count": updates.update_count(info), **info}

    @app.get("/api/fleet/helpers")
    async def api_helpers(request: Request, response: Response, demo: bool | None = Query(default=None)) -> dict[str, Any]:
        if _is_demo(demo):
            return {}
        await retry_discovery()
        samples = await helpers.poll()
        if helpers.suspended or not helpers.discovery_available:
            # Only a successful empty response confirms removal to Live cards.
            response.status_code = 503
            response.headers["Retry-After"] = "5"
        return viewer.helpers(samples) if request.state.role == "viewer" else samples

    @app.get("/api/fleet/{device_id}/history")
    def api_history(device_id: str, response: Response, window: str = "1h",
                    demo: bool | None = Query(default=None)) -> dict[str, Any]:
        if not valid_id(device_id) or window not in WINDOWS:
            raise HTTPException(400, "Invalid device or history window")
        simulated = _is_demo(demo)
        end = history.demo_end if simulated else time.time()
        # The chart's time axis must not depend on the browser clock.
        response.headers["X-History-End"] = str(end)
        return history.read(device_id, window, demo=simulated, now=end)

    @app.get("/api/fleet/topology")
    def api_fleet_topology(request: Request, demo: bool | None = Query(default=None)) -> dict[str, Any]:
        topology = app.state.v2.get_topology(demo=_is_demo(demo))
        return viewer.topology(topology) if request.state.role == "viewer" else topology

    @app.post("/api/fleet/wol")
    def api_fleet_wol(payload: dict[str, Any], demo: bool | None = Query(default=None)) -> dict[str, Any]:
        device_id = str(payload.get("device_id", "")).strip()
        try:
            result = app.state.v2.wake_device(device_id=device_id, demo=_is_demo(demo))
            if not _is_demo(demo):
                alerts.activity.add("wake.sent", alerts.wake_id(device_id))
            return result
        except (UnknownDeviceError, NodeHQError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/telemetry/windows")
    def api_windows_telemetry(request: Request, demo: bool | None = Query(default=None)) -> dict[str, Any]:
        simulated = _is_demo(demo)
        snapshot = get_windows_telemetry(
            demo=simulated,
            hostname=DEFAULT_HOSTNAME if simulated else app.state.settings.windows_agent_hostname,
        )
        if not simulated:
            snapshot["updates"] = collect_updates()
            history.record_host(snapshot)
        if request.state.role == "viewer":
            return viewer.windows(snapshot)
        return snapshot

    @app.get("/api/telemetry/hardware")
    def api_hardware(demo: bool | None = Query(default=None)) -> dict[str, Any]:
        return demo_hardware() if _is_demo(demo) else host_readings.snapshot(wait=True)

    @app.get("/api/telemetry/host")
    async def api_host_stats(demo: bool | None = Query(default=None)) -> dict[str, Any]:
        if _is_demo(demo):
            return history.read("workstation", "15m", demo=True)["points"][-1]
        await retry_discovery()
        point = await asyncio.to_thread(collect_host_stats)
        history.record(None, point)
        return point._asdict()

    # --- Local AI + Models + Throughput Test + 24h Tokens ---
    _PLACEHOLDER_MODELS = {"Not connected", "Not configured", "No model loaded", "Unknown model", "llama-server model", ""}

    async def _models_with_active(request: Request, effective_demo: bool,
                                  snap: dict[str, Any] | None = None) -> dict[str, Any]:
        """Show the single loaded model in the dropdown when no model switcher is configured."""
        block = app.state.v2.get_models(effective_demo)
        if request.state.role == "viewer":
            block = viewer.models(block)
        if effective_demo or block.get("models"):
            return block
        if snap is None:
            name = str(await app.state.local_ai.active_model_name() or "").strip()
        else:
            # The snapshot already probed the backend within the dashboard deadline.
            if not snap.get("reachable"):
                return block
            name = str((snap.get("model") or {}).get("name") or "").strip()
        if name in _PLACEHOLDER_MODELS:
            return block
        return {
            **block,
            "switch_supported": False,
            "active_model_id": "active",
            "models": [{"id": "active", "label": name}],
            "note": "Single active model on llama.cpp server",
        }

    # Share one bounded scrape across tabs, after the request's access and demo checks.
    ai_fleet_lock = asyncio.Lock()
    ai_machines: list[Machine] = []
    ai_expires = 0.0

    @app.get("/api/local-ai/fleet")
    async def ai_fleet(demo: bool | None = Query(default=None)) -> dict[str, str | list[Machine]]:
        nonlocal ai_machines, ai_expires
        if _is_demo(demo):
            return {"mode": "demo", "machines": demo_machines(app.state.v2.demo_model())}
        async with ai_fleet_lock:
            if time.monotonic() >= ai_expires:
                groups = await asyncio.gather(*(collector.collect() for collector in ai_collectors))
                ai_machines = [machine for group in groups for machine in group]
                ai_expires = time.monotonic() + 2.5
            return {"mode": "live", "machines": ai_machines}

    @app.get("/api/local-ai")
    async def api_local_ai(request: Request, demo: bool | None = Query(default=None)) -> dict[str, Any]:
        effective = _is_demo(demo)
        snap = await app.state.local_ai.get_snapshot(
            demo=effective, demo_model=app.state.v2.demo_model() if effective else None,
            record_usage=request.state.role != "viewer",
        )
        if not effective and snap.get("hardware"):
            history.record_host(snap["hardware"])
        if request.state.role == "viewer":
            snap = viewer.ai_snapshot(snap)
        snap["models"] = await _models_with_active(request, effective, snap)
        snap["configured"] = effective or cfg.local_llm_configured
        snap["label"] = "Local AI" if effective else cfg.local_llm_label
        return snap

    @app.get("/api/local-ai/tokens-24h")
    def api_local_ai_tokens_24h(demo: bool | None = Query(default=None)) -> dict[str, Any]:
        mode = "demo" if _is_demo(demo) else "live"
        return app.state.local_ai.token_summary(mode, time.time())

    @app.get("/api/local-ai/models")
    async def api_local_ai_models(request: Request, demo: bool = False) -> dict[str, Any]:
        return await _models_with_active(request, _is_demo(demo))

    @app.post("/api/local-ai/switch")
    async def api_local_ai_switch(payload: dict[str, Any], demo: bool | None = Query(default=None)) -> dict[str, Any]:
        model_id = str(payload.get("model_id", "")).strip()
        try:
            result = app.state.v2.switch_model(model_id=model_id, demo=_is_demo(demo))
            if not result["ok"]:
                return JSONResponse(result, status_code=501)
            return result
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/local-ai/speedtest")
    async def api_local_ai_speedtest(demo: bool | None = Query(default=None)) -> dict[str, Any]:
        is_demo = _is_demo(demo)
        try:
            result = await asyncio.to_thread(app.state.v2.run_speedtest, demo=is_demo)
        except SpeedtestBusyError as exc:
            raise HTTPException(409, str(exc)) from exc
        except SpeedtestUnavailableError as exc:
            if not is_demo:
                await asyncio.to_thread(alerts.activity.add, "job.failed")
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if not is_demo and result.get("ok"):
            await asyncio.to_thread(alerts.activity.add, "job.speedtest")
            app.state.local_ai.record_speedtest(result)
        return result

    # --- Allowlisted Services & Blender Render Monitor ---
    @app.get("/api/services")
    def api_services(request: Request, demo: bool | None = Query(default=None)) -> dict[str, Any]:
        status = app.state.v2.get_services(demo=_is_demo(demo))
        return viewer.services(status) if request.state.role == "viewer" else status

    @app.post("/api/services/{service_id}/action")
    def api_service_action(
        service_id: str,
        payload: dict[str, Any],
        demo: bool | None = Query(default=None),
    ) -> dict[str, Any]:
        action = str(payload.get("action", "")).strip()
        try:
            result = app.state.v2.trigger_service_action(service_id=service_id, action=action, demo=_is_demo(demo))
            if not result["ok"]:
                return JSONResponse(result, status_code=501)
            return result
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # --- Files & NodeHQ Chunked Upload & Clipboard ---
    @app.get("/api/files/list")
    def api_files_list(path: str = "", demo: bool = False) -> dict[str, Any]:
        try:
            if _is_demo(demo):
                return app.state.v2.demo_share.listing(path)
            return list_directory(cfg.file_browser_root, path)
        except PathTraversalError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except NotADirectoryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/files/preview")
    def api_files_preview(path: str, demo: bool = False) -> dict[str, Any]:
        try:
            if _is_demo(demo):
                return app.state.v2.demo_share.preview(path)
            return preview_file(cfg.file_browser_root, path)
        except PathTraversalError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/files/download")
    def api_files_download(path: str, request: Request, demo: bool = False) -> Response:
        disposition = "attachment; filename*=UTF-8''" + quote(Path(path).name)
        range_header = request.headers.get("range")
        try:
            if _is_demo(demo):
                payload = app.state.v2.demo_share.read(path)
                size = len(payload)
                headers = {"Content-Disposition": disposition, "Accept-Ranges": "bytes"}
                if range_header is None:
                    return Response(payload, media_type="application/octet-stream", headers=headers)
                span = _parse_range(range_header, size)
                if span is None:
                    return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
                start, end = span
                headers["Content-Range"] = f"bytes {start}-{end}/{size}"
                return Response(payload[start:end + 1], status_code=206, media_type="application/octet-stream",
                                headers=headers)
            handle = open_shared_file(cfg.file_browser_root, path)
        except PathTraversalError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        info = os.fstat(handle.fileno())
        size = info.st_size
        base = {"Content-Disposition": disposition, "Accept-Ranges": "bytes",
                "ETag": '"%x-%x"' % (size, info.st_mtime_ns)}
        if range_header is None:
            return StreamingResponse(iter(lambda: handle.read(65536), b""), media_type="application/octet-stream",
                                     headers=base, background=BackgroundTask(handle.close))
        span = _parse_range(range_header, size)
        if span is None:
            handle.close()
            return Response(status_code=416, headers={**base, "Content-Range": f"bytes */{size}"})
        start, end = span

        def chunks():
            handle.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                block = handle.read(min(65536, remaining))
                if not block:
                    break
                remaining -= len(block)
                yield block

        return StreamingResponse(chunks(), status_code=206, media_type="application/octet-stream",
                                 headers={**base, "Content-Range": f"bytes {start}-{end}/{size}",
                                          "Content-Length": str(end - start + 1)},
                                 background=BackgroundTask(handle.close))

    @app.post("/api/files/upload/init")
    def api_upload_init(payload: UploadInit, demo: bool = False):
        if is_denied_path_segment(payload.filename.strip()):
            raise PathTraversalError("Restricted upload filename")
        manager = app.state.v2.uploads(_is_demo(demo))
        try:
            uid = manager.init_upload(payload.filename, payload.total_size, chunk_size=payload.chunk_size)
        except PathTraversalError:
            raise
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"upload_id": uid, "filename": payload.filename.strip(), "chunk_size": payload.chunk_size}

    @app.post("/api/files/upload/chunk")
    async def api_upload_chunk(request: Request, upload_id: str, index: int,
                               sha256: str | None = None, demo: bool = False):
        manager = await asyncio.to_thread(app.state.v2.uploads, _is_demo(demo))
        try:
            limit = await asyncio.to_thread(manager.chunk_limit, upload_id, index)
            length = request.headers.get("content-length")
            if length is not None and int(length) > limit:
                raise HTTPException(413, "Chunk exceeds negotiated size")
            data = bytearray()
            async for block in request.stream():
                if len(data) + len(block) > limit:
                    raise HTTPException(413, "Chunk exceeds negotiated size")
                data.extend(block)
            return await asyncio.to_thread(manager.put_chunk, upload_id, index, data, sha256)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/files/upload/complete")
    def api_upload_complete(payload: UploadComplete, demo: bool = False):
        manager = app.state.v2.uploads(_is_demo(demo))
        try:
            result = manager.complete(payload.upload_id, payload.sha256)
            if not _is_demo(demo):
                alerts.activity.add("transfer.complete")
            return result
        except PathTraversalError:
            raise
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/clipboard")
    def api_clipboard_get(demo: bool = False, reveal: str | None = None) -> dict[str, Any]:
        return app.state.v2.get_clipboard(_is_demo(demo), reveal)

    @app.post("/api/clipboard")
    def api_clipboard_post(payload: ClipboardPush, request: Request, demo: bool = False) -> dict[str, Any]:
        text = payload.body if payload.body is not None else payload.text
        if text is None:
            raise HTTPException(400, "Clipboard text is required")
        return app.state.v2.push_clipboard(
            text, payload.source_device, demo=_is_demo(demo), kind=payload.kind,
            ttl_seconds=payload.ttl_seconds, sensitive=payload.sensitive,
            actor=getattr(request.state, "actor", None),
        )

    @app.exception_handler(TransferError)
    async def transfer_error(request, exc: TransferError):
        return JSONResponse(exc.body(), status_code=exc.status)

    def _transfer_store(demo: bool) -> TransferStore | JSONResponse:
        if _is_demo(demo) or app.state.transfers is None:
            return JSONResponse({"detail": "Read-only demo", "error": "demo_readonly"}, status_code=403)
        return app.state.transfers

    @app.post("/api/transfers", status_code=201)
    def api_transfer_init(payload: TransferInit, demo: bool = False):
        store = _transfer_store(demo)
        if isinstance(store, JSONResponse):
            return store
        result = store.init(payload.name, payload.size, payload.sha256)
        alerts.activity.add("transfer.started")
        return result

    @app.get("/api/transfers/{transfer_id}")
    def api_transfer_status(transfer_id: str, demo: bool = False):
        store = _transfer_store(demo)
        if isinstance(store, JSONResponse):
            return store
        return store.status(transfer_id)

    @app.put("/api/transfers/{transfer_id}/chunks/{index}")
    async def api_transfer_chunk(transfer_id: str, index: int, request: Request,
                                 sha256: str | None = None, demo: bool = False):
        store = _transfer_store(demo)
        if isinstance(store, JSONResponse):
            return store
        limit = await asyncio.to_thread(store.expected_chunk_bytes, transfer_id, index)
        length = request.headers.get("content-length")
        if length is not None and length.isdigit() and int(length) > limit:
            raise TransferError(413, "Chunk exceeds the negotiated size")
        data = bytearray()
        async for block in request.stream():
            if len(data) + len(block) > limit:
                raise TransferError(413, "Chunk exceeds the negotiated size")
            data.extend(block)
        digest = sha256 or request.headers.get("x-chunk-sha256")
        return await asyncio.to_thread(store.put_chunk, transfer_id, index, bytes(data), digest)

    @app.post("/api/transfers/{transfer_id}/complete")
    def api_transfer_complete(transfer_id: str, payload: TransferComplete, demo: bool = False):
        store = _transfer_store(demo)
        if isinstance(store, JSONResponse):
            return store
        return store.complete(transfer_id, payload.sha256, on_complete=lambda: alerts.activity.add("transfer.complete"))

    @app.delete("/api/transfers/{transfer_id}")
    def api_transfer_cancel(transfer_id: str, demo: bool = False):
        store = _transfer_store(demo)
        if isinstance(store, JSONResponse):
            return store
        return store.cancel(transfer_id, on_cancel=lambda: alerts.activity.add("transfer.canceled"))

    @app.exception_handler(ClipNotFound)
    async def clip_not_found(request, exc):
        return JSONResponse({"detail": "Clip not found"}, status_code=404)

    def _demo_readonly(demo: bool) -> JSONResponse | None:
        if not _is_demo(demo):
            return None
        return JSONResponse({"detail": "Read-only demo", "error": "demo_readonly"}, status_code=403)

    @app.delete("/api/clipboard/{clip_id}")
    def api_clipboard_delete(clip_id: str, request: Request, demo: bool = False):
        blocked = _demo_readonly(demo)
        if blocked is not None:
            return blocked
        return app.state.v2.change_clipboard(clip_id, "delete", demo=False,
                                             actor=getattr(request.state, "actor", None))

    @app.post("/api/clipboard/{clip_id}/pin")
    def api_clipboard_pin(clip_id: str, request: Request, demo: bool = False):
        blocked = _demo_readonly(demo)
        if blocked is not None:
            return blocked
        return app.state.v2.change_clipboard(clip_id, "pin", demo=False,
                                             actor=getattr(request.state, "actor", None))

    @app.post("/api/clipboard/{clip_id}/unpin")
    def api_clipboard_unpin(clip_id: str, request: Request, demo: bool = False):
        blocked = _demo_readonly(demo)
        if blocked is not None:
            return blocked
        return app.state.v2.change_clipboard(clip_id, "unpin", demo=False,
                                             actor=getattr(request.state, "actor", None))

    @app.put("/api/clipboard/{clip_id}")
    def api_clipboard_edit(clip_id: str, payload: ClipboardEdit, request: Request, demo: bool = False):
        blocked = _demo_readonly(demo)
        if blocked is not None:
            return blocked
        return app.state.v2.change_clipboard(clip_id, "edit", demo=False, body=payload.body,
                                             kind=payload.kind, actor=getattr(request.state, "actor", None))

    # --- Terminal / tmux ---
    terminal = app.state.terminal

    @contextmanager
    def tmux_action(conn: HTTPConnection, event: str, demo: bool):
        if demo or terminal.mode != "tmux":
            yield
            if not demo:
                alerts.activity.add_terminal(event.replace("tmux.", "terminal."))
            return
        try:
            yield
        except Exception:
            record(conn, event, "failed")
            raise
        else:
            record(conn, event, "ok")

    def session_listing(demo: bool):
        try:
            return terminal.list_sessions(demo)
        except TmuxListingError as exc:
            raise HTTPException(503, "Could not list tmux sessions") from exc

    @app.get("/api/terminal/sessions")
    def api_terminal_sessions(demo: bool = False):
        effective = _is_demo(demo)
        return {"mode": "demo" if effective else terminal.mode, "sessions": session_listing(effective)}

    @app.post("/api/terminal/sessions")
    def api_terminal_create(request: Request, payload: dict[str, Any], demo: bool = False):
        effective = _is_demo(demo)
        try:
            with tmux_action(request, "tmux.create", effective):
                created = terminal.create_session(str(payload.get("name", "")), demo=effective)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        try:
            sessions = terminal.list_sessions(effective)
        except TmuxListingError:
            # Creation was confirmed and audited. The client can retry the GET.
            return {"session": created, "sessions": None}
        current = next((s for s in sessions if s["name"] == created["name"]
                        and s.get("session_id") == created.get("session_id")
                        and s.get("generation") == created.get("generation")), created)
        return {"session": current, "sessions": sessions}

    @app.post("/api/terminal/sessions/{session_name:nodehq_session}/stop")
    def api_terminal_stop(request: Request, session_name: str, demo: bool = False,
                          session_id: str | None = None, generation: str | None = None):
        if _is_demo(demo) or any(v.lower() in {"1", "true", "yes", "on", "t", "y"}
                                 for v in request.query_params.getlist("demo")):
            raise HTTPException(403, "Read-only demo")
        if cfg.allow_no_auth or terminal.mode != "tmux":
            raise HTTPException(403, "Stopping sessions requires live tmux")
        try:
            with tmux_action(request, "tmux.stop", False):
                terminal.stop_session(session_name, expected_id=session_id, generation=generation)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(404, "Session not found") from exc
        except RuntimeError as exc:
            raise HTTPException(503, "Could not confirm the session stopped") from exc
        return {"ok": True, "session": session_name, "stopped": True}

    @app.post("/api/terminal/key")
    def api_terminal_key(request: Request, payload: TerminalKey, demo: bool = False):
        if _is_demo(demo) or cfg.allow_no_auth or terminal.mode != "tmux":
            raise HTTPException(403, "Terminal keys require live tmux")
        try:
            with tmux_action(request, "tmux.key", False):
                terminal.send_key(payload.session, payload.key, payload.session_id, payload.generation, payload.pane_id)
        except TmuxListingError as exc:
            raise HTTPException(503, "Could not list tmux sessions") from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True}

    @app.websocket("/ws/terminal")
    async def ws_terminal(websocket: WebSocket, demo: bool = False):
        await websocket.accept()
        effective = _is_demo(demo or requested_demo(websocket))
        received = deque()
        default_session = terminal.default_session(effective)
        live_tmux = not effective and terminal.mode == "tmux"

        def run_action(event, action, *args, **kwargs):
            with tmux_action(websocket, event, effective):
                return action(*args, demo=effective, **kwargs)

        async def attach(name, expected_id=None, generation=None):
            if cfg.hosted_demo:
                known = {item["name"] for item in terminal.list_sessions(True)}
                clean = "".join(ch for ch in str(name).strip() if ch.isalnum() or ch in {"-", "_"})[:32]
                if clean not in known:
                    name = default_session
            attached = await asyncio.to_thread(run_action, "tmux.attach", terminal.attach, name,
                                               expected_id=expected_id, generation=generation)
            target = LivePane(attached["session_id"], attached["generation"], attached["pane_id"]) if live_tmux else None
            await websocket.send_json({"type": "attached", "session": attached["session"], "mode": attached["mode"],
                                       "session_id": attached.get("session_id"),
                                       "generation": attached.get("generation"), "pane_id": attached.get("pane_id"),
                                       "host": "mac-studio.tailnet.ts.net" if effective else socket.gethostname(),
                                       "cwd": attached["cwd"], "lines": attached["banner"],
                                       "sessions": await asyncio.to_thread(terminal.list_sessions, effective)})
            return attached["session"], target, attached["banner"]

        try:
            session, target, last_pane = await attach(
                websocket.query_params.get("session", default_session), websocket.query_params.get("session_id"),
                websocket.query_params.get("generation"),
            )
            next_refresh = time.monotonic() + 0.5
            while True:
                if live_tmux:
                    remaining = next_refresh - time.monotonic()
                    if remaining <= 0:
                        pane = await asyncio.to_thread(terminal.capture_pane, target)
                        if pane != last_pane:
                            await websocket.send_json({"type": "snapshot", "session": session,
                                                       "pane_id": target.pane_id, "lines": pane})
                            last_pane = pane
                        next_refresh = time.monotonic() + 0.5
                        continue
                    try:
                        frame = await asyncio.wait_for(websocket.receive(), timeout=remaining)
                    except asyncio.TimeoutError:
                        continue
                else:
                    frame = await websocket.receive()
                if frame["type"] == "websocket.disconnect":
                    return
                raw = frame.get("text")
                now = time.monotonic()
                while received and received[0] <= now - 1:
                    received.popleft()
                close_code = None
                if raw is None:
                    close_code = 1003
                elif len(raw.encode("utf-8")) > TERMINAL_MAX_BYTES:
                    close_code = 1009
                elif len(received) >= TERMINAL_MESSAGES_PER_SECOND:
                    close_code = 1008
                if close_code:
                    if not effective and terminal.mode == "tmux":
                        await asyncio.to_thread(record, websocket, "tmux.message", "rejected")
                    await websocket.close(code=close_code, reason="Terminal message limit exceeded or unsupported frame")
                    return
                received.append(now)
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    msg = {"type": "input", "data": raw}
                if not isinstance(msg, dict):
                    await websocket.send_json({"type": "error", "detail": "JSON object expected"})
                elif msg.get("type") == "attach":
                    session, target, last_pane = await attach(
                        str(msg.get("session", default_session)), msg.get("session_id"), msg.get("generation")
                    )
                elif cfg.hosted_demo:
                    await websocket.send_json({"type": "error", "detail": "Read-only demo"})
                elif msg.get("type") == "create":
                    created = await asyncio.to_thread(run_action, "tmux.create", terminal.create_session,
                                                      str(msg.get("name", "")))
                    session, target, last_pane = await attach(
                        created["name"], created.get("session_id"), created.get("generation")
                    )
                elif msg.get("type", "input") == "input":
                    cmd = str(msg.get("data", ""))
                    lines = await asyncio.to_thread(run_action, "tmux.input", terminal.execute_command,
                                                    session, cmd, pane=target)
                    if live_tmux:
                        if cmd.strip():
                            await websocket.send_json({"type": "snapshot", "session": session,
                                                       "pane_id": target.pane_id, "lines": lines})
                            last_pane = lines
                    elif lines == ["__CLEAR__"]:
                        await websocket.send_json({"type": "clear", "session": session})
                    else:
                        await websocket.send_json({"type": "output", "session": session, "command": cmd, "lines": lines})
        except WebSocketDisconnect:
            return
        except TmuxListingError:
            await websocket.send_json({"type": "error", "detail": "Terminal unavailable"})
            await websocket.close(code=1011)
        except (ValueError, RecursionError) as exc:
            await websocket.send_json({"type": "error", "detail": str(exc)})
            await websocket.close(code=1011)

    # --- Screen View & Touch Trackpad ---
    capture_lock = threading.Lock()
    next_capture = 0.0

    @app.get("/api/screen/info")
    async def api_screen_info(demo: bool | None = Query(default=None)) -> dict[str, Any]:
        return get_screen_info(app.state.settings, demo=_is_demo(demo))

    @app.get("/api/screen/snapshot")
    def api_screen_snapshot(request: Request, demo: bool | None = Query(default=None)) -> Response:
        nonlocal next_capture
        if _is_demo(demo):
            return Response(content=render_demo_snapshot_png(), media_type="image/png", headers={"Cache-Control": "no-store"})
        if cfg.allow_no_auth or not cfg.screen_control_enabled:
            record(request, "screen.snapshot", "disabled")
            raise HTTPException(403, "Enable live snapshots with NODEHQ_ENABLE_SCREEN_CONTROL=1",
                                headers={"X-Screen-Status": "disabled"})
        if not capture_lock.acquire(blocking=False):
            record(request, "screen.snapshot", "busy")
            raise HTTPException(429, "Screen capture already in progress")
        try:
            now = time.monotonic()
            if now < next_capture:
                record(request, "screen.snapshot", "rate_limited")
                raise HTTPException(429, "Screen capture rate limit exceeded")
            next_capture = now + 1
            try:
                shot = capture_live_screen()
            except Exception:
                record(request, "screen.snapshot", "failed")
                raise
        finally:
            capture_lock.release()
        record(request, "screen.snapshot", "captured" if shot else "unavailable")
        if shot is None:
            return JSONResponse(
                status_code=200,
                content={"available": False, "message": "Live Screen Sharing not connected yet"},
                headers={"Cache-Control": "no-store", "X-Screen-Status": "unavailable"},
            )
        data, media = shot
        return Response(content=data, media_type=media, headers={"Cache-Control": "no-store", "X-Screen-Status": "live"})

    @app.post("/api/screen/input")
    def api_screen_input(request: Request, payload: dict[str, Any], demo: bool = False) -> dict[str, Any]:
        simulated = _is_demo(demo)

        def audit_input(outcome: str) -> None:
            record(request, "screen.input", outcome, simulated=simulated)

        try:
            result = app.state.v2.handle_screen_input(payload, demo=simulated)
        except PermissionError as exc:
            audit_input("disabled")
            raise HTTPException(403, str(exc), headers={"X-Screen-Status": "disabled"}) from exc
        except ScreenRateLimitError as exc:
            audit_input("rate_limited")
            raise HTTPException(429, str(exc)) from exc
        except ValueError as exc:
            audit_input("rejected")
            return JSONResponse({"ok": False, "applied": False, "detail": str(exc)}, status_code=400)
        except Exception:
            audit_input("failed")
            raise
        audit_input("simulated" if simulated else "posted" if result["applied"] else "unavailable")
        return result

    # Use the same descriptor checks for every public asset URL. FileResponse
    # supplies metadata only: opening the pathname again could serve a swap.
    static = StaticFiles(directory=STATIC_DIR, check_dir=False)

    @app.api_route("/static/{path:path}", methods=["GET", "HEAD"], name="static", include_in_schema=False)
    def asset(request: Request, path: str) -> Response:
        try:
            handle = open_asset(STATIC_DIR, path)
        except (OSError, ValueError):
            raise HTTPException(404, "Asset unavailable") from None
        with ExitStack() as stack:
            stack.callback(handle.close)
            info = os.fstat(handle.fileno())
            headers = FileResponse(path, stat_result=info).headers
            if static.is_not_modified(headers, request.headers):
                return NotModifiedResponse(headers)
            spans, status = [(0, info.st_size - 1)], 200
            requested = request.headers.get("range")
            validator = request.headers.get("if-range")
            if requested and validator in (None, headers["etag"], headers["last-modified"]):
                spans = _asset_ranges(requested, info.st_size)
                if not spans:
                    return Response(status_code=416, headers={"Content-Range": f"bytes */{info.st_size}"})
                status = 206
                if len(spans) == 1:
                    start, end = spans[0]
                    headers["Content-Range"] = f"bytes {start}-{end}/{info.st_size}"
                    headers["Content-Length"] = str(end - start + 1)
            stream = _AssetStream(handle, spans, info.st_size, dict(headers), status)
            if request.method == "HEAD":
                return Response(status_code=status, headers=stream.headers)
            stack.pop_all()  # The stream now owns the handle.
            return stream

    @app.get("/og.jpg", include_in_schema=False)
    def open_graph_image(request: Request) -> Response:
        response = asset(request, "og.jpg")
        response.headers["Cache-Control"] = "public, max-age=86400"
        return response

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon(request: Request) -> Response:
        response = asset(request, "icon-192.png")
        response.headers["Cache-Control"] = "public, max-age=86400"
        return response

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> Response:
        if _direct_loopback_live_browser(request, cfg):
            return HTMLResponse(_serve_setup_page(cfg))
        return asset(request, "index.html")

    return app


def app() -> FastAPI:
    """Uvicorn's compatibility factory. Local no-auth preview requires the validated launcher."""
    cfg = load_settings()
    if cfg.hosted_demo:
        return create_app(cfg)
    return create_app()
