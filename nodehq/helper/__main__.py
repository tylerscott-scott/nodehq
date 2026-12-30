"""Serve a single authenticated snapshot without importing the dashboard."""

from __future__ import annotations

import argparse
import hmac
import io
import json
import os
import secrets
import socket
import socketserver
import stat
import sys
import threading
import time
from collections import OrderedDict
from http.client import HTTPException, HTTPResponse, LineTooLong
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from nodehq import __version__
from nodehq.helper import PORT, address, allowed, current_id, listed_ips, valid_token
from nodehq.helper.metrics import collect


DAEMON_SOCKET = "/var/run/tailscaled.socket" if sys.platform == "darwin" else "/var/run/tailscale/tailscaled.sock"


# Only administrators can create a pipe under this protected prefix.
DAEMON_PIPE = r"\\.\pipe\ProtectedPrefix\Administrators\Tailscale\tailscaled"
STATUS_REQUEST = (b"GET /localapi/v0/status?peers=false HTTP/1.1\r\n"
                  b"Host: local-tailscaled.sock\r\nConnection: close\r\n\r\n")


def _read_status(connection: Any) -> dict[str, Any] | None:
    with HTTPResponse(connection) as response:
        response.begin()
        if response.status != 200:
            return None
        data = response.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            return None
        status = json.loads(data)
        return status if isinstance(status, dict) else None


class _PipeReader:
    """Expose a byte-mode pipe to the standard HTTP response parser."""

    def __init__(self, pipe: io.FileIO) -> None:
        self.pipe = pipe

    def makefile(self, mode: str) -> io.BufferedReader:
        return io.BufferedReader(self.pipe)


def _windows_status() -> dict[str, Any] | None:
    result = None

    def query() -> None:
        nonlocal result
        try:
            # Unbuffered duplex I/O. No seek, filesystem fallback or dev pipes.
            with open(DAEMON_PIPE, "r+b", buffering=0) as pipe:
                if pipe.write(STATUS_REQUEST) == len(STATUS_REQUEST):
                    result = _read_status(_PipeReader(pipe))
        except (OSError, HTTPException, ValueError, RecursionError):
            return

    # This is a one-shot startup check. A stalled pipe must not hang startup.
    worker = threading.Thread(target=query, daemon=True)
    worker.start()
    worker.join(timeout=2)
    return None if worker.is_alive() else result


def _local_status() -> dict[str, Any] | None:
    """Ask only the local daemon, without subprocesses, DNS or HTTP proxies."""
    if sys.platform == "win32":
        return _windows_status()
    if os.name != "posix" or not hasattr(socket, "AF_UNIX"):
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as local:
            local.settimeout(2)
            local.connect(DAEMON_SOCKET)
            local.sendall(STATUS_REQUEST)
            return _read_status(local)
    except (OSError, HTTPException, ValueError, RecursionError):
        return None


def _check_bind(host: str) -> None:
    ip = address(host)
    if ip.is_loopback:
        return
    if not allowed(ip):
        raise ValueError("Refusing bind outside loopback or Tailscale")
    status = _local_status() or {}
    local = status.get("Self")
    if (status.get("BackendState") != "Running" or status.get("TUN") is not True
            or not isinstance(local, dict) or not current_id(local) or ip not in listed_ips(local)):
        raise ValueError("Cannot verify this bind with the local Tailscale daemon. Use loopback")


class _HeaderReader:
    """Bound the entire header block while the stdlib reads individual lines."""

    def __init__(self, source: io.BufferedIOBase) -> None:
        self.source = source
        self.remaining = 16 * 1024

    def readline(self, limit: int) -> bytes:
        line = self.source.readline(min(limit, self.remaining + 1))
        self.remaining -= len(line)
        if self.remaining < 0:
            raise LineTooLong("headers")  # BaseHTTPRequestHandler returns 431.
        return line


class MetricsHandler(BaseHTTPRequestHandler):
    server: MetricsServer
    timeout = 3

    def parse_request(self) -> bool:
        source = self.rfile
        self.rfile = _HeaderReader(source)
        try:
            return super().parse_request()
        finally:
            self.rfile = source

    def handle(self) -> None:
        # A socket inactivity timeout alone can be reset by a trickle of bytes.
        self.deadline = time.monotonic() + self.timeout
        deadline = threading.Timer(self.timeout, self._expire)
        deadline.start()
        try:
            super().handle()
        finally:
            deadline.cancel()

    def _expire(self) -> None:
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # The handler already closed the connection.

    def log_message(self, format: str, *args: Any) -> None:
        # Even invalid request lines may contain credentials.
        pass

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self.send_response_only(405 if code == 501 else code)
        if code == 501:
            self.send_header("Allow", "GET")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        if self.path != "/metrics":
            self.send_error(404)
            return
        headers = self.headers.get_all("Authorization", [])
        if len(headers) != 1 or not hmac.compare_digest(
            headers[0].encode("latin-1"), self.server.authorization
        ):
            self.send_error(401)
            return
        # Older dashboards require the exact original v1 field set.
        network = self.headers.get("X-NodeHQ-Network") == "1"
        data = json.dumps(collect(deadline=self.deadline, network=network, hardware=self.headers.get("X-NodeHQ-Hardware") == "1"), allow_nan=False).encode("ascii")
        self.send_response_only(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


class MetricsServer(socketserver.ThreadingTCPServer):
    # TCPServer avoids HTTPServer's hostname lookup at bind time.
    max_handlers = 8
    max_per_source = 2
    starts_per_second = 16
    daemon_threads = True
    allow_reuse_address = os.name == "posix"

    def __init__(self, host: str, port: int, token: str, *, allow_public: bool = False):
        ip = address(host)
        if allow_public:
            raise ValueError("Public binds are disabled")
        _check_bind(host)
        self._admission = threading.Lock()
        self._active: dict[str, int] = {}
        self._starts: OrderedDict[str, tuple[float, int]] = OrderedDict()
        if not valid_token(token):
            raise ValueError("Invalid helper token")
        self.address_family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        self.authorization = f"Bearer {token}".encode("ascii")
        super().__init__((str(ip), port), MetricsHandler)

    def _admit(self, source: str) -> bool:
        with self._admission:
            if (self._active.get(source, 0) >= self.max_per_source
                    or sum(self._active.values()) >= self.max_handlers):
                return False
            now = time.monotonic()
            start, count = self._starts.get(source, (now, 0))
            if now - start >= 1:
                start, count = now, 0
            if count >= self.starts_per_second:
                return False
            self._starts[source] = start, count + 1
            self._starts.move_to_end(source)
            if len(self._starts) > 256:
                self._starts.popitem(last=False)
            self._active[source] = self._active.get(source, 0) + 1
            return True

    def _release(self, source: str) -> None:
        with self._admission:
            self._active[source] -= 1
            if not self._active[source]:
                del self._active[source]

    def process_request(self, request: socket.socket, client_address: Any) -> None:
        if not self._admit(client_address[0]):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._release(client_address[0])
            raise

    def process_request_thread(self, request: socket.socket, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release(client_address[0])

    def handle_error(self, request: socket.socket, client_address: Any) -> None:
        # Never log a client address or untrusted input on disconnect.
        pass


def token_path() -> Path:
    if sys.platform == "win32":
        root = Path(os.getenv("APPDATA") or Path.home() / "AppData/Roaming")
    elif sys.platform == "darwin":
        root = Path.home() / "Library/Application Support"
    else:
        root = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
    return root / "nodehq" / "helper.key"


def load_token(*, create: bool = False) -> str:
    token = os.getenv("NODEHQ_HELPER_TOKEN")
    if token is None:
        path = token_path()
        if create:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                fd = _open_private(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, "w", encoding="ascii") as out:
                    out.write(secrets.token_urlsafe(32))
        with open(path, "rb", opener=_open_private) as source:
            # Allow a 256-byte key plus CRLF, never just a valid prefix.
            token = source.read(259).decode("ascii").removesuffix("\n").removesuffix("\r")
    if not valid_token(token):
        raise ValueError("Expected 32–256 printable ASCII characters without spaces")
    return token


def _open_private(path: str, flags: int) -> int:
    if sys.platform == "win32":
        from nodehq.helper.windows_key import open_key

        fd = open_key(Path(path), bool(flags & os.O_CREAT))
    else:
        # Check the same directory descriptor used to create or open the key.
        directory = os.open(Path(path).parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            parent = os.fstat(directory)
            if parent.st_uid not in (0, os.getuid()) or (
                parent.st_mode & 0o022 and not parent.st_mode & stat.S_ISVTX
            ):
                raise ValueError("Use a private helper.key directory")
            fd = os.open(Path(path).name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
        finally:
            os.close(directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (os.name == "posix" and (
            info.st_uid != os.getuid() or info.st_mode & 0o077
        )):
            raise ValueError("Use a private helper.key file owned by you (mode 0600)")
        return fd
    except BaseException:
        os.close(fd)
        raise


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse errors can echo arbitrary arguments. Only show safe guidance.
        self.exit(2, f"Invalid arguments. See {self.prog} --help.\n{self.epilog}\n")


def main(argv: list[str] | None = None) -> None:
    parser = Parser(prog="nodehq-helper", description="Share read-only device metrics.",
                    epilog="Examples: nodehq-helper pair | nodehq-helper serve --dry-run")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    pair = commands.add_parser("pair", help="Create or show the private token",
                               description="Print the current token. Create it only when missing.",
                               epilog="Examples: nodehq-helper pair | nodehq-helper pair --dry-run")
    pair.add_argument("--dry-run", action="store_true", help="Explain pairing without writing or showing a token")
    serve = commands.add_parser("serve", help="Serve GET /metrics", allow_abbrev=False,
                                description="Use NODEHQ_HELPER_TOKEN or run nodehq-helper pair first.",
                                epilog="Examples: nodehq-helper serve | nodehq-helper serve --bind 100.64.10.12")
    serve.add_argument("--bind", default="127.0.0.1", help="Loopback or Tailscale IP (default 127.0.0.1)")
    serve.add_argument("--port", type=int, default=PORT, help=f"Listening port (default {PORT})")
    serve.add_argument("--allow-public", action="store_true", help=argparse.SUPPRESS)
    serve.add_argument("--dry-run", action="store_true", help="Validate and print the bind without serving")
    args = parser.parse_args(argv)
    if args.command == "serve":
        try:
            ip = address(args.bind)
        except ValueError:
            serve.exit(2, f"Use a numeric IP or localhost.\n{serve.epilog}\n")
        if not 1 <= args.port <= 65535:
            serve.exit(2, "Port must be 1–65535. Example: nodehq-helper serve --port 8841\n")
        if args.allow_public:
            serve.exit(2, "Warning: public binds are disabled. Use loopback with Tailscale Serve.\n")
        if not allowed(ip) or args.dry_run:
            try:
                _check_bind(args.bind)
            except ValueError as exc:
                serve.exit(2, f"{exc}.\n{serve.epilog}\n")
        url = f"http://{f'[{ip}]' if ip.version == 6 else ip}:{args.port}/metrics"
        if args.dry_run:
            print(f"Would serve {url}")
            return
    elif args.dry_run:
        print("Would reuse the current token or create a private helper.key.")
        return

    try:
        token = load_token(create=args.command == "pair")
    except (OSError, ValueError):
        parser.exit(2, "Missing or invalid private token. Check helper.key permissions (user only) or "
                       "NODEHQ_HELPER_TOKEN. Example: nodehq-helper pair\n")
    if args.command == "pair":
        print(token)
        return
    try:
        with MetricsServer(str(ip), args.port, token) as server:
            print(f"Serving {url}", flush=True)
            server.serve_forever()
    except ValueError as exc:
        serve.exit(2, f"{exc}.\n{serve.epilog}\n")
    except OSError:
        serve.exit(1, "Cannot listen. Check the local IP and port. Example: nodehq-helper serve --port 8842\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
