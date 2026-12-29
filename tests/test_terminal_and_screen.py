from __future__ import annotations

import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient

from nodehq.main import create_app

_HOST_POPEN = subprocess.Popen


def test_terminal_rest_and_websocket_sandbox(client: TestClient) -> None:
    r = client.get("/api/terminal/sessions")
    assert r.status_code == 200
    assert r.json()["mode"] == "sandbox"
    session, = r.json()["sessions"]
    assert (session["name"], session["windows"], session["cwd"]) == ("host", 1, os.getcwd())

    with client.websocket_connect("ws://localhost/ws/terminal", headers={"Origin": "http://localhost"}) as ws:
        attached = ws.receive_json()
        assert attached["type"] == "attached"
        assert attached["session"] == "host"
        assert all("llama-status" not in line for line in attached["lines"])
        ws.send_json({"type": "input", "data": "pwd"})
        assert ws.receive_json()["lines"] == [attached["cwd"]] == [os.getcwd()]

        ws.send_json({"type": "input", "data": "echo hello-nodehq"})
        out = ws.receive_json()
        assert out["type"] == "output"
        assert out["lines"] == ["hello-nodehq"]

        ws.send_json({"type": "input", "data": "tmux ls"})
        assert ws.receive_json()["lines"] == [
            "tmux is not used in sandbox mode. Set TERMINAL_MODE=tmux for host sessions."
        ]

        # Non-dict JSON payload safely returns error instead of crashing
        ws.send_text("[1, 2, 3]")
        err = ws.receive_json()
        assert err["type"] == "error"


def test_screen_info_and_snapshot_png(client: TestClient) -> None:
    info = client.get("/api/screen/info?demo=1")
    assert info.status_code == 200
    assert info.json()["mode"] == "demo"

    snap = client.get("/api/screen/snapshot?demo=1")
    assert snap.status_code == 200
    assert snap.headers["content-type"] == "image/png"
    assert snap.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_default_audit_log_records_actor_and_result(settings, tmp_path, monkeypatch, capsys):
    import json
    import stat

    monkeypatch.setattr("nodehq.services.v2_hub.apply_macos_pointer_event", lambda event: True)
    cfg = replace(settings, screen_control_enabled=True)
    private_text = "must never enter the log"
    with TestClient(create_app(cfg), base_url="http://localhost", client=("127.0.0.1", 9000),
                    headers={"Authorization": "Bearer " + cfg.api_token}) as client:
        assert client.post("/api/screen/input", json={"type": "click", "text": private_text}).is_success
        assert client.post("/api/screen/input", json={"type": "key", "key": private_text}).status_code == 400
    path = tmp_path / "audit.jsonl"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    content = path.read_text()
    lines = [json.loads(line) for line in content.splitlines()]
    assert [(e["actor"], e["peer"], e["event"], e["result"]) for e in lines] == [
        ("token", "127.0.0.1", "screen.input", "posted"),
        ("token", "127.0.0.1", "screen.input", "rejected"),
    ]
    assert content in capsys.readouterr().err
    assert private_text not in content and cfg.api_token not in content


def test_live_snapshot_concurrency_and_rate_limit(settings, monkeypatch):
    import threading

    started = threading.Event()
    release = threading.Event()

    def capture():
        started.set()
        assert release.wait(timeout=5)
        return b"fixture", "image/png"

    monkeypatch.setattr("nodehq.main.capture_live_screen", capture)
    cfg = replace(settings, screen_control_enabled=True)
    with TestClient(create_app(cfg), base_url="http://localhost", headers={"X-API-Token": cfg.api_token}) as client:
        with ThreadPoolExecutor(max_workers=1) as executor:
            first = executor.submit(client.get, "/api/screen/snapshot")
            assert started.wait(timeout=5)
            try:
                assert client.get("/api/screen/snapshot").status_code == 429
            finally:
                release.set()
            assert first.result(timeout=5).content == b"fixture"
        assert client.get("/api/screen/snapshot").status_code == 429


def test_terminal_limits_and_live_key_allowlist(settings, monkeypatch, tmp_path):
    import json
    from starlette.websockets import WebSocketDisconnect
    from nodehq.main import TERMINAL_MAX_BYTES

    cfg = replace(settings, terminal_mode="tmux", tailscale_allowed_users=("operator@example.test",))
    argv = []
    pane = "ready\n\n"

    def tmux(args, **kwargs):
        argv.append(args)
        stdout = {"list-sessions": "demo|1|1\n", "capture-pane": pane}.get(args[1], "")
        return subprocess.CompletedProcess(args, 0, stdout=stdout)

    monkeypatch.setattr(subprocess, "run", tmux)
    headers = {"Tailscale-User-Login": "operator@example.test", "Origin": "http://localhost"}
    with (ThreadPoolExecutor(max_workers=1) as reader,
          TestClient(create_app(cfg), base_url="http://localhost", headers=headers) as client):
        for key in ["C-c", "C-l", "Escape", "Tab", "Up", "Down"]:
            assert client.post("/api/terminal/key", json={"session": "demo", "key": key}).is_success
            assert Path(argv[-1][0]).name == "tmux" and argv[-1][1:] == ["send-keys", "-t", "=demo:", key]
        before = len(argv)
        assert client.post("/api/terminal/key", json={"session": "demo", "key": "Enter"}).status_code == 400
        assert client.post("/api/terminal/key?demo=1", json={"session": "demo", "key": "Up"}).status_code == 403
        assert len(argv) == before
        with client.websocket_connect("ws://localhost/ws/terminal?session=demo") as ws:
            assert ws.receive_json()["mode"] == "tmux"
            ws.send_json({"type": "input", "data": "sample private input"})
            assert ws.receive_json() == {"type": "snapshot", "session": "demo", "lines": ["ready"]}
            pane += "later\n\n"
            assert reader.submit(ws.receive_json).result(timeout=3) == {
                "type": "snapshot", "session": "demo", "lines": ["ready", "", "later"],
            }
            ws.send_text("x" * (TERMINAL_MAX_BYTES + 1))
            with pytest.raises(WebSocketDisconnect) as oversized:
                ws.receive_json()
            assert oversized.value.code == 1009
        monkeypatch.setattr("nodehq.main.TERMINAL_MESSAGES_PER_SECOND", 1)
        with client.websocket_connect("ws://localhost/ws/terminal?session=demo") as ws:
            assert ws.receive_json()["mode"] == "tmux"
            for _ in range(2):
                ws.send_text("[]")
            assert ws.receive_json()["type"] == "error"
            with pytest.raises(WebSocketDisconnect) as limited:
                ws.receive_json()
            assert limited.value.code == 1008
    content = (tmp_path / "audit.jsonl").read_text()
    assert "sample private input" not in content
    assert any(e["event"] == "tmux.input" and e["actor"] == "operator@example.test"
               and e["result"] == "ok" for e in map(json.loads, content.splitlines()))


def require_tmux(platform: str, python: tuple[int, int]) -> None:
    if shutil.which("tmux"):
        return
    # CI provisions tmux for this job. Missing it there must fail the gate.
    if os.getenv("GITHUB_ACTIONS") == "true" and platform == "linux" and python == (3, 12):
        pytest.fail("tmux is required in the Linux Python 3.12 CI job")
    pytest.skip("tmux is not installed")


@pytest.fixture
def tmux_available() -> None:
    # Check at setup so collection still verifies this test on hosts without tmux.
    require_tmux(sys.platform, sys.version_info[:2])


def test_tmux_dependency_policy(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    for platform, python in (("darwin", (3, 11)), ("darwin", (3, 12)), ("linux", (3, 11))):
        with pytest.raises(pytest.skip.Exception, match="not installed"):
            require_tmux(platform, python)
    with pytest.raises(pytest.fail.Exception, match="required"):
        require_tmux("linux", (3, 12))
    monkeypatch.setattr(shutil, "which", lambda name: "/bin/tmux")
    require_tmux("linux", (3, 12))


@pytest.mark.usefixtures("tmux_available")
def test_real_tmux_immediate_and_delayed_output(settings, monkeypatch):
    def tmux_only(args, **kwargs):
        assert Path(args[0]).name == "tmux"
        return _HOST_POPEN(args, **kwargs)

    cfg = replace(settings, terminal_mode="tmux", tailscale_allowed_users=("operator@example.test",))
    headers = {"Origin": "http://localhost", "Tailscale-User-Login": cfg.tailscale_allowed_users[0]}
    with TemporaryDirectory() as socket_dir:
        monkeypatch.setenv("TMUX_TMPDIR", socket_dir)
        monkeypatch.delenv("TMUX", raising=False)
        monkeypatch.setattr(subprocess, "Popen", tmux_only)
        subprocess.run(["tmux", "-f", "/dev/null", "new-session", "-d", "-s", "polish", "/bin/sh"],
                       check=True, timeout=5)
        try:
            app = create_app(cfg)
            lines = app.state.terminal.execute_command("polish", "expr 295 + 410", demo=False)
            assert any("705" in line for line in lines) and lines[-1].strip()
            with ThreadPoolExecutor(max_workers=1) as reader, TestClient(app, headers=headers) as client:
                with client.websocket_connect("ws://localhost/ws/terminal?session=polish") as ws:
                    assert any("705" in line for line in ws.receive_json()["lines"])
                    ws.send_json({"type": "input", "data": "sleep 2; echo late-output-marker"})
                    first = ws.receive_json()
                    assert first["type"] == "snapshot" and "late-output-marker" not in first["lines"]

                    def wait_for_delayed_output():
                        while True:
                            frame = ws.receive_json()
                            assert frame["type"] == "snapshot"
                            if any("late-output-marker" in line for line in frame["lines"]):
                                return

                    reader.submit(wait_for_delayed_output).result(timeout=6)
        finally:
            subprocess.run(["tmux", "kill-server"], timeout=5, check=False)


def test_demo_session_paths_match_attach_and_pwd(client: TestClient) -> None:
    path = "/api/terminal/sessions?demo=1"
    created = client.post(path, json={"name": "scratch"}).json()["session"]
    assert created["cwd"] == "/demo"
    sessions = client.get(path).json()["sessions"]
    expected = {"local-ai": "/demo/models", "dev": "/demo/app", "scratch": "/demo"}
    assert {s["name"]: s["cwd"] for s in sessions} == expected
    for name, cwd in expected.items():
        with client.websocket_connect(
            f"ws://localhost/ws/terminal?demo=1&session={name}", headers={"Origin": "http://localhost"}
        ) as ws:
            assert ws.receive_json()["cwd"] == cwd
            ws.send_json({"type": "input", "data": "pwd"})
            assert ws.receive_json()["lines"] == [cwd]
