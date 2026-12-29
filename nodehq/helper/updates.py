"""Read-only local update hints. No shell, package scans or registry requests."""

from __future__ import annotations

import ctypes
import json
import os
import plistlib
import re
import shutil
import socket
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, wait
from datetime import datetime, timezone
from http.client import HTTPException, HTTPResponse
from pathlib import Path
from typing import Any

TTL = 15 * 60
TIMEOUT = 1.5
DISTROS = {
    "ubuntu": "Ubuntu", "debian": "Debian", "fedora": "Fedora", "arch": "Arch Linux",
    "alpine": "Alpine Linux", "rhel": "Red Hat Enterprise Linux", "rocky": "Rocky Linux",
    "linuxmint": "Linux Mint", "raspbian": "Raspberry Pi OS", "centos": "CentOS",
    "opensuse-leap": "openSUSE Leap", "amzn": "Amazon Linux", "almalinux": "AlmaLinux",
}
OS_NAMES = {*DISTROS.values(), "Linux", "macOS", "Windows", "iOS", "iPadOS", "Android", "FreeBSD"}
OS_VERSION = re.compile(r"[0-9]{1,5}(?:\.[0-9]{1,5}){0,3}(?: LTS)?")
CLIENT_VERSION = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,5}")


def _read(path: str) -> bytes:
    try:
        with Path(path).open("rb") as source:
            return source.read(256 * 1024)
    except OSError:
        return b""


def _plist(path: str) -> dict[str, Any]:
    try:
        data = plistlib.loads(_read(path))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def linux_pending(text: str) -> int | None:
    # Do not count the separate security subset a second time.
    match = re.search(r"^[ \t]*([0-9]{1,6}) (?:updates?|packages?) can be "
                      r"(?:applied|updated|installed)(?: immediately)?[. \t]*$", text, re.M | re.I)
    return int(match[1]) if match else None


def mac_pending(cache: dict[str, Any]) -> int | None:
    count = cache.get("LastUpdatesAvailable")
    if type(count) is int and 0 <= count < 1_000_000:
        return count
    items = cache.get("RecommendedUpdates")
    return len(items) if isinstance(items, list) and all(isinstance(i, dict) for i in items) else None


def _os_info() -> dict[str, Any]:
    name = version = pending = None
    if sys.platform.startswith("linux"):
        raw = _read("/etc/os-release") or _read("/usr/lib/os-release")
        fields = {}
        for line in raw.decode(errors="replace").splitlines():
            key, _, value = line.partition("=")
            fields[key] = value.strip('"\'')
        name = DISTROS.get(fields.get("ID", ""), "Linux")
        # VERSION_ID omits Ubuntu's point release. Never forward arbitrary release strings.
        match = OS_VERSION.match(fields.get("VERSION", "")) if name == "Ubuntu" else None
        version = match[0] if match else fields.get("VERSION_ID")
        pending = linux_pending(_read("/var/lib/update-notifier/updates-available").decode(errors="replace"))
    elif sys.platform == "darwin":
        name = "macOS"
        version = _plist("/System/Library/CoreServices/SystemVersion.plist").get("ProductVersion")
        pending = mac_pending(_plist("/Library/Preferences/com.apple.SoftwareUpdate.plist"))
    elif sys.platform == "win32":
        name = "Windows"
        info = sys.getwindowsversion()
        version = "11" if info.major == 10 and info.build >= 22000 and info.product_type == 1 else str(info.major)
    if not isinstance(version, str) or not OS_VERSION.fullmatch(version):
        version = None
    return {"name": name, "version": version, "pending_updates": pending}


def _boot() -> float | None:
    if sys.platform.startswith("linux"):
        uptime = float(_read("/proc/uptime").split()[0])
        return time.time() - uptime
    if sys.platform == "darwin":
        tv = (ctypes.c_long * 2)()
        size = ctypes.c_size_t(ctypes.sizeof(tv))
        if not ctypes.CDLL(None).sysctlbyname(b"kern.boottime", ctypes.byref(tv), ctypes.byref(size), None, 0):
            return float(tv[0])
    if sys.platform == "win32":
        ticks = ctypes.windll.kernel32.GetTickCount64
        ticks.restype = ctypes.c_uint64
        return time.time() - ticks() / 1000
    return None


def _reboot_required() -> bool | None:
    if sys.platform.startswith("linux"):
        try:
            Path("/var/run/reboot-required").stat()
            return True
        except FileNotFoundError:
            return False
        except OSError:
            pass
    return None


def _version(value: Any) -> str | None:
    if isinstance(value, str):
        match = re.fullmatch(r"v?(" + CLIENT_VERSION.pattern + r")(?:[-+][a-zA-Z0-9.+_-]+)?", value.strip())
        if match:
            return match[1]
    return None


def tailscale_info(node: dict[str, Any], status: dict[str, Any] | None = None) -> dict[str, Any]:
    """Only Self may use the top-level daemon version and ClientVersion advice."""
    host = node.get("Hostinfo") or node.get("HostInfo")
    sources = [node, host if isinstance(host, dict) else {}, status or {}]
    version = next((v for src in sources for key in ("TailscaleVersion", "Version", "IPNVersion")
                    if (v := _version(src.get(key)))), None)
    flag = latest = None
    for src in sources:
        client = src.get("ClientVersion")
        client = client if isinstance(client, dict) else {}
        flag = next((v for v in (src.get("UpdateAvailable"), client.get("UpdateAvailable"))
                     if type(v) is bool), None)
        if flag is None and client.get("RunningLatest") is True:
            flag = False
        if client.get("UrgentSecurityUpdate") is True:
            flag = True
        latest = _version(client.get("LatestVersion")) or _version(src.get("LatestVersion"))
        if flag is not None or latest:
            break
    if flag is None and version and latest:
        flag = tuple(map(int, version.split("."))) < tuple(map(int, latest.split(".")))
    return {"version": version, "update_available": flag}


def _tailscale() -> dict[str, Any]:
    # Reuse the helper's local-only, peers=false daemon reader, including its Windows pipe.
    from nodehq.helper.__main__ import _local_status

    status = _local_status() or {}
    return tailscale_info(status.get("Self") or {}, status)


def _docker_body(conn: Any, deadline: float) -> bytes | None:
    with HTTPResponse(conn) as response:
        response.begin()
        if response.status == 400:
            return None
        if response.status != 200:
            raise ValueError
        limit = 2 * 1024 * 1024
        body = response.read(limit + 1)
        if len(body) > limit or time.monotonic() > deadline:
            raise ValueError
        return body


def _docker_pipe(request: bytes, deadline: float) -> bytes | None:
    import _winapi
    import msvcrt
    from nodehq.helper.__main__ import _PipeReader

    # SECURITY_SQOS_PRESENT | SECURITY_ANONYMOUS prevents a pipe server
    # from impersonating the helper. Never use a network pipe.
    handle = _winapi.CreateFile(r"\\.\pipe\docker_engine", 0xC0000000, 0, 0, 3, 0x00100000, 0)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except OSError:
        _winapi.CloseHandle(handle)
        raise
    with os.fdopen(fd, "r+b", buffering=0) as pipe:
        if pipe.write(request) != len(request):
            raise OSError
        return _docker_body(_PipeReader(pipe), deadline)


def _docker_request(request: bytes, deadline: float) -> bytes | None:
    # The helper must never spawn a CLI. Ignore remote contexts and proxy variables.
    if time.monotonic() >= deadline:
        raise TimeoutError
    if sys.platform == "win32":
        return _docker_pipe(request, deadline)
    path = Path("/var/run/docker.sock")
    if not path.exists():
        path = (Path.home() / ".docker/run/docker.sock" if sys.platform == "darwin"
                else Path(f"/run/user/{os.getuid()}/docker.sock"))
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(max(0, deadline - time.monotonic()))
        conn.connect(str(path))
        conn.sendall(request)
        return _docker_body(conn, deadline)


def _docker_get(resource: str, deadline: float) -> list[dict[str, Any]]:
    # Older engines reject newer version prefixes with 400. Retry only those
    # two fixed list requests at the daemon's default version, within budget.
    for prefix in ("/v1.44", ""):
        request = f"GET {prefix}/{resource}/json HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
        body = _docker_request(request.encode("ascii"), deadline)
        if body is not None:
            break
    else:
        raise ValueError
    records = json.loads(body)
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise ValueError
    return records


def docker_summary() -> dict[str, int | None] | None:
    deadline = time.monotonic() + TIMEOUT
    if not shutil.which("docker"):
        return None
    try:
        containers = _docker_get("containers", deadline)  # default is running only
        ids = {row.get("ImageID") for row in containers}
        now = time.time()
        images = _docker_get("images", deadline) if ids and all(ids) else []
        dates = {i["Id"]: i["Created"] for i in images
                 if i.get("Id") in ids and type(i.get("Created")) is int and 0 < i["Created"] <= now}
        age = int((now - min(dates.values())) / 86400) if dates and dates.keys() == ids else None
        return {"running": len(containers), "oldest_image_age_days": age}
    except (OSError, HTTPException, TypeError, ValueError, RecursionError):
        return None


class Probe:
    """Cache failures too. Never queue work behind a stalled file, pipe or socket."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.job: Future[Any] | None = None
        self.started = 0.0

    def start(self, read: Callable[[], Any]) -> Future[Any]:
        with self.lock:
            now = time.monotonic()
            if self.job is not None and (not self.job.done() or now - self.started < TTL):
                return self.job
            self.started = now
            self.job = job = Future()

            def run() -> None:
                try:
                    value = read()
                except Exception:
                    value = None
                job.set_result(value if time.monotonic() - now <= TIMEOUT else None)

            try:
                threading.Thread(target=run, daemon=True).start()
            except RuntimeError:
                job.set_result(None)
            return job


_probes = {name: Probe() for name in ("os", "tailscale", "containers", "boot", "reboot")}


def collect_updates(timeout: float = 0.1) -> dict[str, Any]:
    readers = {"os": _os_info, "tailscale": _tailscale, "containers": docker_summary,
               "boot": _boot, "reboot": _reboot_required}
    jobs = {name: _probes[name].start(read) for name, read in readers.items()}
    now = time.monotonic()
    pending = [job for name, job in jobs.items() if not job.done() and now - _probes[name].started < TIMEOUT]
    if pending:
        wait(pending, timeout=max(0, min(timeout, TIMEOUT)))
    values = {name: job.result() if job.done() else None for name, job in jobs.items()}
    boot = values["boot"]
    now = time.time()
    if boot is not None and not 0 < boot <= now:
        boot = None
    return {
        "os": values["os"] or {"name": None, "version": None, "pending_updates": None},
        "tailscale": values["tailscale"] or tailscale_info({}),
        "containers": values["containers"],
        "boot_time": datetime.fromtimestamp(boot, timezone.utc).isoformat(timespec="seconds") if boot else None,
        "uptime_seconds": int(now - boot) if boot else None,
        "reboot_required": values["reboot"],
    }
