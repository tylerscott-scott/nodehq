"""NodeHQ service adapters."""

from __future__ import annotations

import ipaddress
import logging
import re
import tempfile
import threading

import math
import ctypes
import os
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any

from nodehq import __version__
from nodehq.services.tailscale import read_status, tailscale_cli, tailscale_env
from nodehq.config import Settings, llm_endpoint as _llama_host_port
from nodehq.security import PathTraversalError
from nodehq.services.clipboard import Clipboard, Kind, MAX_CLIPBOARD_BYTES as MAX_CLIPBOARD_BYTES
from nodehq.services.demo_models import DEMO_MODELS
from nodehq.services.job_progress import progress
from nodehq.services.local_ai import (
    ModelId, SpeedtestResult, draft_counts, friendly_model_name, llama_model_path, measurement_order,
)
from nodehq.services.fleet import (
    DEMO_PEER_TRANSPORTS,
    _demo_fleet,
    add_host_network,
    parse_tailscale_status,
)
from nodehq.services.map_overlays import duration_ms
from nodehq.services.v2_services import (
    STAGING_DIR_NAME,
    TRASH_DIR_NAME,
    ChunkedUploadManager,
    UnknownDeviceError,
    inspect_render_progress,
    send_wol,
)

ALLOWED_INPUT_EVENTS = {"move", "click", "right_click", "scroll"}
HOSTED_DEMO_FILES = {
    "Welcome.txt": "Welcome to the NodeHQ read-only demo share.\nThese sample files are in memory only.\n",
    "Fleet-notes.txt": (
        "Simulated devices: Mac Studio, Workstation PC, iPhone 17 Pro, Alienware PC.\n"
        "IP and MAC addresses are masked.\n"
    ),
}

def verify_internal_dir_not_symlink_escape(root: Path, dirname: str) -> None:
    """Ensure .nodehq_staging / .nodehq_trash is not a symlink outside root."""
    root_real = os.path.realpath(str(root))
    target = Path(root_real) / dirname
    if target.is_symlink():
        raise PathTraversalError(f"Internal directory '{dirname}' must not be a symlink")
    if target.exists():
        resolved = os.path.realpath(str(target))
        if os.path.commonpath([root_real, resolved]) != root_real:
            raise PathTraversalError(f"Internal directory '{dirname}' escapes root")



class SpeedtestBusyError(RuntimeError):
    """A speed test is already running."""


class ScreenRateLimitError(ValueError):
    """The host input budget has been exhausted."""


class SpeedtestUnavailableError(RuntimeError):
    """Live speed test could not reach llama-server; never replaced with simulated numbers."""


# --- macOS pointer injection (stdlib ctypes -> CoreGraphics; no extra packages) ---
_CG_FRAMEWORK = "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
_CF_FRAMEWORK = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_kCGHIDEventTap = 0
_kCGEventLeftMouseDown, _kCGEventLeftMouseUp = 1, 2
_kCGEventRightMouseDown, _kCGEventRightMouseUp = 3, 4
_kCGEventMouseMoved = 5
_kCGMouseButtonLeft, _kCGMouseButtonRight = 0, 1
_kCGScrollEventUnitPixel = 0
_POINTER_GAIN = 1.5


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class _CGRect(ctypes.Structure):
    _fields_ = [("origin", _CGPoint), ("size", _CGSize)]


def _load_coregraphics() -> tuple[Any, Any]:
    cg = ctypes.CDLL(_CG_FRAMEWORK)
    cf = ctypes.CDLL(_CF_FRAMEWORK)
    cg.CGEventCreate.argtypes = [ctypes.c_void_p]
    cg.CGEventCreate.restype = ctypes.c_void_p
    cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
    cg.CGEventGetLocation.restype = _CGPoint
    cg.CGMainDisplayID.argtypes = []
    cg.CGMainDisplayID.restype = ctypes.c_uint32
    cg.CGDisplayBounds.argtypes = [ctypes.c_uint32]
    cg.CGDisplayBounds.restype = _CGRect
    cg.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, _CGPoint, ctypes.c_uint32]
    cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
    cg.CGEventCreateScrollWheelEvent.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int32, ctypes.c_int32,
    ]
    cg.CGEventCreateScrollWheelEvent.restype = ctypes.c_void_p
    cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    cg.CGEventPost.restype = None
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cf.CFRelease.restype = None
    return cg, cf


def _cursor_location(cg: Any, cf: Any) -> _CGPoint:
    probe = cg.CGEventCreate(None)
    if not probe:
        raise RuntimeError("CGEventCreate failed")
    try:
        return cg.CGEventGetLocation(probe)
    finally:
        cf.CFRelease(probe)


def _post_mouse(cg: Any, cf: Any, etype: int, point: _CGPoint, button: int) -> None:
    ev = cg.CGEventCreateMouseEvent(None, etype, point, button)
    if not ev:
        raise RuntimeError("CGEventCreateMouseEvent failed")
    try:
        cg.CGEventPost(_kCGHIDEventTap, ev)
    finally:
        cf.CFRelease(ev)


def apply_macos_pointer_event(event: dict[str, Any]) -> bool:
    """Move/click/scroll the real macOS cursor for a validated trackpad event.

    Returns True when the event was posted. Never raises: on non-macOS hosts, or when
    macOS Accessibility permission blocks event posting, it returns False.
    """
    if sys.platform != "darwin":
        return False
    etype = event.get("type")
    if etype not in {"move", "click", "right_click", "scroll"}:
        return False
    try:
        cg, cf = _load_coregraphics()
        preflight = getattr(cg, "CGPreflightPostEventAccess", None)
        if preflight is not None:
            preflight.argtypes = []
            preflight.restype = ctypes.c_bool
            if not preflight():
                return False
        if etype == "move":
            cur = _cursor_location(cg, cf)
            bounds = cg.CGDisplayBounds(cg.CGMainDisplayID())
            min_x, min_y = bounds.origin.x, bounds.origin.y
            max_x = min_x + max(0.0, bounds.size.width - 1.0)
            max_y = min_y + max(0.0, bounds.size.height - 1.0)
            nx = min(max(cur.x + float(event.get("dx", 0)) * _POINTER_GAIN, min_x), max_x)
            ny = min(max(cur.y + float(event.get("dy", 0)) * _POINTER_GAIN, min_y), max_y)
            _post_mouse(cg, cf, _kCGEventMouseMoved, _CGPoint(nx, ny), _kCGMouseButtonLeft)
        elif etype in {"click", "right_click"}:
            cur = _cursor_location(cg, cf)
            if etype == "click":
                down, up, button = _kCGEventLeftMouseDown, _kCGEventLeftMouseUp, _kCGMouseButtonLeft
            else:
                down, up, button = _kCGEventRightMouseDown, _kCGEventRightMouseUp, _kCGMouseButtonRight
            _post_mouse(cg, cf, down, cur, button)
            _post_mouse(cg, cf, up, cur, button)
        else:  # scroll
            # CGEventCreateScrollWheelEvent is variadic, which ctypes cannot call reliably on
            # arm64 macOS; CGEventCreateScrollWheelEvent2 is the fixed-argument equivalent.
            try:
                scroll2 = cg.CGEventCreateScrollWheelEvent2
            except AttributeError:
                scroll2 = None
            if scroll2 is not None:
                scroll2.argtypes = [
                    ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                    ctypes.c_int32, ctypes.c_int32, ctypes.c_int32,
                ]
                scroll2.restype = ctypes.c_void_p
                ev = scroll2(
                    None, _kCGScrollEventUnitPixel, 2,
                    int(float(event.get("dy", 0))), int(float(event.get("dx", 0))), 0,
                )
            else:
                ev = cg.CGEventCreateScrollWheelEvent(
                    None, _kCGScrollEventUnitPixel, 2,
                    int(float(event.get("dy", 0))), int(float(event.get("dx", 0))),
                )
            if not ev:
                raise RuntimeError("CGEventCreateScrollWheelEvent failed")
            try:
                cg.CGEventPost(_kCGHIDEventTap, ev)
            finally:
                cf.CFRelease(ev)
        return True
    except Exception:
        return False


class NodeHQV2Manager:
    PING_BATCH_LIMIT = 6

    def __init__(self, settings: Settings, audit: logging.Logger | None = None) -> None:
        self.settings = settings
        self.llm_base = settings.llama_server_url.partition("?")[0].partition("#")[0].rstrip("/")
        self.active_model_id: str = "demo-model-a"
        path = None
        if not settings.demo_mode and str(settings.fleet_db_path) != ":memory:":
            path = settings.fleet_db_path.parent / "state" / "clipboard.json"
            if path.resolve().is_relative_to(settings.file_browser_root.resolve()):
                raise ValueError("Clipboard state must be outside FILE_BROWSER_ROOT")
        self.clipboard = Clipboard(path, audit if not settings.demo_mode else None)
        self._demo_clipboard = Clipboard()
        self._state_lock = threading.Lock()
        self._input_times: deque[float] = deque()
        self._speed_lock = threading.Lock()
        self._ping_lock = threading.Lock()
        self._ping_hist: dict[str, Any] = {}
        self._ping_last: dict[str, float] = {}
        self._ping_targets: dict[str, str] = {}
        self._active_ping_targets: dict[str, str] = {}
        self._ping_seq: dict[str, int] = {}
        self._ping_running = False
        self._demo_share: tempfile.TemporaryDirectory | None = None
        self._uploads: dict[bool, ChunkedUploadManager] = {}

    def file_root(self, demo: bool) -> Path:
        if self.settings.hosted_demo:
            raise PermissionError("Hosted demo uses an in-memory sample share")
        if not demo:
            return self.settings.file_browser_root
        with self._state_lock:
            if self._demo_share is None:
                self._demo_share = tempfile.TemporaryDirectory(prefix="nodehq-demo-")
                (Path(self._demo_share.name) / "Welcome.txt").write_text("Welcome to the demo share.\n", encoding="utf-8")
            return Path(self._demo_share.name)

    def hosted_demo_list(self, rel_path: str = "") -> dict[str, Any]:
        cleaned = rel_path.strip().strip("/")
        if cleaned:
            raise FileNotFoundError("Directory not found")
        entries = [
            {
                "name": name,
                "path": name,
                "is_dir": False,
                "size": len(content.encode("utf-8")),
                "modified_at": "2026-01-01T00:00:00+00:00",
            }
            for name, content in HOSTED_DEMO_FILES.items()
        ]
        return {
            "root_name": "demo-share",
            "path": "",
            "breadcrumbs": [{"label": "NodeHQ", "path": ""}],
            "entries": entries,
            "truncated": False,
        }

    def hosted_demo_preview(self, rel_path: str) -> dict[str, Any]:
        name = Path(rel_path.strip()).name
        if name not in HOSTED_DEMO_FILES or "/" in rel_path.strip().strip("/"):
            raise FileNotFoundError("File not found")
        content = HOSTED_DEMO_FILES[name]
        raw = content.encode("utf-8")
        return {
            "name": name,
            "path": name,
            "size": len(raw),
            "mime": "text/plain",
            "is_binary": False,
            "truncated": False,
            "content": content,
        }

    def hosted_demo_bytes(self, rel_path: str) -> bytes:
        name = Path(rel_path.strip()).name
        if name not in HOSTED_DEMO_FILES or "/" in rel_path.strip().strip("/"):
            raise FileNotFoundError("File not found")
        return HOSTED_DEMO_FILES[name].encode("utf-8")

    def uploads(self, demo: bool) -> ChunkedUploadManager:
        root = self.file_root(demo)
        verify_internal_dir_not_symlink_escape(root, STAGING_DIR_NAME)
        verify_internal_dir_not_symlink_escape(root, TRASH_DIR_NAME)
        with self._state_lock:
            if demo not in self._uploads:
                root.mkdir(parents=True, exist_ok=True)
                self._uploads[demo] = ChunkedUploadManager(root)
            return self._uploads[demo]

    # --- Tap-to-Sync Clipboard ---
    def get_clipboard(self, demo: bool, reveal: str | None = None) -> dict[str, Any]:
        return (self._demo_clipboard if demo else self.clipboard).listing(reveal)

    def push_clipboard(self, text: str, source_device: str = "Browser", *, demo: bool,
                       kind: Kind | None = None, ttl_seconds: float | None = None,
                       sensitive: bool = False, actor: str | None = None) -> dict[str, Any]:
        store = self._demo_clipboard if demo else self.clipboard
        if demo and source_device not in {"Mac Studio", "Windows PC", "iPhone", "Alienware PC"}:
            source_device = "Browser"
        return store.push(text, source_device, kind, ttl_seconds, sensitive, actor=actor)

    def change_clipboard(self, clip_id: str, action: str, *, demo: bool,
                         body: str | None = None, kind: Kind | None = None,
                         actor: str | None = None) -> dict[str, Any]:
        store = self._demo_clipboard if demo else self.clipboard
        return store.change(clip_id, action, body, kind, actor=actor)

    def sweep_clipboards(self) -> None:
        self._demo_clipboard.sweep()
        self.clipboard.sweep()

    # --- Constellation Topology ---
    @staticmethod
    def _map_node(device: dict[str, Any], x: int, y: int) -> dict[str, Any]:
        return {
            "id": device["id"], "label": device["name"], "image": device["image"],
            "sub": device["role"] if device["is_self"] else device["status_label"],
            "x": x, "y": y, "status": device["status"], "is_hub": device["is_self"],
            **{key: device[key] for key in (
                "hostname", "ip", "mac_address", "wifi_rssi_dbm", "latency_ms", "latency_updated_at"
            )},
        }

    def get_topology(self, demo: bool = False) -> dict[str, Any]:
        if not (demo or self.settings.demo_mode or self.settings.hosted_demo):
            return self._live_topology()
        fleet = _demo_fleet()
        t = time.time()

        def _spark(base: float) -> list[float]:
            return [round(max(0.4, base + 0.5 * math.sin((t - (19 - i) * 1.2) / 3.0)), 1)
                    for i in range(20)]

        positions = {
            "workstation": (400, 205), "windows-pc": (670, 130), "iphone": (135, 125),
            "ipad": (140, 300), "mini-pc": (665, 300), "gaming-pc": (400, 365),
        }
        subtitles = {
            "workstation": "Local Tailscale Host", "windows-pc": "Windows 11",
            "iphone": "iOS · Mobile", "ipad": "Desk Display",
            "mini-pc": "Linux Build Server", "gaming-pc": "Not joined",
        }
        demo_latency = {
            "windows-pc": round(2.4 + 0.4 * abs(math.sin(t / 4.0)), 1),
            "iphone": round(17.8 + 2.1 * abs(math.cos(t / 5.0)), 1),
            "ipad": round(23.5 + 1.6 * abs(math.sin(t / 6.0)), 1),
            "mini-pc": round(31.2 + 3.4 * abs(math.cos(t / 4.5)), 1),
        }
        nodes = [
            {**self._map_node(d, *positions[d["id"]]), "sub": subtitles[d["id"]]}
            for d in fleet["devices"]
        ]
        links = [
            {
                "from": "workstation", "to": peer,
                "transport": transport,
                "relay": relay,
                "latency_ms": demo_latency[peer], "latency_updated_at": t,
                "sparkline": _spark(demo_latency[peer]),
            }
            for peer, (transport, relay) in DEMO_PEER_TRANSPORTS.items()
        ]
        return {
            "mode": "demo", "telemetry_label": "Demo",
            "updated_at": fleet["updated_at"], "nodes": nodes, "links": links,
        }

    # --- Live topology: real tailscale status + real measured pings (no simulated waves) ---
    def _tailscale_status_json(self) -> dict[str, Any] | None:
        return read_status()

    def _ping_once(self, ip: str) -> tuple[float | None, str | None]:
        """One real tailscale ping. Returns (rtt_ms, 'direct'|'derp'|None)."""
        if not isinstance(ip, str) or len(ip) > 253:
            return None, None
        if ":" in ip:
            try:
                ipaddress.IPv6Address(ip)
            except ValueError:
                return None, None
            if "%" in ip:
                return None, None
        elif not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9.])?", ip):
            return None, None
        import subprocess
        try:
            proc = subprocess.run(
                [tailscale_cli(), "ping", "-c", "1", "--timeout=2s", ip],
                shell=False, capture_output=True, text=True, timeout=4, check=False,
                env=tailscale_env(),
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            return None, None
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        m = re.search(r"pong from .*? via (.+?) in (\d+(?:\.\d+)?\s*(?:ms|s|us|µs|ns))\b", out)
        if not m:
            return None, None
        rtt = duration_ms(m[2])
        if rtt is None:
            return None, None
        via = m.group(1)
        return rtt, ("derp" if via.upper().startswith("DERP") else "direct")

    def _schedule_pings(self, targets: dict[str, str]) -> None:
        now = time.time()
        with self._ping_lock:
            current = dict(targets)
            self._active_ping_targets = current
            for stale in set(self._ping_targets) | set(self._ping_last) | set(self._ping_hist) | set(self._ping_seq):
                if stale not in current:
                    self._ping_targets.pop(stale, None)
                    self._ping_last.pop(stale, None)
                    self._ping_hist.pop(stale, None)
                    self._ping_seq.pop(stale, None)
                elif self._ping_targets.get(stale) not in (None, current[stale]):
                    self._ping_targets.pop(stale, None)
                    self._ping_last.pop(stale, None)
                    self._ping_hist.pop(stale, None)
            if self._ping_running:
                return
            due_keys = [
                k for k, ip in current.items()
                if self._ping_targets.get(k) != ip or now - self._ping_last.get(k, 0.0) >= 5.0
            ]
            if not due_keys:
                return
            due_keys.sort(key=lambda k: (self._ping_last.get(k, 0.0), self._ping_seq.get(k, 0), k))
            batch = [(k, current[k]) for k in due_keys[:self.PING_BATCH_LIMIT]]
            self._ping_running = True

        def _work() -> None:
            try:
                for key, ip in batch:
                    with self._ping_lock:
                        if self._active_ping_targets.get(key) != ip:
                            continue
                    rtt, _ = self._ping_once(ip)
                    with self._ping_lock:
                        if self._active_ping_targets.get(key) != ip:
                            continue
                        if self._ping_targets.get(key) != ip:
                            self._ping_hist.pop(key, None)
                        self._ping_targets[key] = ip
                        self._ping_last[key] = time.time()
                        self._ping_seq[key] = self._ping_seq.get(key, 0) + 1
                        if rtt is not None:
                            self._ping_hist.setdefault(key, deque(maxlen=20)).append(rtt)
                        else:
                            self._ping_hist.pop(key, None)
            finally:
                with self._ping_lock:
                    self._ping_running = False

        threading.Thread(target=_work, name="nodehq-ping", daemon=True).start()

    def peer_ping(self, device: dict[str, Any]) -> dict[str, Any]:
        """Share the map's recent measurements with cards without starting new probes."""
        now = time.time()
        key = device["id"]
        target_ip = device.get("tailscale_ip") or device.get("ip")
        history, measured_at = [], None
        if device["status"] == "online" and not device["is_self"] and target_ip:
            with self._ping_lock:
                if self._ping_targets.get(key) == target_ip:
                    history = list(self._ping_hist.get(key, []))
                    measured_at = self._ping_last.get(key)
        ms = device["latency_ms"]
        latency_updated_at = device.get("latency_updated_at")
        status = "failed" if measured_at else "no_ping_yet"
        if ms is not None:
            status = "ok"
            if latency_updated_at is None:
                latency_updated_at = round(now, 2)
        elif history and measured_at is not None:
            if 0 <= now - measured_at <= 30:
                ms, status, latency_updated_at = history[-1], "ok", round(measured_at, 2)
            else:
                status, latency_updated_at = "stale", None
        else:
            latency_updated_at = None
        return {
            "latency_ms": ms,
            "latency_updated_at": latency_updated_at,
            "ping_status": status,
            "ping_updated_at": measured_at,
            "sparkline": history,
        }

    def _live_topology(self) -> dict[str, Any]:
        t = time.time()
        raw = self._tailscale_status_json()
        if raw is None:
            self._schedule_pings({})
            return {
                "mode": "live",
                "telemetry_label": "Live",
                "updated_at": round(t, 2),
                "notice": "tailscale CLI unavailable on this host — no live topology",
                "nodes": [],
                "links": [],
            }

        fleet = parse_tailscale_status(
            raw, wol_allowlist=self.settings.wol_allowlist, include_transport=True,
        )

        devices = list(fleet.get("devices") or [])
        hub = next((d for d in devices if d.get("is_self")), None)
        others = [d for d in devices if d is not hub]
        add_host_network(devices)
        self._schedule_pings({
            d["id"]: target_ip for d in others
            if "_transport" in d and d["status"] == "online"
            and d["latency_ms"] is None
            and (target_ip := d.get("tailscale_ip") or d.get("ip"))
        })

        nodes = [self._map_node(hub, 400, 205)] if hub else []
        links = []
        n = len(others)
        for i, d in enumerate(others):
            angle = -math.pi / 2 + (2 * math.pi * i / n) + (math.pi / n if n > 1 else 0)
            ping = self.peer_ping(d)
            d["latency_ms"] = ping["latency_ms"]
            d["latency_updated_at"] = ping["latency_updated_at"]
            nodes.append(self._map_node(d, round(400 + 265 * math.cos(angle)), round(215 + 140 * math.sin(angle))))
            if hub and "_transport" in d and d["status"] != "not_joined":
                transport, relay = d["_transport"]
                links.append({
                    "from": hub["id"], "to": d["id"],
                    "transport": transport, "relay": relay, **ping,
                })
        return {
            "mode": "live",
            "telemetry_label": "Live",
            "updated_at": round(t, 2),
            "nodes": nodes,
            "links": links,
        }


    # --- Model Switcher & Generation Throughput Test ---
    def demo_model(self) -> dict[str, Any]:
        return next(m for m in DEMO_MODELS if m["id"] == self.active_model_id)

    def get_models(self, demo: bool = False) -> dict[str, Any]:
        return {
            "switch_supported": demo,
            "active_model_id": self.active_model_id if demo else None,
            "models": DEMO_MODELS if demo else [],
        }

    def switch_model(self, model_id: str, demo: bool = False) -> dict[str, Any]:
        if not demo:
            return {"ok": False, "message": "Model switching is available only in demo mode"}
        match = next((m for m in DEMO_MODELS if m["id"] == model_id), None)
        if not match:
            raise ValueError(f"Model '{model_id}' is not on the server allowlist")
        self.active_model_id = match["id"]
        return {
            "ok": True,
            "mode": "demo" if demo else "live",
            "active_model": match,
            "message": f"Switched to {match['label']}" + (" (Demo)" if demo else ""),
        }

    def run_speedtest(self, demo: bool = False) -> dict[str, Any]:
        if not self._speed_lock.acquire(blocking=False):
            raise SpeedtestBusyError("A speed test is already running")
        try:
            return self._demo_speedtest() if demo else self._live_speedtest()
        finally:
            self._speed_lock.release()

    def _demo_speedtest(self) -> dict[str, Any]:
        active = self.demo_model()
        base = float(active["est_tps"])
        t = time.time()
        samples = [
            {"sec": i + 1, "tps": round(base + 1.9 * math.sin((i + t) / 2.2) + 0.6 * math.cos(i), 1)}
            for i in range(10)
        ]
        tps_vals = [s["tps"] for s in samples]
        return {
            "ok": True,
            "mode": "demo",
            "telemetry_label": "Demo",
            "model": active["name"],
            "duration_sec": 10,
            "avg_tps": round(sum(tps_vals) / len(tps_vals), 1),
            "peak_tps": round(max(tps_vals), 1),
            "prompt_tps": round(488.4 + 14.0 * math.sin(t), 1),
            "draft_accept_pct": 80.4 if active["id"] == "demo-model-a" else None,
            "tokens_generated": int(round(sum(tps_vals))),
            "samples": samples,
            "completed_at": round(t, 2),
        }


    def _live_speedtest(self) -> dict[str, Any]:
        base = self.llm_base
        if not base:
            raise SpeedtestUnavailableError("No local AI endpoint configured (set LOCAL_LLM_URL); no speed test recorded")
        try:
            return self._live_speedtest_llamacpp()
        except SpeedtestUnavailableError as llama_exc:
            result = self._live_speedtest_ollama(base)
            if result is not None:
                return result
            raise llama_exc

    def _live_speedtest_ollama(self, base: str) -> dict[str, Any] | None:
        """Measure a real Ollama generation via /api/generate. Returns None if this is not an Ollama endpoint."""
        import httpx

        try:
            probe = httpx.get(base + "/api/tags", timeout=3.0)
        except (httpx.HTTPError, OSError):
            return None
        if probe.status_code != 200:
            return None
        try:
            models = [m for m in (probe.json().get("models") or []) if isinstance(m, dict)]
        except ValueError:
            models = []
        selected = models[0] if models else {}
        try:
            ps = httpx.get(base + "/api/ps", timeout=3.0)
            running = [m for m in (ps.json().get("models") or []) if isinstance(m, dict)] if ps.status_code == 200 else []
            if running and (running[0].get("name") or running[0].get("model")):
                selected = running[0]
        except Exception:
            pass
        model = str(selected.get("name") or selected.get("model") or "")
        if not model:
            raise SpeedtestUnavailableError("Ollama has no installed models; no speed test recorded")

        started = time.perf_counter()
        final: dict[str, Any] = {}
        stamp: tuple[int, float, float] | None = None
        try:
            with httpx.Client(timeout=httpx.Timeout(120.0, connect=3.0)) as client:
                with client.stream(
                    "POST",
                    base + "/api/generate",
                    json={
                        "model": model,
                        "prompt": "Write a concise paragraph explaining why local AI models are useful.",
                        "stream": True,
                        "options": {"num_predict": 200},
                    },
                ) as resp:
                    if resp.status_code >= 400:
                        resp.read()
                        raise SpeedtestUnavailableError(
                            f"Ollama at {_llama_host_port(base)} returned HTTP {resp.status_code}; no speed test recorded"
                        )
                    import json as _json
                    for line in resp.iter_lines():
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            obj = _json.loads(line)
                        except _json.JSONDecodeError:
                            continue
                        if isinstance(obj, dict) and obj.get("done") is True:
                            final = obj
                            stamp = measurement_order(), time.time(), time.perf_counter()
                            break
        except SpeedtestUnavailableError:
            raise
        except (httpx.HTTPError, OSError) as exc:
            raise SpeedtestUnavailableError(
                f"Ollama at {_llama_host_port(base)} is unreachable ({exc.__class__.__name__}); no speed test recorded"
            ) from exc

        if stamp is None:
            raise SpeedtestUnavailableError("Incomplete generation stream; no speed test recorded")
        order, completed_at, finished = stamp
        eval_count = int(final.get("eval_count") or 0)
        eval_ns = int(final.get("eval_duration") or 0)
        if eval_count <= 0:
            raise SpeedtestUnavailableError(
                f"Ollama at {_llama_host_port(base)} returned no generated tokens; no speed test recorded"
            )
        gen_tps = eval_count / (eval_ns / 1e9) if eval_ns > 0 else eval_count / max(1e-3, finished - started)
        prompt_n = int(final.get("prompt_eval_count") or 0)
        prompt_ns = int(final.get("prompt_eval_duration") or 0)
        prompt_tps = prompt_n / (prompt_ns / 1e9) if prompt_ns > 0 and prompt_n > 0 else None

        # A tag can be replaced while the stream is closing. Bind the result
        # only to the same running version that was selected before generation.
        digest = str(selected.get("digest") or "")
        identity = ModelId("ollama", "")
        try:
            ps = httpx.get(base + "/api/ps", timeout=3.0)
            running = ps.json().get("models") if ps.status_code == 200 else []
            if (final.get("model") or model) == model and any(
                isinstance(item, dict) and (item.get("name") or item.get("model")) == model
                and str(item.get("digest") or "") == digest for item in running or []
            ):
                identity = ModelId("ollama", model, digest)
        except (httpx.HTTPError, OSError, ValueError, AttributeError, TypeError):
            pass

        return SpeedtestResult({
            "ok": True,
            "mode": "live",
            "telemetry_label": "Live",
            "source": "ollama " + _llama_host_port(base),
            "backend": "ollama",
            "model": model,
            "duration_sec": round(finished - started, 2),
            "avg_tps": round(gen_tps, 1),
            "peak_tps": None,
            "measured_wall_tps": round(eval_count / max(1e-3, finished - started), 1),
            "prompt_tps": round(prompt_tps, 1) if prompt_tps is not None else None,
            "prompt_tokens": prompt_n,
            "draft_accept_pct": None,
            "tokens_generated": eval_count,
            "samples": [],
            "completed_at": round(completed_at, 2),
        }, identity, order)

    def _live_speedtest_llamacpp(self) -> dict[str, Any]:
        """Run a real completion against the configured llama-server and measure it.

        Never returns simulated numbers: raises SpeedtestUnavailableError when the
        local llama-server cannot be reached or returns no generated tokens.
        """
        import httpx
        import json as _json

        base = self.llm_base
        prompt = "Write a concise paragraph explaining how a weather forecast is made."
        n_predict = 300
        timeout = httpx.Timeout(15.0, connect=3.0)

        def metadata(client: httpx.Client) -> tuple[str, dict[str, Any]]:
            try:
                response = client.get(base + "/props", timeout=3.0)
                props = response.json() if response.status_code == 200 else None
                if isinstance(props, dict):
                    return llama_model_path(props), props
            except (httpx.HTTPError, OSError, ValueError):
                pass
            return "", {}

        # Each bucket is measured at its last reported token count. Preserve
        # that event even if a poll runs before the completion is published.
        buckets: dict[int, int] = {}
        sample_stamps: dict[int, tuple[int, float]] = {}
        previous = 0
        increasing = True
        final: dict[str, Any] = {}
        stamp: tuple[int, float, float] | None = None
        try:
            with httpx.Client(timeout=timeout) as client:
                before, initial = metadata(client)
                started = time.perf_counter()
                with client.stream(
                    "POST",
                    base + "/completion",
                    json={
                        "prompt": prompt,
                        "n_predict": n_predict,
                        "stream": True,
                        "cache_prompt": False,
                        "temperature": 0.7,
                    },
                ) as resp:
                    if resp.status_code >= 400:
                        resp.read()
                        raise SpeedtestUnavailableError(
                            f"llama-server at {_llama_host_port(base)} returned HTTP {resp.status_code}"
                        )
                    for line in resp.iter_lines():
                        line = line.strip()
                        if not line:
                            continue
                        if line.startswith("data:"):
                            line = line[5:].strip()
                        try:
                            obj = _json.loads(line)
                        except _json.JSONDecodeError:
                            continue
                        if not isinstance(obj, dict):
                            continue
                        # The final stop event can carry the last tokens_predicted
                        # with empty content. Count it, or samples never reach
                        # predicted_n and peak_tps stays unknown.
                        count = obj.get("tokens_predicted")
                        if not isinstance(count, int) and obj.get("stop") is not True:
                            continue
                        now = time.perf_counter()
                        event = measurement_order(), time.time()
                        if isinstance(count, int):
                            increasing = increasing and count >= previous
                            second = int(now - started) + 1
                            buckets[second] = buckets.get(second, 0) + count - previous
                            sample_stamps[second] = event
                            previous = count
                        if obj.get("stop") is True:
                            final = obj
                            stamp = (*event, now)
                            break
                reported = str(final.get("model_path") or final.get("model") or final.get("model_alias") or "")
                reported = reported.replace("\\", "/")
                model_path, props = reported, initial
                if stamp and before and reported != before:
                    # A short name cannot identify a file across a model switch.
                    # Resolve it only against the same path on both sides of the stream.
                    model_path = ""
                    after, details = metadata(client)
                    alias = initial.get("model_alias")
                    if before == after and (
                        not reported or reported == before.rsplit("/", 1)[-1]
                        or reported == alias == details.get("model_alias")
                    ):
                        model_path, props = before, details
        except SpeedtestUnavailableError:
            raise
        except (httpx.HTTPError, OSError) as exc:
            raise SpeedtestUnavailableError(
                f"llama-server at {_llama_host_port(base)} is unreachable ({exc.__class__.__name__}); no speed test recorded"
            ) from exc

        # Use the stop event before stream cleanup or the optional metadata lookup.
        if stamp is None:
            raise SpeedtestUnavailableError("Incomplete generation stream; no speed test recorded")
        order, completed_at, finished = stamp
        timings = final.get("timings") if isinstance(final.get("timings"), dict) else {}
        predicted_n = int(timings.get("predicted_n") or final.get("tokens_predicted") or previous)
        if predicted_n <= 0:
            raise SpeedtestUnavailableError(
                f"llama-server at {_llama_host_port(base)} returned no generated tokens; no speed test recorded"
            )
        gen_elapsed = max(1e-3, finished - started)
        measured_tps = predicted_n / gen_elapsed
        gen_tps = float(timings.get("predicted_per_second") or measured_tps)
        prompt_tps = timings.get("prompt_per_second")
        prompt_n = int(timings.get("prompt_n") or 0)

        # An aggregate timing alone cannot establish a peak.
        samples = []
        if increasing and previous == predicted_n:
            samples = [{"sec": k, "tps": v} for k, v in buckets.items()]

        draft_acc, draft_n = draft_counts(final)
        draft_pct = round(draft_acc / draft_n * 100.0, 1) if draft_n > 0 else None
        # Ollama-backed GGUF files are named sha256-<digest>; show the friendly name.
        display_path = model_path or reported
        model_name = friendly_model_name(display_path, props) if display_path else ""
        tps_vals = [x["tps"] for x in samples]
        return SpeedtestResult({
            "ok": True,
            "mode": "live",
            "telemetry_label": "Live",
            "source": "llama-server " + _llama_host_port(base),
            "backend": "llama.cpp",
            "model": model_name or "llama-server model",
            "duration_sec": round(finished - started, 2),
            "avg_tps": round(gen_tps, 1),
            "peak_tps": max(tps_vals, default=None),
            "measured_wall_tps": round(measured_tps, 1),
            "prompt_tps": round(float(prompt_tps), 1) if prompt_tps is not None else None,
            "prompt_tokens": prompt_n,
            "draft_accept_pct": draft_pct,
            "tokens_generated": predicted_n,
            "samples": samples,
            "completed_at": round(completed_at, 2),
        }, ModelId("llama.cpp", model_path), order, sample_stamps)

    # --- Allowlisted Services & Blender Render Monitor ---
    def get_blender_status(self, demo: bool = False) -> dict[str, Any]:
        if demo:
            t = time.time()
            total = 120
            done = 48 + (int(t) % 12)
            pct = round((done / total) * 100.0, 1)
            sec_per_frame = 14.2
            eta_sec = int(round((total - done) * sec_per_frame))
            return {
                **progress(t - min(4, self.settings.job_stall_seconds - 1), t, self.settings.job_stall_seconds),
                "mode": "demo",
                "telemetry_label": "Demo",
                "project": "Demo Scene",
                "status": "rendering",
                "frames_done": done,
                "frames_total": total,
                "percent": pct,
                "last_frame_sec": sec_per_frame,
                "eta_seconds": eta_sec,
                "eta_human": f"{eta_sec // 60}m {eta_sec % 60}s",
            }

        if self.settings.blender_render_dir is None:
            return {
                "mode": "live",
                "telemetry_label": "Live",
                "project": "No render configured",
                "status": "idle",
                "frames_done": 0,
                "frames_total": 0,
                "percent": 0.0,
                "last_frame_sec": None,
                "eta_seconds": None,
                "eta_human": "—",
            }

        # Use strictly server-configured dir/log path from env vars
        prog = inspect_render_progress(
            frames_dir=str(self.settings.blender_render_dir),
            total_frames=self.settings.blender_total_frames,
            stale_after_seconds=self.settings.job_stall_seconds,
            log_file=str(self.settings.blender_log_path) if self.settings.blender_log_path else None,
        )
        eta_sec = prog.get("eta_seconds")
        eta_human = f"{int(eta_sec) // 60}m {int(eta_sec) % 60}s" if isinstance(eta_sec, (int, float)) else "—"
        return {
            "mode": "live",
            "telemetry_label": "Live",
            "project": self.settings.blender_render_dir.name,
            **{key: prog[key] for key in ("progress_state", "last_progress_at", "idle_seconds") if key in prog},
            "status": prog.get("status", "idle"),
            "frames_done": prog.get("frames_done", 0),
            "frames_total": prog.get("frames_total", self.settings.blender_total_frames),
            "percent": prog.get("percent", 0.0),
            "last_frame_sec": prog.get("avg_seconds_per_frame"),
            "eta_seconds": eta_sec,
            "eta_human": eta_human,
        }

    def _probe_http_ok(self, url: str) -> bool:
        import httpx
        try:
            return httpx.get(url, timeout=2.0).is_success
        except Exception:
            return False

    def get_services(self, demo: bool = False) -> dict[str, Any]:
        blender = self.get_blender_status(demo=demo)
        if demo:
            local_ai_status = "running"
        else:
            if not self.settings.llama_server_url.strip():
                local_ai_status = "not configured"
            else:
                _base = self.llm_base
                local_ai_status = "running" if (self._probe_http_ok(_base + "/health") or self._probe_http_ok(_base + "/api/tags")) else "unreachable"
        llm_label = "Local AI" if demo else self.settings.local_llm_label
        services = [
            {
                "id": "local-ai",
                "name": f"{llm_label} (llama.cpp / Ollama)",
                "status": local_ai_status,
                "metric": "40.2 tok/s · demo" if demo else (_llama_host_port(self.settings.llama_server_url) if self.settings.llama_server_url.strip() else "Set LOCAL_LLM_URL"),
                "actions": ["restart", "health"] if demo else ["health"],
            }
        ]
        if demo:
            services.append({
                "id": "web-app",
                "name": "Local Web App",
                "status": "running",
                "metric": "Local HTTPS · Ready",
                "actions": ["restart", "health"],
            })
        if demo or self.settings.blender_render_dir is not None:
            services.append({
                "id": "blender-render",
                **{key: blender[key] for key in ("progress_state", "last_progress_at", "idle_seconds") if key in blender},
                "name": f"Blender · {blender['project']}",
                "status": blender["status"],
                "metric": f"{blender['frames_done']}/{blender['frames_total']} ({blender['percent']}%) · ETA {blender['eta_human']}",
                "actions": ["health"],
            })
        services.append({
            "id": "nodehq",
            "name": "NodeHQ Server",
            "status": "running",
            "metric": f"v{__version__}" if demo else f"v{__version__} · {self.settings.host}",
            "actions": ["health"],
        })
        return {"mode": "demo" if demo else "live", "blender": blender, "services": services}

    def trigger_service_action(self, service_id: str, action: str, demo: bool = False) -> dict[str, Any]:
        if service_id not in {"blender-render", "nodehq", "local-ai", "web-app"}:
            raise ValueError("Unknown service")
        if action not in {"health", "restart"}:
            raise ValueError("Unknown service action")
        if action == "restart":
            if not demo:
                return {"ok": False, "message": "Host service restart is unsupported in live mode"}
            if service_id in {"blender-render", "nodehq"}:
                raise ValueError("Restart unavailable for this service")
        service = next((s for s in self.get_services(demo)["services"] if s["id"] == service_id), None)
        if service is None:
            raise ValueError("Unknown service")
        return {"ok": True, "service_id": service_id, "status": service["status"],
                "action": action, "mode": "demo" if demo else "live",
                "message": "Simulated restart" if action == "restart" else service["status"]}

    def wake_device(self, device_id: str, demo: bool = False) -> dict[str, Any]:
        demo = demo or self.settings.demo_mode or self.settings.hosted_demo
        if demo:
            # A dry run needs neither a destination MAC nor a broadcast address.
            if device_id != "windows-pc":
                raise UnknownDeviceError("Unknown demo device")
            result = {"device_id": device_id, "bytes_sent": 0}
        else:
            result = send_wol(device_id=device_id, allowlist=dict(self.settings.wol_allowlist))
        return {
            "ok": True,
            "mode": "demo" if demo else "live",
            "device_id": device_id,
            "packet_bytes": 6 + 16 * 6 if demo else result["bytes_sent"],
            "detail": result,
            "message": f"Magic packet dispatched to {device_id}" + (" (Demo dry-run)" if demo else ""),
        }

    # --- Screen Touch Trackpad Input Bridge ---
    def handle_screen_input(self, payload: dict[str, Any], *, demo: bool) -> dict[str, Any]:
        kind = payload.get("type")
        event_type = kind if isinstance(kind, str) and kind in ALLOWED_INPUT_EVENTS else "invalid"
        if not demo and (self.settings.allow_no_auth or not self.settings.screen_control_enabled):
            raise PermissionError("Enable live screen control with NODEHQ_ENABLE_SCREEN_CONTROL=1")
        with self._state_lock:
            now = time.monotonic()
            while self._input_times and self._input_times[0] <= now - 1:
                self._input_times.popleft()
            if len(self._input_times) >= 30:
                raise ScreenRateLimitError("Screen input rate limit exceeded")
            self._input_times.append(now)

        if event_type == "invalid":
            raise ValueError("Unsupported screen input event")
        event = {"type": kind}
        if kind in {"move", "scroll"}:
            for axis in ("dx", "dy"):
                value = payload.get(axis, 0)
                if type(value) not in {int, float} or not -2000 <= value <= 2000:
                    raise ValueError("Pointer delta out of bounds")
                event[axis] = round(value, 1)
        try:
            applied = not demo and apply_macos_pointer_event(event)
        except OSError:
            applied = False
        message = f"Simulated {kind}" if demo else (
            f"Posted {kind}" if applied else f"Could not post {kind}. Check macOS Accessibility permission."
        )
        return {"ok": demo or applied, "applied": applied, "event": event, "message": message}
