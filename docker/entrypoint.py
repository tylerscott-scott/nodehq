"""Container entrypoint that keeps NodeHQ on loopback inside Docker.

Docker delivers published-port traffic from the bridge gateway, not from
127.0.0.1, and NodeHQ only trusts loopback peers (Tailscale Serve forwarding and
the no-auth Demo preview both require one). So NodeHQ keeps its normal loopback
bind on an internal port, and a small TCP forwarder listens on 0.0.0.0:8840 and
connects to NodeHQ from 127.0.0.1. Compose publishes 8840 only on the host's
loopback address.

Set NODEHQ_DOCKER_FORWARD=0 to skip the forwarder and run NodeHQ directly.
Use import-devices to seed the volume from stdin instead of a legacy bind.
Other commands (for example `nodehq init` or `--help`) run unchanged.
"""

import json
import os
from pathlib import Path
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading

PUBLIC_PORT = 8840
INTERNAL_PORT = 18840
LEGACY_DEVICES = Path("/app/devices.local.json")


def _import_devices(target: Path, *, stdin: bool = False) -> None:
    """Publish a complete, private file once, even if two containers start together."""
    if target.exists() and not stdin:
        return
    try:
        if stdin:
            data = sys.stdin.buffer.read()
        else:
            try:
                mode = LEGACY_DEVICES.stat().st_mode
            except FileNotFoundError:
                print("No device configuration found. For a 1.2 upgrade, import devices.local.json "
                      "before saving settings. See README > Docker.", file=sys.stderr)
                return
            if not stat.S_ISREG(mode):
                raise ValueError
            data = LEGACY_DEVICES.read_bytes()
        if not isinstance(json.loads(data.decode("utf-8")), dict):
            raise ValueError
        with tempfile.NamedTemporaryFile(dir=target.parent) as staging:
            staging.write(data)
            staging.flush()
            try:
                os.link(staging.name, target)
            except FileExistsError:
                if stdin:
                    raise SystemExit("Device configuration already exists. Nothing was overwritten.")
                # A concurrent import or settings save won.
    except (OSError, ValueError) as error:
        raise SystemExit("Cannot import devices.local.json. Check file access and JSON, "
                         "or use the stdin import in README > Docker.") from error


def _pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for sock, how in ((dst, socket.SHUT_WR), (src, socket.SHUT_RD)):
            try:
                sock.shutdown(how)
            except OSError:
                pass


def _handle(client: socket.socket) -> None:
    try:
        upstream = socket.create_connection(("127.0.0.1", INTERNAL_PORT), timeout=5)
    except OSError:
        client.close()
        return
    client.settimeout(None)
    upstream.settimeout(None)
    threading.Thread(target=_pipe, args=(client, upstream), daemon=True).start()
    _pipe(upstream, client)
    client.close()
    upstream.close()


def _forward() -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", PUBLIC_PORT))
    server.listen(128)
    while True:
        client, _ = server.accept()
        threading.Thread(target=_handle, args=(client,), daemon=True).start()


def main() -> None:
    args = sys.argv[1:] or ["nodehq"]
    target = os.environ.get("NODEHQ_DEVICES_FILE")
    if args == ["import-devices"]:
        if not target:
            raise SystemExit("Set NODEHQ_DEVICES_FILE to the volume file first.")
        _import_devices(Path(target), stdin=True)
        return
    if args == ["nodehq"] and target:
        _import_devices(Path(target))
    passthrough = (
        args[0] != "nodehq"
        or len(args) > 1
        or os.environ.get("NODEHQ_DOCKER_FORWARD", "1") == "0"
    )
    if passthrough:
        os.execvp(args[0], args)
        return

    env = dict(os.environ)
    env["NODEHQ_HOST"] = "127.0.0.1"
    env["NODEHQ_PORT"] = str(INTERNAL_PORT)
    child = subprocess.Popen(["nodehq"], env=env)

    def stop(signum, _frame):
        child.send_signal(signum)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    threading.Thread(target=_forward, daemon=True).start()
    sys.exit(child.wait())


if __name__ == "__main__":
    main()
