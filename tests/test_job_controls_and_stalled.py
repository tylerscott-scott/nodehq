"""Session controls never reach a real tmux server in these tests."""

import colorsys
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
import re
import subprocess
from unittest.mock import Mock
from urllib.parse import quote

from fastapi.testclient import TestClient
from PIL import ImageColor
from status_palette import STATUS_RGB
import pytest

from nodehq.config import load_settings
from nodehq.main import STATIC_DIR, create_app
from nodehq.services.job_progress import progress
from nodehq.services.local_ai import LocalAITelemetryService
from nodehq.services.terminal import TerminalManager
from nodehq.services.v2_services import inspect_render_progress

SESSIONS = "/api/terminal/sessions"
HEADERS = {"Tailscale-User-Login": "operator", "Origin": "http://localhost"}
GENERATION = "42-90-100"
IDENTITY = {"session_id": "$3", "generation": GENERATION}
LISTING = "build_1|2|0|$3|42-90-100|%6|200 300 401\nbuild_10|1|1|$4|42-90-100|%7|400 399\n"
OK = "nodehq-ok\n"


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
    kwargs.setdefault("params", IDENTITY)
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
    tmux.side_effect = [result(LISTING), result(OK)]
    response = stop(live)
    assert response.status_code == 200
    assert response.json() == {"ok": True, "session": "build_1", "stopped": True}
    listing, kill = tmux.call_args_list
    assert listing.args[0][:3] == ["tmux", "list-sessions", "-F"]
    assert kill.args[0][1:5] == ["if-shell", "-F", "-t", "$3:"]
    assert kill.args[0][5] == "#{==:#{session_id}|#{pid}-#{start_time}-#{session_created}|#{session_name},$3|42-90-100|build_1}"
    assert kill.args[0][6].endswith("kill-session -t '$3'")
    assert all(call.kwargs["shell"] is False and call.kwargs["timeout"] == 2 for call in (listing, kill))
    audit = live.app.state.settings.audit_log.read_text()
    event = json.loads(audit)
    assert (event["event"], event["result"], event["actor"]) == ("tmux.stop", "ok", "operator")
    assert "build_1" not in audit and live.app.state.settings.api_token not in audit
    timeline = live.app.state.alerts.activity.recent()
    assert timeline[0]["code"] == "terminal.stop"
    assert "build_1" not in json.dumps(timeline)


def test_replacement_between_listing_and_kill_is_untouched(live, tmux):
    sessions = {"$3": "build_1"}

    def replace_before_kill(argv, **kwargs):
        if argv[1] == "list-sessions":
            sessions.clear()
            sessions["$9"] = "build_1"
            return result(LISTING)
        assert argv[1] == "if-shell" and argv[-1].endswith("kill-session -t '$3'")
        return result(code=1, error="can't find session: $3")

    tmux.side_effect = replace_before_kill
    assert stop(live).status_code == 404
    assert tmux.call_count == 2 and sessions == {"$9": "build_1"}


def test_stop_requires_valid_client_and_listed_ids(live, tmux):
    for params in ({}, {"session_id": "$3"}, {**IDENTITY, "session_id": ""},
                   {**IDENTITY, "session_id": "=build_1"}, {**IDENTITY, "generation": "42-90-100;"}):
        assert stop(live, params=params).status_code == 400
    tmux.assert_not_called()
    for listing in ("build_1|1|0\n", LISTING.replace("$3", ""), LISTING.replace("$3", "build*")):
        tmux.return_value = result(listing)
        assert not live.get(SESSIONS, headers=HEADERS).json()["sessions"][0]["can_stop"]
        assert stop(live).status_code == 404
    assert all(call.args[0][1] == "list-sessions" for call in tmux.call_args_list)


@pytest.mark.parametrize("failure", [
    FileNotFoundError("private-path"), subprocess.TimeoutExpired("private-path", 2),
    result(code=1, error="private-path"), result("malformed listing"),
])
def test_failed_listing_is_unavailable_not_empty(live, tmux, failure):
    tmux.side_effect = [failure, result(code=1, error="no server running on private-path")]
    response = live.get(SESSIONS, headers=HEADERS)
    assert response.status_code == 503 and "private-path" not in response.text
    assert live.get(SESSIONS, headers=HEADERS).json()["sessions"] == []


def test_explicit_create_keeps_the_id_returned_by_tmux(live, tmux):
    tmux.side_effect = [result("$3|42-90-100\n"), result(LISTING.replace("$3", "$9"))]
    response = live.post(SESSIONS, headers=HEADERS, json={"name": "build_1"})
    assert response.is_success
    assert response.json()["session"]["session_id"] == "$3"
    assert response.json()["sessions"][0]["session_id"] == "$9"
    assert tmux.call_args_list[0].args[0][1:] == [
        "new-session", "-d", "-P", "-F", "#{session_id}|#{pid}-#{start_time}-#{session_created}", "-s", "build_1",
    ]


def test_live_reconnect_never_creates_or_attaches_replacement(live, tmux):
    for name in ("gone", "build_1"):
        with live.websocket_connect(f"ws://localhost/ws/terminal?session={name}&session_id=$9&generation=42-90-100",
                                    headers=HEADERS) as socket:
            assert socket.receive_json()["type"] == "error"
    assert [call.args[0][1] for call in tmux.call_args_list] == ["list-sessions"] * 2


@pytest.mark.parametrize("replacement", ["43-90-100", "42-91-100", "42-90-101"])
def test_reused_id_cannot_stop_replacement(live, tmux, replacement):
    tmux.return_value = result(LISTING.replace(GENERATION, replacement))
    assert stop(live).status_code == 404
    assert tmux.call_count == 1
    # A restart after validation makes if-shell skip its command (exit 0,
    # no success marker). Never retry against the replacement.
    tmux.side_effect = [result(LISTING), result()]
    assert stop(live).status_code == 404
    assert tmux.call_count == 3


def test_confirmed_creation_survives_listing_failure(live, tmux):
    tmux.side_effect = [result("$3|42-90-100\n"), result(code=1, error="private-path")]
    response = live.post(SESSIONS, headers=HEADERS, json={"name": "build_1"})
    assert response.is_success and "private-path" not in response.text
    assert response.json()["sessions"] is None
    assert response.json()["session"] == {**IDENTITY, "name": "build_1", "windows": 1,
                                           "attached": False, "mode": "tmux"}
    assert json.loads(live.app.state.settings.audit_log.read_text())["result"] == "ok"


def test_live_pane_and_key_use_attached_identity(live, tmux):
    switched = LISTING.replace("%6", "%8")
    tmux.side_effect = [result(LISTING), result(OK + "Building"), result(switched), result(switched), result(OK)]
    with live.websocket_connect("ws://localhost/ws/terminal?session=build_1&session_id=$3&generation=42-90-100",
                                headers=HEADERS) as socket:
        attached = socket.receive_json()
        assert attached["session_id"] == "$3" and attached["generation"] == GENERATION
        assert attached["pane_id"] == "%6" and attached["lines"] == ["Building"]
    capture = tmux.call_args_list[1].args[0]
    assert capture[1:5] == ["if-shell", "-F", "-t", "$3:.%6"]
    assert "capture-pane -t '%6'" in capture[-1]
    key = {**IDENTITY, "session": "build_1", "pane_id": "%6", "key": "C-c"}
    response = live.post("/api/terminal/key", headers=HEADERS, json=key)
    assert response.is_success
    send = tmux.call_args.args[0]
    assert send[1:5] == capture[1:5]
    assert "#{pane_synchronized},$3|42-90-100|%6|0}" in send[5]
    assert send[-1].endswith("send-keys -t '%6' C-c")
    tmux.side_effect = [result(LISTING.replace("$3", "$9"))]
    assert live.post("/api/terminal/key", headers=HEADERS, json=key).status_code == 400
    assert tmux.call_args.args[0][1] == "list-sessions"
    tmux.side_effect = [result(LISTING), result()]
    assert live.post("/api/terminal/key", headers=HEADERS, json=key).status_code == 400


@pytest.mark.parametrize("name", ["build prod", "b" * 80, "build|test"])
def test_toolbar_accepts_exact_listed_names_without_stop_permission(live, tmux, name):
    listing = LISTING.replace("build_1|", name + "|")
    tmux.side_effect = [result(listing), result(listing), result(OK), result(listing)]
    assert not live.get(SESSIONS, headers=HEADERS).json()["sessions"][0]["can_stop"]
    key = {**IDENTITY, "session": name, "pane_id": "%6", "key": "Up"}
    assert live.post("/api/terminal/key", headers=HEADERS, json=key).is_success
    assert name not in tmux.call_args.args[0][-1]
    assert live.post("/api/terminal/key", headers=HEADERS, json={**key, "session": name[:-1]}).status_code == 400
    assert stop(live, name).status_code == 400
    for field in ("pane_id", "generation", "session_id"):
        assert live.post("/api/terminal/key", headers=HEADERS, json={**key, field: None}).status_code == 400
    assert tmux.call_count == 4


def test_missing_prefix_or_replaced_session_does_not_kill(live, tmux):
    assert stop(live, "build").status_code == 404
    assert stop(live, "missing").status_code == 404
    assert stop(live, params={**IDENTITY, "session_id": "$8"}).status_code == 404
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
                  tailscale_allowed_users=("operator",), job_stall_seconds=1800,
                  cloud_input_usd_per_1m=123.45, cloud_output_usd_per_1m=678.90)
    params = {"demo": int(not forced)}
    app = create_app(cfg)
    if not forced:
        app.state.token_store.record_delta("live", 20, 3)
        before = cfg.fleet_db_path.read_bytes()
    with TestClient(app, base_url="http://localhost", headers=HEADERS,
                    client=("127.0.0.1", 1234)) as client:
        rows = client.get(SESSIONS, params=params).json()["sessions"]
        assert {s["progress_state"] for s in rows} == {"working", "stalled"}
        assert all(not s["can_stop"] and s["mode"] == "demo" for s in rows)
        assert all((s["idle_seconds"] >= 1800) == (s["progress_state"] == "stalled") for s in rows)
        assert client.post(SESSIONS + "/dev/stop", params=params).status_code == 403
        assert [s["name"] for s in client.get(SESSIONS, params=params).json()["sessions"]] == [
            s["name"] for s in rows
        ]
        assert client.get("/api/services", params=params).json()["blender"]["progress_state"] == "working"
        snapshot = client.get("/api/local-ai", params=params).json()
        assert snapshot["progress_state"] == "working"
        summary = client.get("/api/local-ai/tokens-24h", params=params).json()
        assert summary == snapshot["token_usage_24h"] and summary["samples_24h"] > 12
        assert (summary["input_usd_per_1m"], summary["output_usd_per_1m"]) == (3.0, 15.0)
        sample_cost = (summary["prompt_tokens_24h"] * 3 + summary["gen_tokens_24h"] * 15) / 1_000_000
        assert summary["cloud_saved_usd_24h"] == round(sample_cost, 2)
        if forced:
            assert not cfg.fleet_db_path.exists()
        else:
            assert cfg.fleet_db_path.read_bytes() == before
            rates = client.get("/api/local-ai/tokens-24h").json()
            assert (rates["input_usd_per_1m"], rates["output_usd_per_1m"]) == (123.45, 678.90)
            assert app.state.token_store.get_24h_summary("demo")["samples_24h"] == 0
    tmux.assert_not_called()


@pytest.mark.parametrize("exists", [False, True])
def test_local_demo_does_not_create_or_chmod_audit(settings, tmp_path, exists):
    path = tmp_path / "private" / "audit.jsonl"
    if exists:
        path.parent.mkdir()
        path.write_text("untouched")
        path.chmod(0o640)
    with TestClient(create_app(replace(settings, demo_mode=True, audit_log=path))):
        pass
    if exists:
        assert path.read_text() == "untouched" and path.stat().st_mode & 0o777 == 0o640
    else:
        assert not path.parent.exists()


def test_demo_events_expire_in_memory():
    service = LocalAITelemetryService("")
    for day in range(3):
        summary = service.get_demo_snapshot(now=100000 + day * 90000)["token_usage_24h"]
        assert summary["samples_24h"] == 13
        store = service._demo_store
        assert store._conn.execute("SELECT COUNT(*) FROM token_events").fetchone() == (13,)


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


@pytest.mark.parametrize("counter", ["predicted_tokens_total", "tokens_predicted_total"])
def test_inference_without_slots_uses_token_counters(counter):
    service = LocalAITelemetryService("http://localhost:8080", job_stall_seconds=2)

    def sample(now, count):
        metrics = f"llamacpp:requests_processing 1\nllamacpp:{counter} {count}\n"
        return service.build_live_snapshot({}, {}, None, metrics, host_telemetry={}, now=now)

    assert sample(10, 42)["idle_seconds"] == 0
    unknown = service.build_live_snapshot({}, {}, None, "", host_telemetry={}, now=11)
    assert "progress_state" not in unknown
    assert sample(12, 42)["progress_state"] == "stalled"
    assert sample(13, 43)["progress_state"] == "working"


def test_global_growth_cannot_refresh_unmeasured_slots():
    service = LocalAITelemetryService("", job_stall_seconds=5)
    slots = [{"id": i, "is_processing": True} for i in (1, 2)]
    for now in (10, 16):
        metrics = f"llamacpp:predicted_tokens_total {now}\n"
        snap = service.build_live_snapshot({}, {}, slots, metrics, host_telemetry={}, now=now)
    assert snap["progress_state"] == "working"
    assert [s["idle_seconds"] for s in snap["slots"]["items"]] == [6, 6]


def test_missing_restored_and_out_of_order_inference_counters():
    service = LocalAITelemetryService("", job_stall_seconds=5)

    def sample(now, tokens, count, **kwargs):
        metrics = "" if count is None else f"llamacpp:predicted_tokens_total {count}\n"
        slots = [{"id": 7, "is_processing": True, "n_past": tokens}]
        snap = service.build_live_snapshot({}, {}, slots, metrics, host_telemetry={}, now=now, **kwargs)
        return snap.get("idle_seconds"), snap["slots"]["items"][0].get("idle_seconds")

    assert sample(10, 12, 54) == (0, 0)
    assert sample(15, None, None) == (5, 5)
    assert sample(16, 12, 54) == (6, 6)
    sample(14, 2, 1)
    sample(17, 3, 2, metrics_started_at=13)
    assert sample(18, 12, 54) == (8, 8)
    assert sample(19, 13, 55) == (0, 0)
    assert sample(20, 0, 0) == (1, 1)
    assert sample(21, 1, 1) == (0, 0)


def test_stop_and_progress_ui_contract():
    page = (STATIC_DIR / "index.html").read_text()
    script = (STATIC_DIR / "job-controls.js").read_text()
    css = (STATIC_DIR / "job-controls.css").read_text()
    assert 'href="/static/job-controls.css"' in page
    assert 'from "./job-controls.js"' in (STATIC_DIR / "app.js").read_text()
    assert '<dialog id="stop-sheet" aria-labelledby="stop-title"' in page
    assert 'id="stop-cancel" autofocus' in page and "Stop Session" in page
    assert "Commands in unshared windows may stop. Unsaved work may be lost." in page
    assert "sheet.showModal()" in script and "encodeURIComponent(name)" in script
    assert "Still working" in script and "Stalled" in script
    assert "prefers-reduced-transparency" in css and "prefers-reduced-motion" in css


@pytest.mark.parametrize("asset", ["styles.css", "job-controls.css", "app.js", "index.html"])
def test_dashboard_palette_only_blue_and_neutrals(asset):
    source = (STATIC_DIR / asset).read_text()
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    colors = re.findall(r"#[0-9a-f]{3,8}\b|rgba?\([^)]*\)", source, re.I)
    names = re.findall(r"(?<![\w-])[a-z]+(?![\w-])", source.lower())
    colors.extend(name for name in names if name in ImageColor.colormap)
    for color in colors:
        if color.startswith("rgb"):
            rgb = list(map(int, re.findall(r"\d+", color)[:3]))
        else:
            rgb = ImageColor.getrgb(color)[:3]
        hue, saturation, _ = colorsys.rgb_to_hsv(*rgb)
        assert tuple(rgb) in STATUS_RGB or saturation == 0 or 195 <= hue * 360 <= 230, color
    assert not re.search(r"\b(?:hsl|hsla|hwb|lab|lch|oklab|oklch|color)\(", source, re.I)
