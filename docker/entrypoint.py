"""Container entrypoint that keeps NodeHQ on loopback inside Docker.

Compose publishes the bridge listener on host loopback. Only the bridge
gateway may forward traffic to the app, which checks live credentials and
handles local Demo requests as usual.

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


def _gateway(routes: str) -> str:
    """Read Docker's IPv4 default gateway from the Linux routing table."""
    for row in routes.splitlines()[1:]:
        fields = row.split()
        if (len(fields) >= 8 and fields[1] == fields[7] == "00000000"
                and int(fields[3], 16) & 3 == 3 and fields[2] != "00000000"):
            return socket.inet_ntoa(int(fields[2], 16).to_bytes(4, sys.byteorder))
    raise SystemExit("Docker forwarding requires a bridge gateway.")


def _forward(server: socket.socket, gateway: str) -> None:
    while True:
        client, peer = server.accept()
        # Never turn another container into a trusted loopback peer.
        if peer[0] != gateway:
            client.close()
            continue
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

    gateway = _gateway(Path("/proc/net/route").read_text())
    # A UDP connect selects the local bridge address without sending a packet.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        route.connect((gateway, PUBLIC_PORT))
        address = route.getsockname()[0]
    server = socket.create_server((address, PUBLIC_PORT), backlog=128)

    env = dict(os.environ)
    env["NODEHQ_HOST"] = "127.0.0.1"
    env["NODEHQ_PORT"] = str(INTERNAL_PORT)
    child = subprocess.Popen(["nodehq"], env=env)

    def stop(signum, _frame):
        child.send_signal(signum)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    threading.Thread(target=_forward, args=(server, gateway), daemon=True).start()
    sys.exit(child.wait())


if __name__ == "__main__":
    main()
