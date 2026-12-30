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
        if args[1] == "list-sessions":
            stdout = "demo|1|1|$1|42-90-100|%3|100\n"
        else:
            assert args[1:5] == ["if-shell", "-F", "-t", "$1:.%3"]
            stdout = "nodehq-ok\n" + (pane if "capture-pane" in args[-1] else "")
        return subprocess.CompletedProcess(args, 0, stdout=stdout)

    monkeypatch.setattr(subprocess, "run", tmux)
    headers = {"Tailscale-User-Login": "operator@example.test", "Origin": "http://localhost"}
    with (ThreadPoolExecutor(max_workers=1) as reader,
          TestClient(create_app(cfg), base_url="http://localhost", headers=headers) as client):
        target = {"session": "demo", "session_id": "$1", "generation": "42-90-100", "pane_id": "%3"}
        for key in ["C-c", "C-l", "Escape", "Tab", "Up", "Down"]:
            assert client.post("/api/terminal/key", json={**target, "key": key}).is_success
            assert Path(argv[-1][0]).name == "tmux" and argv[-1][-1].endswith(f"send-keys -t '%3' {key}")
        before = len(argv)
        assert client.post("/api/terminal/key", json={**target, "key": "Enter"}).status_code == 400
        assert client.post("/api/terminal/key?demo=1", json={"session": "demo", "key": "Up"}).status_code == 403
        assert len(argv) == before
        with client.websocket_connect("ws://localhost/ws/terminal?session=demo") as ws:
            assert ws.receive_json()["mode"] == "tmux"
            ws.send_json({"type": "input", "data": "sample private input"})
            assert ws.receive_json() == {"type": "snapshot", "session": "demo", "pane_id": "%3", "lines": ["ready"]}
            sends = [args[-1] for args in argv if " -H " in args[-1]]
            assert len(sends) == 2 and all("send-keys -t '%3'" in send for send in sends)
            assert [bytes.fromhex(send.split(" -H ")[1]) for send in sends] == [b"sample private input", b"\r"]
            pane += "later\n\n"
            assert reader.submit(ws.receive_json).result(timeout=3) == {
                "type": "snapshot", "session": "demo", "pane_id": "%3", "lines": ["ready", "", "later"],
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


@pytest.mark.parametrize("reject_second", [False, True])
def test_long_tmux_input_guards_each_chunk_before_enter(monkeypatch, reject_second):
    from nodehq.services.terminal import LivePane, TerminalManager

    terminal = TerminalManager("tmux", allowlist_configured=True)
    pane = LivePane("$1", "42-90-100", "%3")
    command = "a" * 4095 + "€" + "b" * 1902  # 6,000 bytes, including a split UTF-8 character
    sends = []

    def tmux(args, **kwargs):
        assert sum(len(arg.encode()) + 1 for arg in args) < 16 * 1024
        assert args[1:5] == ["if-shell", "-F", "-t", "$1:.%3"]
        if "send-keys" in args[-1]:
            assert "#{pane_synchronized}" in args[-2] and "$1|42-90-100|%3|0" in args[-2]
            assert "send-keys -t '%3' -H " in args[-1]
            sends.append(bytes.fromhex(args[-1].split(" -H ")[1]))
            if reject_second and len(sends) == 2:
                return subprocess.CompletedProcess(args, 0, stdout="")
        return subprocess.CompletedProcess(args, 0, stdout="nodehq-ok\n")

    monkeypatch.setattr(subprocess, "run", tmux)
    if reject_second:
        with pytest.raises(ValueError, match="Pane unavailable"):
            terminal.execute_command("build", command, demo=False, pane=pane)
        assert len(sends) == 2 and b"\r" not in b"".join(sends)
    else:
        terminal.execute_command("build", command, demo=False, pane=pane)
        assert len(sends) >= 3 and sends[-1] == b"\r"
        assert b"".join(sends[:-1]) == command.encode()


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
            with (ThreadPoolExecutor(max_workers=1) as reader,
                  TestClient(app, base_url="http://localhost", headers=headers) as client):
                with client.websocket_connect("ws://localhost/ws/terminal?session=polish") as ws:
                    attached = ws.receive_json()
                    original = attached["pane_id"]
                    # Switch active panes after the snapshot. The command and all
                    # subsequent snapshots must still use the displayed pane.
                    subprocess.run(["tmux", "split-window", "-t", "polish:", "/bin/sh"], check=True, timeout=5)
                    ws.send_json({"type": "input", "data": "expr 295 + 410"})
                    frame = ws.receive_json()
                    assert frame["pane_id"] == original and any("705" in line for line in frame["lines"])
                    other = subprocess.run(["tmux", "capture-pane", "-p", "-t", "polish:"],
                                           capture_output=True, text=True, check=True, timeout=5)
                    assert "705" not in other.stdout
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
                    subprocess.run(["tmux", "set-window-option", "-t", "polish:", "synchronize-panes", "on"],
                                   check=True, timeout=5)
                    target = {k: attached[k] for k in ("session", "session_id", "generation", "pane_id")}
                    rejected = client.post("/api/terminal/key", json={**target, "key": "C-c"})
                    assert rejected.status_code == 400 and "Pane unavailable" in rejected.json()["detail"]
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


@pytest.mark.usefixtures("tmux_available")
def test_stop_checks_generation_inside_disposable_tmux_server(monkeypatch):
    from nodehq.services.terminal import TerminalManager

    with TemporaryDirectory() as root:
        # Point the same client at a fresh server after validation. Both servers
        # have a $0 named build, even when created in the very same second.
        sockets = [str(Path(root) / name) for name in ("first", "replacement")]
        current = sockets[0]

        def isolated_tmux(args, **kwargs):
            assert Path(args[0]).name == "tmux"
            return _HOST_POPEN([args[0], "-S", current, "-f", "/dev/null", *args[1:]], **kwargs)

        monkeypatch.delenv("TMUX", raising=False)
        monkeypatch.setattr(subprocess, "Popen", isolated_tmux)
        terminal = TerminalManager("tmux", allowlist_configured=True)
        try:
            original = terminal.create_session("build")
            current = sockets[1]
            replacement = terminal.create_session("build")
            assert original["session_id"] == replacement["session_id"] == "$0"
            assert original["generation"] != replacement["generation"]
            current = sockets[0]
            listing = terminal._tmux_sessions

            def switch_server():
                nonlocal current
                rows = listing()
                current = sockets[1]
                return rows

            monkeypatch.setattr(terminal, "_tmux_sessions", switch_server)
            with pytest.raises(LookupError):
                terminal.stop_session("build", "$0", original["generation"])
            assert listing()[0]["generation"] == replacement["generation"]
            terminal.stop_session("build", "$0", replacement["generation"])
            assert listing() == []
        finally:
            for current in sockets:
                subprocess.run(["tmux", "kill-server"], capture_output=True, timeout=5, check=False)
