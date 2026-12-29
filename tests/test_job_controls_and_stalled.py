"""Session controls never reach a real tmux server in these tests."""

from dataclasses import replace
from datetime import datetime, timezone
import json
import os
import subprocess
from unittest.mock import Mock
from urllib.parse import quote

from fastapi.testclient import TestClient
import pytest

from nodehq.config import load_settings
from nodehq.main import STATIC_DIR, create_app
from nodehq.services.job_progress import progress
from nodehq.services.local_ai import LocalAITelemetryService
from nodehq.services.terminal import TerminalManager
from nodehq.services.v2_services import inspect_render_progress

SESSIONS = "/api/terminal/sessions"
HEADERS = {"Tailscale-User-Login": "operator", "Origin": "http://localhost"}
LISTING = "build_1|2|0|$3|100|200 300 401\nbuild_10|1|1|$4|100|400 399\n"


def result(output="", code=0, error=""):
    return subprocess.CompletedProcess([], code, stdout=output, stderr=error)


@pytest.fixture
def tmux(monkeypatch):
    run = Mock(return_value=result(LISTING))
    monkeypatch.setattr("nodehq.services.terminal.tmux_bin", lambda: "tmux")
    monkeypatch.setattr(subprocess, "run", run)
    return run


@pytest.fixture
def live(settings, tmux, tmp_path):
    cfg = replace(settings, terminal_mode="tmux", tailscale_allowed_users=("operator",),
                  audit_log=tmp_path / "job-audit.jsonl")
    with TestClient(create_app(cfg), base_url="http://localhost", client=("127.0.0.1", 1234)) as client:
        yield client


def stop(client, name="build_1", **kwargs):
    return client.post(f"{SESSIONS}/{quote(name, safe='')}/stop", headers=HEADERS, **kwargs)


@pytest.mark.parametrize("name", [
    "", "-", "-a", "--", "-t", "-g", " build_1", "build_1 ", "a" * 33, "build_1\n",
    "a/b", "a:b", "a.b", "a|b", "build*", "=build_1", "$3", "a;b", "$(id)", "a\x00b",
])
def test_invalid_names_are_rejected_before_tmux(live, tmux, name):
    response = stop(live, name)
    assert response.status_code == 400
    assert response.json() == {"detail": "Invalid session name"}
    tmux.assert_not_called()


def test_one_exact_session_only_and_private_audit(live, tmux):
    response = stop(live, params={"session_id": "$3"})
    assert response.status_code == 200
    assert response.json() == {"ok": True, "session": "build_1", "stopped": True}
    listing, kill = tmux.call_args_list
    assert listing.args[0][:3] == ["tmux", "list-sessions", "-F"]
    assert kill.args[0] == ["tmux", "kill-session", "-t", "=build_1"]
    assert all(call.kwargs["shell"] is False and call.kwargs["timeout"] == 2 for call in (listing, kill))
    audit = live.app.state.settings.audit_log.read_text()
    event = json.loads(audit)
    assert (event["event"], event["result"], event["actor"]) == ("tmux.stop", "ok", "operator")
    assert "build_1" not in audit and live.app.state.settings.api_token not in audit


def test_missing_prefix_or_replaced_session_does_not_kill(live, tmux):
    assert stop(live, "build").status_code == 404
    assert stop(live, "missing").status_code == 404
    assert stop(live, params={"session_id": "$8"}).status_code == 404
    assert [call.args[0][1] for call in tmux.call_args_list] == ["list-sessions"] * 3


@pytest.mark.parametrize(("responses", "status"), [
    ([result(code=1, error="no server running on private-path")], 404),
    ([result(LISTING), result(code=1, error="can't find session: build_1")], 404),
    ([FileNotFoundError("private-path")], 503),
    ([result(code=1, error="private-path")], 503),
    ([result(LISTING), result(code=1, error="private-path")], 503),
    ([result(LISTING), subprocess.TimeoutExpired("private-path", 2)], 503),
])
def test_stop_failures_are_audited_without_leaking_stderr(live, tmux, responses, status):
    tmux.side_effect = responses
    response = stop(live)
    assert response.status_code == status
    audit = live.app.state.settings.audit_log.read_text()
    assert json.loads(audit)["result"] == "failed"
    assert "private-path" not in response.text + audit
    assert tmux.call_count == len(responses)


def test_stop_requires_auth_origin_and_live_tmux(live, tmux, client):
    url = SESSIONS + "/build_1/stop"
    assert live.post(url).status_code == 401
    assert live.post(url, headers={"Tailscale-User-Login": "operator"}).status_code == 403
    assert live.post(url, headers={**HEADERS, "Origin": "https://other.example"}).status_code == 403
    assert live.post(url, headers={**HEADERS, "Tailscale-User-Login": "other"}).status_code == 403
    assert live.get(url, headers=HEADERS).status_code == 405
    assert live.post(url + "?demo=1&demo=0", headers=HEADERS).status_code == 403
    assert client.post(url).status_code == 403  # authenticated sandbox
    tmux.assert_not_called()


@pytest.mark.parametrize(("forced", "hosted"), [(False, False), (True, False), (True, True)])
def test_demo_progress_and_stop_are_isolated(settings, tmux, forced, hosted):
    cfg = replace(settings, demo_mode=forced, hosted_demo=hosted, terminal_mode="tmux",
                  tailscale_allowed_users=("operator",), job_stall_seconds=1800)
    params = {"demo": int(not forced)}
    with TestClient(create_app(cfg), base_url="http://localhost", headers=HEADERS) as client:
        rows = client.get(SESSIONS, params=params).json()["sessions"]
        assert {s["progress_state"] for s in rows} == {"working", "stalled"}
        assert all(not s["can_stop"] and s["mode"] == "demo" for s in rows)
        assert all((s["idle_seconds"] >= 1800) == (s["progress_state"] == "stalled") for s in rows)
        assert client.post(SESSIONS + "/dev/stop", params=params).status_code == 403
        assert [s["name"] for s in client.get(SESSIONS, params=params).json()["sessions"]] == [
            s["name"] for s in rows
        ]
        assert client.get("/api/services", params=params).json()["blender"]["progress_state"] == "working"
        assert client.get("/api/local-ai", params=params).json()["progress_state"] == "working"
    tmux.assert_not_called()


def test_session_progress_uses_most_recent_window_without_reading_output(tmux, monkeypatch):
    # Replace only the terminal module clock, leaving logging and the event loop alone.
    clock = Mock()
    monkeypatch.setattr("nodehq.services.terminal.time", clock)
    clock.time.return_value = 1000
    manager = TerminalManager("tmux", allowlist_configured=True)
    first, second = manager.list_sessions()
    assert first["progress_state"] == "working" and first["idle_seconds"] == 599
    assert second["progress_state"] == "stalled" and second["idle_seconds"] == 600
    assert datetime.fromisoformat(first["last_progress_at"]) == datetime.fromtimestamp(401, timezone.utc)
    clock.time.return_value = 1001
    assert manager.list_sessions()[0]["progress_state"] == "stalled"
    tmux.return_value = result(LISTING.replace("401", "1001"))
    assert manager.list_sessions()[0]["idle_seconds"] == 0
    assert all(c.args[0][1] == "list-sessions" and "window_activity" in c.args[0][-1]
               for c in tmux.call_args_list)


def test_settings_and_clock_skew(monkeypatch, tmp_path):
    path = tmp_path / "absent.env"
    monkeypatch.delenv("NODEHQ_JOB_STALL_SECONDS", raising=False)
    assert load_settings(path).job_stall_seconds == 600
    monkeypatch.setenv("NODEHQ_JOB_STALL_SECONDS", "17")
    assert load_settings(path).job_stall_seconds == 17
    for bad in ("0", "-1", "nan", "1.5"):
        monkeypatch.setenv("NODEHQ_JOB_STALL_SECONDS", bad)
        with pytest.raises(ValueError, match="NODEHQ_JOB_STALL_SECONDS"):
            load_settings(path)
    assert progress(1100, 1000, 5)["idle_seconds"] == 0


def test_render_progress_recovers_and_finishes(tmp_path):
    def inspect(now):
        return inspect_render_progress(str(tmp_path), 2, now=now, stale_after_seconds=20)

    assert "progress_state" not in inspect(1000)
    frame = tmp_path / "001.png"
    frame.write_bytes(b"frame")
    os.utime(frame, (1000, 1000))
    assert inspect(1019)["progress_state"] == "working"
    stale = inspect(1020)
    assert stale["progress_state"] == "stalled" and stale["idle_seconds"] == 20
    os.utime(frame, (1021, 1021))
    assert inspect(1022)["progress_state"] == "working"
    (tmp_path / "002.png").write_bytes(b"done")
    assert inspect(2000)["status"] == "complete" and "progress_state" not in inspect(2000)


def test_render_payload_honors_configured_threshold(settings, tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    frame = frames / "001.exr"
    frame.write_bytes(b"frame")
    os.utime(frame, (1000, 1000))
    cfg = replace(settings, blender_render_dir=frames, job_stall_seconds=10, llama_server_url="")
    with TestClient(create_app(cfg), base_url="http://localhost", headers={"X-API-Token": cfg.api_token}) as client:
        data = client.get("/api/services").json()
    render = data["blender"]
    row = next(s for s in data["services"] if s["id"] == "blender-render")
    assert render["progress_state"] == row["progress_state"] == "stalled"
    assert render["last_progress_at"] == row["last_progress_at"]
    assert render["idle_seconds"] == row["idle_seconds"] >= 10


def test_live_inference_progress_per_slot_and_idle_reset():
    service = LocalAITelemetryService("http://localhost:8080", job_stall_seconds=5)

    def sample(now, tokens):
        slots = [{"id": i, "is_processing": True, "n_past": n} for i, n in enumerate(tokens)]
        return service.build_live_snapshot({}, {}, slots, "", host_telemetry={}, now=now)

    assert sample(10, [1, 2])["progress_state"] == "working"
    assert sample(15, [1, 2])["progress_state"] == "stalled"
    service.get_demo_snapshot(now=16)
    changed = sample(17, [1, 3])
    assert changed["progress_state"] == "working"
    first, second = changed["slots"]["items"]
    assert first["progress_state"] == "stalled" and first["idle_seconds"] == 7
    assert second["progress_state"] == "working" and second["idle_seconds"] == 0
    assert "progress_state" not in sample(18, [])
    assert sample(20, [1, 3])["idle_seconds"] == 0


def test_inference_without_slots_uses_token_counters():
    service = LocalAITelemetryService("http://localhost:8080", job_stall_seconds=2)

    def sample(now, count):
        metrics = f"llamacpp:requests_processing 1\nllamacpp:predicted_tokens_total {count}\n"
        return service.build_live_snapshot({}, {}, None, metrics, host_telemetry={}, now=now)

    assert sample(10, 42)["idle_seconds"] == 0
    assert sample(12, 42)["progress_state"] == "stalled"
    assert sample(13, 43)["progress_state"] == "working"


def test_stop_and_progress_ui_contract():
    page = (STATIC_DIR / "index.html").read_text()
    script = (STATIC_DIR / "job-controls.js").read_text()
    css = (STATIC_DIR / "job-controls.css").read_text()
    assert 'href="/static/job-controls.css"' in page
    assert 'from "./job-controls.js"' in (STATIC_DIR / "app.js").read_text()
    assert '<dialog id="stop-sheet" aria-labelledby="stop-title"' in page
    assert 'id="stop-cancel" autofocus' in page and "Stop Session" in page
    assert "Running commands inside it will end." in page
    assert "sheet.showModal()" in script and "encodeURIComponent(name)" in script
    assert "Still working" in script and "Stalled" in script
    assert "prefers-reduced-transparency" in css and "prefers-reduced-motion" in css
