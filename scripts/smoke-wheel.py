"""Run with the installed wheel's interpreter from outside the checkout."""

import json
import os
from importlib.metadata import metadata
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import nodehq


def static_files(package: Path) -> set[Path]:
    root = package / "static"
    assert root.is_dir(), root
    return {file.relative_to(root) for file in root.rglob("*") if file.is_file()}


def main() -> None:
    assert Path(nodehq.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
    checkout = Path(os.environ.get("GITHUB_WORKSPACE") or Path(__file__).resolve().parent.parent)
    expected = static_files(checkout / "nodehq")
    actual = static_files(Path(nodehq.__file__).resolve().parent)
    assert actual == expected, f"Missing {sorted(expected - actual)}, extra {sorted(actual - expected)}"
    print(f"Wheel matches all {len(actual)} checkout static files.")
    installed = metadata("nodehq")
    assert installed["Name"] == "nodehq" and installed["Version"] == nodehq.__version__
    console_script = Path(sys.executable).with_name("nodehq")
    subprocess.run([console_script, "--help"], check=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {**os.environ, "NODEHQ_PORT": str(port), "NODEHQ_DEMO": "1", "NODEHQ_ALLOW_NO_AUTH": "1"}
    refused = subprocess.run(
        [sys.executable, "-m", "nodehq"], env={**env, "NODEHQ_DEMO": "0"},
        timeout=10, capture_output=True, text=True,
    )
    assert refused.returncode != 0 and "NODEHQ_DEMO=1" in refused.stderr
    server = subprocess.Popen([console_script], env=env)
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            if server.poll() is not None:
                raise RuntimeError(f"NodeHQ exited with status {server.returncode}")
            try:
                with urlopen(url + "/api/meta", timeout=1) as response:
                    assert json.load(response)["demo_mode"] is True
                break
            except URLError:
                time.sleep(0.1)
        else:
            raise RuntimeError("NodeHQ did not start")
        with urlopen(url + "/", timeout=5) as response:
            assert b"NodeHQ" in response.read()
        for asset in ("app.js", "qr.js", "sha256.js", "styles.css", "devices/ipad.png", "wallpapers/glacier-blue.jpg"):
            with urlopen(url + "/static/" + asset, timeout=5) as response:
                assert response.status == 200 and response.read(1)
        for headers in ({"Tailscale-User-Login": "test@example.invalid"}, {"Host": "node.example.ts.net"}):
            try:
                with urlopen(Request(url + "/api/meta", headers=headers), timeout=5):
                    raise AssertionError("Preview accepted a proxied request")
            except HTTPError as exc:
                assert exc.code == 403
        print("Installed wheel served the dashboard, metadata, scripts, stylesheet and artwork.")
    finally:
        server.terminate()
        server.wait(timeout=10)


if __name__ == "__main__":
    main()
