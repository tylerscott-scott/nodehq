"""Serve a single authenticated snapshot without importing the dashboard."""

from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import socket
import socketserver
import stat
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from nodehq import __version__
from nodehq.helper import PORT, address, allowed, valid_token
from nodehq.helper.metrics import collect


class MetricsHandler(BaseHTTPRequestHandler):
    server: MetricsServer
    timeout = 3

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
        data = json.dumps(collect(), allow_nan=False).encode("ascii")
        self.send_response_only(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


class MetricsServer(socketserver.ThreadingTCPServer):
    # TCPServer avoids HTTPServer's hostname lookup at bind time.
    daemon_threads = True
    allow_reuse_address = os.name == "posix"

    def __init__(self, host: str, port: int, token: str, *, allow_public: bool = False):
        ip = address(host)
        if not allowed(ip) and not allow_public:
            raise ValueError("Use a loopback or Tailscale IP")
        if not valid_token(token):
            raise ValueError("Invalid helper token")
        self.address_family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        self.authorization = f"Bearer {token}".encode("ascii")
        super().__init__((str(ip), port), MetricsHandler)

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
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, "w", encoding="ascii") as out:
                    out.write(secrets.token_urlsafe(32))
        with open(path, "r", encoding="ascii", opener=_open_private) as source:
            token = source.read(258).strip()
    if not valid_token(token):
        raise ValueError("Expected 32–256 printable ASCII characters without spaces")
    return token


def _open_private(path: str, flags: int) -> int:
    fd = os.open(path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or (os.name == "posix" and (
        info.st_uid != os.getuid() or info.st_mode & 0o077
    )):
        os.close(fd)
        raise ValueError("Use a private helper.key file owned by you (mode 0600)")
    return fd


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
    serve.add_argument("--allow-public", action="store_true", help="Allow an unsafe non-tailnet bind")
    serve.add_argument("--dry-run", action="store_true", help="Validate and print the bind without serving")
    args = parser.parse_args(argv)
    if args.command == "serve":
        try:
            ip = address(args.bind)
        except ValueError:
            serve.exit(2, f"Use a numeric IP or localhost.\n{serve.epilog}\n")
        if not 1 <= args.port <= 65535:
            serve.exit(2, "Port must be 1–65535. Example: nodehq-helper serve --port 8841\n")
        if not allowed(ip):
            if not args.allow_public:
                serve.exit(2, f"Refusing bind outside loopback or Tailscale.\n{serve.epilog}\n")
            print("Warning: unsafe bind. HTTP exposes credentials outside a trusted network.", file=sys.stderr)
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
        parser.exit(2, "Missing or invalid private token. Check helper.key permissions (0600) or "
                       "NODEHQ_HELPER_TOKEN. Example: nodehq-helper pair\n")
    if args.command == "pair":
        print(token)
        return
    try:
        with MetricsServer(str(ip), args.port, token, allow_public=args.allow_public) as server:
            print(f"Serving {url}", flush=True)
            server.serve_forever()
    except OSError:
        serve.exit(1, "Cannot listen. Check the local IP and port. Example: nodehq-helper serve --port 8842\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
