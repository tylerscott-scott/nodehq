"""Local-only alert detection, delivery, audit projection and isolation contracts."""

import asyncio
import hashlib
import json
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from nodehq.main import create_app
from nodehq.services import alerts
from nodehq.services.activity import Activity, LIMIT
from nodehq.services.alerts import AlertConfig, Alerts


def snapshot(status="online", disk=None, device="mini-pc"):
    return {"mode": "live", "devices": [{"id": device, "status": status, "disk_percent": disk}]}


def authenticated(settings):
    return TestClient(create_app(settings), base_url="http://localhost",
                      headers={"X-API-Token": settings.api_token})


def test_transitions_require_continuous_evidence_and_deduplicate():
    feed = Alerts(Activity(), AlertConfig(grace_seconds=10, cooldown_seconds=60))
    for now, status in [(0, "online"), (1, "offline"), (9, "online"), (12, "offline")]:
        assert not feed.observe_fleet(snapshot(status), now=now)
    assert not feed.observe_fleet({"devices": []}, now=22)
    assert not feed.observe_fleet(snapshot("offline"), now=30)
    assert not feed.observe_fleet(snapshot("offline"), now=39)
    assert [e["code"] for e in feed.observe_fleet(snapshot("offline"), now=40)] == ["alert.offline"]
    assert not feed.observe_fleet(snapshot("offline"), now=41)
    assert not feed.observe_fleet(snapshot("not_joined"), now=42)
    assert not feed.observe_fleet({**snapshot(), "mode": "demo"}, now=43)
    assert feed.observe_fleet(snapshot(), now=44)[0]["code"] == "alert.online"
    for now, status in [(45, "offline"), (55, "offline"), (56, "online"), (90, "offline")]:
        assert not feed.observe_fleet(snapshot(status), now=now)
    assert feed.observe_fleet(snapshot("offline"), now=100)[0]["code"] == "alert.offline"
    assert not feed.observe_fleet(snapshot("offline"), now=300)
    assert feed.observe_fleet(snapshot(), now=301)[0]["code"] == "alert.online"
    assert len(feed.activity.recent(kind="device")) == 6
    assert feed.summary()["unread_count"] == 4


def test_initially_offline_and_independent_devices():
    feed = Alerts(Activity(), AlertConfig(grace_seconds=0))
    assert not feed.observe_fleet(snapshot("offline"), now=0)
    assert not feed.observe_fleet(snapshot(device="other"), now=1)
    assert feed.observe_fleet(snapshot("offline", device="other"), now=2)[0]["device_id"] == "other"
    assert feed.observe_fleet(snapshot(), now=3)[0]["device_id"] == "mini-pc"


def test_persistent_second_outage_is_reported_once_after_cooldown():
    feed = Alerts(Activity(), AlertConfig(grace_seconds=0, cooldown_seconds=60))
    feed.observe_fleet(snapshot(), now=0)
    assert feed.observe_fleet(snapshot("offline"), now=1)
    assert feed.observe_fleet(snapshot(), now=2)
    assert not feed.observe_fleet(snapshot("offline"), now=3)
    assert feed.observe_fleet(snapshot("offline"), now=61)[0]["code"] == "alert.offline"
    assert not feed.observe_fleet(snapshot("offline"), now=200)
    assert len(feed.activity.recent(kind="device")) == 3


def test_disk_threshold_rearms_only_after_recovery_and_cooldown():
    feed = Alerts(Activity(), AlertConfig(cooldown_seconds=20))
    for value in (True, float("nan"), -1, None, "92", 101, 89.99):
        assert not feed.observe_fleet(snapshot(disk=value), now=1)
    assert feed.observe_fleet(snapshot(disk=90), now=2)[0]["code"] == "alert.disk"
    assert feed.observe_fleet(snapshot(disk=91, device="other"), now=3)
    assert not feed.observe_fleet(snapshot(disk=99), now=40)
    assert not feed.observe_fleet(snapshot(disk=80), now=41)
    assert feed.observe_fleet(snapshot(disk=95), now=42)
    assert not feed.observe_fleet(snapshot(disk=70), now=43)
    assert not feed.observe_fleet(snapshot(disk=99), now=44)
    assert feed.observe_fleet(snapshot(disk=99), now=62)


def test_stalled_render_uses_frame_age_even_after_dashboard_goes_idle():
    feed = Alerts(Activity(), AlertConfig())
    progress = {"frames_done": 0, "frames_total": 3, "last_frame_mtime": None, "status": "idle"}
    assert not feed.observe_render(progress, now=999)
    progress.update(frames_done=1, last_frame_mtime=1000)
    assert not feed.observe_render(progress, now=1899)
    assert feed.observe_render(progress, now=1900)[0]["code"] == "alert.stalled"
    assert not feed.observe_render(progress, now=2900)
    progress.update(frames_done=2, last_frame_mtime=3000)
    assert not feed.observe_render(progress, now=3001)
    assert feed.observe_render(progress, now=3900)
    progress.update(frames_done=3)
    assert not feed.observe_render(progress, now=6000)
    assert [e["code"] for e in feed.activity.recent(kind="job")] == [
        "job.complete", "job.resumed", "job.started",
    ]


def test_background_sample_without_any_open_browser(settings, tmp_path, monkeypatch):
    path = tmp_path / "frames"
    path.mkdir()
    frame = path / "frame001.png"
    frame.touch()
    os.utime(frame, (100, 100))
    cfg = replace(settings, blender_render_dir=path, blender_total_frames=2)
    monkeypatch.setattr(alerts.shutil, "disk_usage", lambda path: SimpleNamespace(total=100, free=15))
    snapshots = iter([snapshot(), snapshot("offline")])
    monkeypatch.setattr(alerts, "get_fleet_status", lambda **kwargs: (next(snapshots), None))
    feed = Alerts(Activity(), AlertConfig(disk_percent=85, grace_seconds=0))
    events = feed.sample(cfg) + feed.sample(cfg)
    assert [event["code"] for event in events] == ["alert.disk", "alert.stalled", "alert.offline"]


def test_api_fleet_snapshot_drives_alerts(settings, monkeypatch):
    monkeypatch.setenv("NODEHQ_ALERT_GRACE_SECONDS", "0")
    snapshots = iter([snapshot(), snapshot("offline"), snapshot()])
    monkeypatch.setattr(alerts, "get_fleet_status", lambda **kwargs: (next(snapshots), None))
    with authenticated(settings) as client:
        for _ in range(3):
            assert client.get("/api/fleet").is_success
        assert [a["code"] for a in client.get("/api/alerts").json()["alerts"]] == [
            "alert.online", "alert.offline",
        ]
        events = client.get("/api/timeline?kind=device&limit=1&device_id=mini-pc").json()["events"]
        assert len(events) == 1 and events[0]["code"] == "device.online"
        assert not client.get("/api/timeline?device_id=unknown").json()["events"]
        for limit in (0, -1, 501, "bad"):
            assert client.get("/api/timeline", params={"limit": limit}).status_code == 422


def test_render_failure_does_not_drop_disk_alert_at_exact_threshold(settings, tmp_path, monkeypatch):
    feed = Alerts(Activity(), AlertConfig(disk_percent=20))
    monkeypatch.setattr(alerts.shutil, "disk_usage", lambda path: SimpleNamespace(total=100, free=80))
    monkeypatch.setattr(alerts, "get_fleet_status", lambda **kwargs: (snapshot(), None))
    monkeypatch.setattr(alerts, "inspect_render_progress", MagicMock(side_effect=OSError))
    event, = feed.sample(replace(settings, blender_render_dir=tmp_path))
    assert event["code"] == "alert.disk"


def test_browser_only_test_ack_and_restart(settings, monkeypatch):
    monkeypatch.setattr(alerts, "_post", lambda *args: pytest.fail("Unexpected network"))
    with authenticated(settings) as client:
        before = client.get("/api/alerts")
        assert before.headers["cache-control"] == "no-store"
        assert before.json()["config"] == {
            "ntfy": False, "webhook": False, "grace_seconds": 60, "cooldown_seconds": 300,
            "disk_percent": 90, "stall_seconds": 900,
        }
        response = client.post("/api/alerts/test").json()
        assert response["delivery"] == {}
        assert client.get("/api/alerts").json()["unread_count"] == 1
        path = "/api/alerts/" + response["alert"]["id"] + "/ack"
        for _ in range(2):
            assert client.post(path).json()["alert"]["acked"]
        assert client.post("/api/alerts/unknown/ack").status_code == 404
    with authenticated(settings) as client:
        summary = client.get("/api/alerts").json()
        assert summary["unread_count"] == summary["active_count"] == 0
        assert summary["alerts"][0]["acked"]
        events = client.get("/api/timeline").json()["events"]
        assert [e["code"] for e in events] == ["alert.ack", "alert.test"]
        assert events[0]["alert_id"] == events[1]["id"]


def configure_receivers(monkeypatch):
    monkeypatch.setenv("NODEHQ_ALERT_NTFY_URL", "https://notify.invalid/private-topic")
    monkeypatch.setenv("NODEHQ_ALERT_NTFY_TOKEN", "fixture-only")
    monkeypatch.setenv("NODEHQ_ALERT_WEBHOOK_URL", "http://receiver:8123/hooks/opaque?key=fixture-query")


def test_mock_http_delivery_and_redaction(settings, monkeypatch, caplog, tmp_path):
    configure_receivers(monkeypatch)
    requests = {}
    failing = False

    async def receive(transport, request):
        requests.setdefault(request.url.host, []).append(request)
        if failing and request.url.host == "notify.invalid":
            raise TimeoutError("fixture-only")
        return httpx.Response(302 if failing else 204)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", receive)
    with authenticated(settings) as client:
        response = client.post("/api/alerts/test")
        assert response.json()["delivery"] == {"ntfy": True, "webhook": True}
        send, = requests["notify.invalid"]
        assert send.method == "POST" and str(send.url) == "https://notify.invalid/private-topic"
        assert send.headers["Authorization"] == "Bearer fixture-only"
        assert b"NodeHQ test alert" in send.content
        send, = requests["receiver"]
        assert send.method == "POST" and str(send.url) == "http://receiver:8123/hooks/opaque?key=fixture-query"
        assert "Authorization" not in send.headers
        payload = json.loads(send.content)
        assert payload["content"] == payload["text"] and payload["event"] == "alert.test"
        assert "device_id" not in payload
        failing = True
        failed = client.post("/api/alerts/test")
        assert failed.json()["delivery"] == {"ntfy": False, "webhook": False}
        assert len(requests["receiver"]) == 2
        summary = client.get("/api/alerts")
        assert summary.json()["config"]["webhook"] and summary.json()["config"]["ntfy"]
        output = (response.text + failed.text + summary.text + client.get("/api/timeline").text
                  + caplog.text + repr(client.app.state.alerts.config)
                  + (tmp_path / "state/activity.jsonl").read_text())
        for part in ("private-topic", "fixture-only", "fixture-query", "opaque", "receiver", "notify.invalid"):
            assert part not in output


@pytest.mark.parametrize("url", [
    "file:///private-topic", "javascript:private-topic", "ftp://private-topic", "//private-topic",
    "http://", "http://[broken", "https://user:private-topic@host", "https://host:99999/private-topic",
    "https://host/with space", "https://host/path#fragment", "https://host/\r\nheader",
])
@pytest.mark.parametrize("name", ["NODEHQ_ALERT_WEBHOOK_URL", "NODEHQ_ALERT_NTFY_URL"])
def test_bad_urls_are_rejected_without_echoing_values(monkeypatch, name, url):
    monkeypatch.setenv(name, url)
    with pytest.raises(ValueError, match=name) as caught:
        AlertConfig.from_env()
    assert url not in str(caught.value)


@pytest.mark.parametrize(("key", "value"), [
    ("DISK_PERCENT", "101"), ("DISK_PERCENT", "0"), ("GRACE_SECONDS", "-1"),
    ("COOLDOWN_SECONDS", "bad"), ("STALL_SECONDS", "0"), ("NTFY_TOKEN", "invalid\r\nheader"),
])
def test_invalid_settings(monkeypatch, key, value):
    monkeypatch.setenv("NODEHQ_ALERT_" + key, value)
    with pytest.raises(ValueError, match="NODEHQ_ALERT_" + key):
        AlertConfig.from_env()


def test_bounded_atomic_private_history_and_bad_lines(tmp_path, monkeypatch):
    path = tmp_path / "activity.jsonl"
    activity = Activity(path)
    for i in range(LIMIT + 2):
        activity.add("job.started", now=i)
    assert len(path.read_text().splitlines()) == LIMIT
    assert path.stat().st_mode & 0o777 == 0o600
    with path.open("ab") as stream:
        stream.write(b'{"code":"bad"}\nnot-json\n')
    restored = Activity(path)
    assert len(restored.recent()) == LIMIT and restored.recent()[-1]["time"] == 2
    before = path.read_bytes()
    monkeypatch.setattr(os, "replace", MagicMock(side_effect=OSError))
    restored.add("alert.test")
    assert restored.alerts() and path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_history_never_uses_share_or_linked_state(settings, tmp_path):
    with pytest.raises(ValueError, match="private path"):
        Activity.live(replace(settings, file_browser_root=tmp_path / "state"))
    (tmp_path / "state").symlink_to(settings.file_browser_root, target_is_directory=True)
    with pytest.raises(ValueError, match="private path"):
        Activity.live(settings)


@pytest.mark.parametrize("mode", ["server", "request", "hosted"])
def test_demo_is_in_memory_read_only_and_never_delivers(settings, monkeypatch, mode, tmp_path):
    configure_receivers(monkeypatch)

    def forbidden(*args, **kwargs):
        pytest.fail("Demo used live adapter")

    monkeypatch.setattr(alerts, "_post", forbidden)
    monkeypatch.setattr(alerts, "get_fleet_status", forbidden)
    cfg = replace(settings, demo_mode=mode != "request", hosted_demo=mode == "hosted")
    path = tmp_path / "state/activity.jsonl"
    Activity(path).add("alert.disk", "private-peer")
    before = path.read_bytes()
    with authenticated(cfg) as client:
        client.params = {"demo": int(mode == "request")}
        data = client.get("/api/alerts").json()
        assert data["mode"] == "demo" and not data["config"]["ntfy"] and not data["config"]["webhook"]
        assert "private-peer" not in json.dumps(data)
        timeline = client.get("/api/timeline").json()
        assert timeline["events"] and "private-peer" not in json.dumps(timeline)
        assert client.post("/api/alerts/test").status_code == 403
        assert client.post("/api/alerts/" + data["alerts"][0]["id"] + "/ack").status_code == 403
        assert client.get("/api/timeline").json() == timeline
        if cfg.demo_mode:
            client.app.state.alerts.sample(cfg)
            assert not (tmp_path / "audit.jsonl").exists()
            assert not cfg.fleet_db_path.exists()
    assert path.read_bytes() == before


def test_auth_and_cross_origin_rejected_before_delivery(settings, monkeypatch):
    configure_receivers(monkeypatch)
    monkeypatch.setattr(alerts, "_post", lambda *args: pytest.fail("Unauthorized delivery"))
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        for path in ("/api/alerts", "/api/timeline"):
            assert client.get(path).status_code == 401
        for path in ("/api/alerts/test", "/api/alerts/missing/ack"):
            assert client.post(path).status_code == 401
            headers = {"X-API-Token": settings.api_token, "Origin": "https://other.invalid"}
            assert client.post(path, headers=headers).status_code == 403
        assert not client.app.state.alerts.activity.recent()


def test_terminal_wake_transfer_and_audit_projection(settings, monkeypatch):
    cfg = replace(settings, wol_allowlist=(("mini-pc", "02:00:00:00:00:12"),))
    monkeypatch.setattr("nodehq.services.v2_services._default_udp_sender", lambda *args: None)
    with authenticated(cfg) as client:
        assert client.post("/api/fleet/wol", json={"device_id": "mini-pc"}).is_success
        transfer = client.post("/api/transfers", json={"name": "confidential.txt", "size": 0}).json()
        path = "/api/transfers/" + transfer["id"] + "/complete"
        for _ in range(2):
            assert client.post(path, json={"sha256": hashlib.sha256(b"").hexdigest()}).is_success
        assert len(client.get("/api/timeline?kind=transfer").json()["events"]) == 2
        assert client.post("/api/clipboard", json={"text": "confidential clip"}).is_success
        with client.websocket_connect("ws://localhost/ws/terminal", headers={"Origin": "http://localhost"}) as ws:
            assert ws.receive_json()["type"] == "attached"
            ws.send_json({"type": "input", "data": "confidential command"})
            assert ws.receive_json()["type"] == "output"
        response = client.get("/api/timeline")
        codes = {event["code"] for event in response.json()["events"]}
        assert {"wake.sent", "transfer.started", "transfer.complete", "audit.clipboard",
                "terminal.attach", "terminal.input"} <= codes
        assert not any(value in response.text for value in ("confidential", "actor", "clip_id", "02:00:00"))


@pytest.mark.anyio
async def test_delivery_is_bounded_and_independent_of_monitor_cycles(settings, monkeypatch):
    started = asyncio.Event()
    second_sample = asyncio.Event()
    posted = []
    feed = Alerts(Activity(), AlertConfig(ntfy="https://notify.invalid", webhook="https://slow.invalid"))
    event = feed.activity.add("alert.disk")
    loop = asyncio.get_running_loop()
    samples = 0

    def disk_usage(path):
        nonlocal samples
        samples += 1
        if started.is_set():
            loop.call_soon_threadsafe(second_sample.set)
        return SimpleNamespace(total=100, free=5)

    async def post(transport, url, body, headers):
        posted.append(url)
        if url == feed.config.webhook:
            started.set()
            await asyncio.Event().wait()
        return True

    monkeypatch.setattr(alerts.shutil, "disk_usage", disk_usage)
    monkeypatch.setattr(alerts, "get_fleet_status", lambda **kwargs: (snapshot(), None))
    monkeypatch.setattr(alerts, "_post", post)
    monkeypatch.setattr(alerts, "POLL_SECONDS", 0.005)
    monkeypatch.setattr(alerts, "DELIVERY_LIMIT", 1)
    monkeypatch.setattr(alerts, "DELIVERY_SECONDS", 0.5)
    async with feed.deliveries.running():
        monitor = asyncio.create_task(feed.monitor(settings))
        try:
            await asyncio.wait_for(second_sample.wait(), 2)
            assert feed.config.ntfy in posted
            pending = feed.deliveries.enqueue(event)
            overflow = feed.deliveries.enqueue(event)
            assert overflow["webhook"].result() is False
            assert await pending["ntfy"]
            assert not await asyncio.wait_for(pending["webhook"], 2)
            assert samples >= 2
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)


@pytest.mark.anyio
@pytest.mark.parametrize(("scheme", "port"), [("http", 80), ("https", 443)])
async def test_ipv6_receiver_uses_default_port(monkeypatch, scheme, port):
    # Stop at the connection boundary, before DNS or any real socket.
    import anyio
    calls = []

    async def connect_tcp(remote_host, remote_port, **kwargs):
        calls.append((remote_host, remote_port))
        raise OSError

    monkeypatch.setattr(anyio, "connect_tcp", connect_tcp)
    cfg = AlertConfig(webhook=f"{scheme}://[2001:db8::12]/topic")
    feed = Alerts(Activity(), cfg)
    async with feed.deliveries.running():
        assert (await feed.send_test())["delivery"] == {"webhook": False}
    assert calls == [("2001:db8::12", port)]


def test_api_and_monitor_serialize_fleet_reads(settings, monkeypatch):
    monkeypatch.setenv("NODEHQ_ALERT_GRACE_SECONDS", "0")
    entered, release, competing = threading.Event(), threading.Event(), threading.Event()

    def read(**kwargs):
        if not entered.is_set():
            entered.set()
            assert release.wait(3)
            return snapshot(), None
        competing.set()
        return snapshot("offline"), None

    monkeypatch.setattr(alerts, "get_fleet_status", read)
    monkeypatch.setattr(alerts.shutil, "disk_usage", lambda path: SimpleNamespace(total=100, free=90))
    with authenticated(settings) as client, ThreadPoolExecutor(max_workers=2) as pool:
        feed = client.app.state.alerts
        feed.observe_fleet(snapshot())
        api = pool.submit(client.get, "/api/fleet")
        assert entered.wait(2)
        background = pool.submit(feed.sample, settings)
        try:
            assert not competing.wait(0.15)
        finally:
            release.set()
        assert api.result(timeout=2).is_success
        assert [event["code"] for event in background.result(timeout=2)] == ["alert.offline"]
        assert [event["code"] for event in feed.activity.alerts()] == ["alert.offline"]


def test_collection_exception_interrupts_offline_grace(settings, monkeypatch):
    feed = Alerts(Activity(), AlertConfig(grace_seconds=10))
    monkeypatch.setattr(alerts, "time", SimpleNamespace(time=lambda: 10))
    monkeypatch.setattr(alerts, "get_fleet_status", MagicMock(side_effect=RuntimeError))
    monkeypatch.setattr(alerts.shutil, "disk_usage", MagicMock(side_effect=OSError))
    feed.observe_fleet(snapshot(), now=0)
    feed.observe_fleet(snapshot("offline"), now=1)
    assert not feed.sample(settings)
    assert not feed.observe_fleet(snapshot("offline"), now=11)
    assert feed.observe_fleet(snapshot("offline"), now=21)[0]["code"] == "alert.offline"


def test_departed_device_and_cooldown_expiration():
    feed = Alerts(Activity(), AlertConfig(cooldown_seconds=20))
    feed.observe_fleet(snapshot(disk=99), now=0)
    feed.observe_fleet(snapshot("offline"), now=1)
    feed.observe_fleet({"devices": []}, now=21)
    assert not feed._last and not feed._pending
    feed.observe_fleet({"devices": []}, now=alerts.DEVICE_TTL + 1)
    assert not any((feed._online, feed._reported, feed._full, feed._seen))
    assert not feed.observe_fleet(snapshot("offline"), now=alerts.DEVICE_TTL + 2)
    assert not feed.activity.recent(kind="device")


def test_active_conditions_survive_restart_and_frame_deletion(tmp_path):
    path = tmp_path / "activity.jsonl"
    config = AlertConfig(stall_seconds=10, cooldown_seconds=20)
    feed = Alerts(Activity(path), config)
    progress = {"frames_done": 3, "frames_total": 8, "last_frame_mtime": 10}
    assert feed.observe_fleet(snapshot(disk=95), now=20)
    assert feed.observe_render(progress, now=20)
    feed = Alerts(Activity(path), config)
    assert not feed.observe_fleet(snapshot(disk=96), now=50)
    for done, last in [(3, 10), (2, 10), (1, 5), (0, None), (3, 10)]:
        assert not feed.observe_render(dict(progress, frames_done=done, last_frame_mtime=last), now=55)
    assert [e["code"] for e in feed.activity.recent(kind="job")] == ["job.started"]
    assert not feed.observe_fleet(snapshot(disk=60), now=60)
    progress.update(frames_done=4, last_frame_mtime=60)
    assert not feed.observe_render(progress, now=61)
    assert feed.activity.recent(kind="job")[0]["code"] == "job.resumed"
    feed = Alerts(Activity(path), config)
    assert feed.observe_fleet(snapshot(disk=95), now=62)
    assert feed.observe_render(progress, now=70)
    assert not feed.observe_fleet(snapshot(disk=60), now=71)
    feed = Alerts(Activity(path), config)
    assert not feed.observe_fleet(snapshot(disk=99), now=72)
    assert feed.observe_fleet(snapshot(disk=99), now=82)


def test_restore_secures_existing_history_before_first_write(tmp_path):
    path = tmp_path / "history"
    Activity(path).add("alert.disk")
    path.chmod(0o644)
    original = path.read_bytes()
    assert Activity(path).alerts()
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.read_bytes() == original
    path.chmod(0o644)
    (tmp_path / "other").hardlink_to(path)
    with pytest.raises(ValueError, match="single-link"):
        Activity(path)
    assert path.stat().st_mode & 0o777 == 0o644


@pytest.mark.parametrize("mode", ["request", "server", "hosted"])
def test_synthetic_windows_and_memory_only_tokens(settings, mode):
    cfg = replace(settings, windows_agent_hostname="configured-machine.invalid",
                  screen_vnc_label="custom display", cloud_input_usd_per_1m=72.5,
                  cloud_output_usd_per_1m=86.25, local_llm_configured=False,
                  demo_mode=mode != "request", hosted_demo=mode == "hosted")
    with authenticated(cfg) as client:
        client.params = {"demo": int(mode == "request")}
        windows = client.get("/api/telemetry/windows").json()
        assert windows["source_host"] == windows["hostname"] == "Windows-PC"
        assert cfg.windows_agent_hostname not in json.dumps(windows) + client.get("/api/fleet").text
        summary = client.get("/api/local-ai/tokens-24h").json()
        telemetry = client.get("/api/local-ai").json()
        usage = telemetry["token_usage_24h"]
        for totals in (summary, usage):
            assert (totals["input_usd_per_1m"], totals["output_usd_per_1m"]) == (3.0, 15.0)
        assert client.get("/api/screen/info").json()["vnc_label"] == "Demo display"
        if mode == "hosted":
            assert telemetry["configured"] is client.get("/api/meta").json()["local_ai_configured"] is True
        if mode == "request":
            assert client.get("/api/screen/info", params={"demo": 0}).json()["vnc_label"] == cfg.screen_vnc_label
            live = client.get("/api/local-ai/tokens-24h", params={"demo": 0}).json()
            assert (live["input_usd_per_1m"], live["output_usd_per_1m"]) == (72.5, 86.25)
        assert usage["total_tokens_24h"] > summary["total_tokens_24h"] > 0
        assert client.get("/api/local-ai/tokens-24h").json()["total_tokens_24h"] == usage["total_tokens_24h"]
        if mode == "request":
            with sqlite3.connect(cfg.fleet_db_path) as db:
                assert db.execute("SELECT COUNT(*) FROM token_events").fetchone() == (0,)
                assert db.execute("SELECT COUNT(*) FROM token_counter_readings").fetchone() == (0,)
        else:
            assert not cfg.fleet_db_path.exists()


def test_sandbox_input_coalesces_off_event_loop(settings, monkeypatch):
    with authenticated(settings) as client:
        activity = client.app.state.alerts.activity
        save = activity._save
        writes = []

        def check_worker():
            with pytest.raises(RuntimeError, match="no running event loop"):
                asyncio.get_running_loop()
            writes.append(True)
            save()

        monkeypatch.setattr(activity, "_save", check_worker)
        with client.websocket_connect("ws://localhost/ws/terminal", headers={"Origin": "http://localhost"}) as ws:
            assert ws.receive_json()["type"] == "attached"
            for _ in range(5):
                ws.send_json({"type": "input", "data": "help"})
                assert ws.receive_json()["type"] == "output"
        assert len(writes) == 2
        assert [e["code"] for e in activity.recent()] == ["terminal.input", "terminal.attach"]


@pytest.mark.parametrize("alias,preferred", [("tower", "tower"), ("office.pc", "office.pc"), ("office.pc", "node-1")])
def test_live_adapter_links_wake_and_fleet_but_has_no_peer_disk(settings, monkeypatch, tmp_path, alias, preferred):
    allowed = dict.fromkeys((alias, preferred), "02:00:00:00:00:12")
    cfg = replace(settings, wol_allowlist=tuple(allowed.items()))
    monkeypatch.setenv("NODEHQ_ALERT_GRACE_SECONDS", "0")
    path = tmp_path / "devices.json"
    path.write_text(json.dumps({"lan_devices": [{"id": alias, "name": "Tower", "hostname": "tower"}]}))
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    peer = {"ID": "node-1", "HostName": "tower", "Online": True, "disk_percent": 100}
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {"Peer": {"peer": peer}})
    monkeypatch.setattr("nodehq.services.v2_services._default_udp_sender", lambda *args: None)
    with authenticated(cfg) as client:
        assert client.post("/api/fleet/wol", json={"device_id": alias}).is_success
        early, = client.get("/api/timeline", params={"device_id": alias}).json()["events"]
        assert early["code"] == "wake.sent" and early["device_id"] != "host"
        device, = client.get("/api/fleet").json()["devices"]
        assert device["wol_id"] == preferred and "disk_percent" not in device
        peer["Online"] = False
        assert client.get("/api/fleet").is_success
        assert client.post("/api/fleet/wol", json={"device_id": alias}).is_success
        rows = client.get("/api/timeline?device_id=node-1").json()["events"]
        assert [e["code"] for e in rows] == ["wake.sent", "alert.offline", "device.offline", "wake.sent"]
        assert all(e["device_id"] == "node-1" for e in rows)
        assert client.get("/api/timeline", params={"device_id": alias, "limit": 2}).json()["events"] == rows[:2]
        assert client.app.state.alerts.activity.recent(1)[0]["device_id"] == "node-1"
        if "." in alias:
            assert alias not in (tmp_path / "state/activity.jsonl").read_text()


def test_host_disk_checkpoint_survives_history_rollover(settings, tmp_path, monkeypatch):
    path = tmp_path / "activity.jsonl"
    config = AlertConfig(cooldown_seconds=0)
    feed = Alerts(Activity(path), config)
    monkeypatch.setattr(alerts, "get_fleet_status", lambda **kwargs: ({"devices": []}, None))
    disk = SimpleNamespace(total=100, free=5)
    monkeypatch.setattr(alerts.shutil, "disk_usage", lambda path: disk)
    assert [e["code"] for e in feed.sample(settings)] == ["alert.disk"]
    with feed.activity.observation():
        for _ in range(LIMIT):
            feed.activity.add("transfer.complete")
    restarted = Alerts(Activity(path), config)
    assert len(restarted.activity.recent()) == LIMIT
    assert not restarted.activity.alerts()
    assert not restarted.sample(settings)
    disk.free = 80
    assert not restarted.sample(settings)
    disk.free = 5
    assert [e["code"] for e in Alerts(Activity(path), config).sample(settings)] == ["alert.disk"]


def test_fleet_delivery_precedes_recovery_during_slow_render(settings, tmp_path, monkeypatch):
    cfg = replace(settings, blender_render_dir=tmp_path)
    monkeypatch.setenv("NODEHQ_ALERT_GRACE_SECONDS", "0")
    monkeypatch.setenv("NODEHQ_ALERT_WEBHOOK_URL", "https://receiver.invalid")
    scanning, release, recovered = threading.Event(), threading.Event(), threading.Event()
    snapshots = iter([snapshot("offline"), snapshot()])
    posted = []

    def inspect(*args):
        scanning.set()
        assert release.wait(5)
        return {"frames_done": 0, "frames_total": 2, "last_frame_mtime": None}

    async def receive(transport, url, body, headers):
        posted.append(json.loads(body)["event"])
        if posted[-1] == "alert.online":
            recovered.set()
        return True

    monkeypatch.setattr(alerts, "get_fleet_status", lambda **kwargs: (next(snapshots), None))
    monkeypatch.setattr(alerts.shutil, "disk_usage", lambda path: SimpleNamespace(total=100, free=90))
    monkeypatch.setattr(alerts, "inspect_render_progress", inspect)
    monkeypatch.setattr(alerts, "_post", receive)
    with authenticated(cfg) as client, ThreadPoolExecutor(max_workers=1) as pool:
        feed = client.app.state.alerts
        feed.observe_fleet(snapshot())
        background = pool.submit(feed.sample, cfg)
        try:
            assert scanning.wait(2)
            assert client.get("/api/fleet").is_success
            assert recovered.wait(2)
            assert posted == ["alert.offline", "alert.online"]
        finally:
            release.set()
        assert [event["code"] for event in background.result(timeout=2)] == ["alert.offline"]


def test_active_render_survives_restart_and_frame_deletion(tmp_path):
    path = tmp_path / "history"
    config = AlertConfig(stall_seconds=10)
    feed = Alerts(Activity(path), config)
    first = {"frames_done": 1, "frames_total": 3, "last_frame_mtime": 10}
    latest = dict(first, frames_done=2, last_frame_mtime=18)
    feed.observe_render(first, now=10)
    feed.observe_render(latest, now=18)

    feed = Alerts(Activity(path), config)
    assert not feed.observe_render(first, now=21)  # Newest frame was deleted.
    assert not feed.observe_render(latest, now=22)
    assert [e["code"] for e in feed.activity.recent()] == ["job.started"]

    feed = Alerts(Activity(path), config)
    complete = dict(first, frames_done=3, last_frame_mtime=24)
    feed.observe_render(complete, now=24)
    feed.observe_render(complete, now=25)
    assert [e["code"] for e in feed.activity.recent()] == ["job.complete", "job.started"]


def test_completed_render_requires_new_writes_after_deletion(tmp_path):
    path = tmp_path / "history"
    config = AlertConfig(stall_seconds=10)
    feed = Alerts(Activity(path), config)
    progress = {"frames_done": 2, "frames_total": 3, "last_frame_mtime": 15}
    feed.observe_render(progress, now=15)
    completed = dict(progress, frames_done=3, last_frame_mtime=20)
    feed.observe_render(completed, now=20)
    for restart in (False, True):
        if restart:
            feed = Alerts(Activity(path), config)
        assert not feed.observe_render(progress, now=90)
        assert not feed.observe_render(dict(progress, last_frame_mtime=20), now=100)
        assert not feed.observe_render(completed, now=101)
        assert [e["code"] for e in feed.activity.recent()] == ["job.complete", "job.started"]
    assert not feed.observe_render(dict(progress, last_frame_mtime=110), now=111)
    assert feed.activity.recent(1)[0]["code"] == "job.started"
    assert feed.observe_render(dict(progress, last_frame_mtime=110), now=120)


@pytest.mark.parametrize("change", ["directory", "target"])
def test_render_checkpoint_and_cooldown_belong_to_project(settings, tmp_path, monkeypatch, change):
    path = tmp_path / "history"
    cfg = replace(settings, blender_render_dir=tmp_path / "private-project", blender_total_frames=8)
    config = AlertConfig(stall_seconds=10, cooldown_seconds=300)
    monkeypatch.setattr(alerts, "get_fleet_status", lambda **kwargs: (snapshot(disk=96), None))
    monkeypatch.setattr(alerts.shutil, "disk_usage", lambda path: SimpleNamespace(total=100, free=90))
    monkeypatch.setattr(alerts, "inspect_render_progress", lambda directory, target: {
        "frames_done": 2, "frames_total": target, "last_frame_mtime": 10,
    })
    assert [e["code"] for e in Alerts(Activity(path), config).sample(cfg)] == ["alert.disk", "alert.stalled"]
    assert "private-project" not in path.read_text()
    assert not Alerts(Activity(path), config).sample(cfg)
    if change == "directory":
        cfg = replace(cfg, blender_render_dir=tmp_path / "second")
    else:
        cfg = replace(cfg, blender_total_frames=9)
    restarted = Alerts(Activity(path), config)
    assert [e["code"] for e in restarted.sample(cfg)] == ["alert.stalled"]
    assert [e["code"] for e in restarted.activity.recent(kind="job")] == ["job.started", "job.started"]


def test_cancel_only_records_incomplete_transfers(client, settings):
    (settings.file_browser_root / "finished.txt").touch()
    for name, complete in (("finished.txt", True), ("partial.txt", False)):
        transfer = client.post("/api/transfers", json={"name": name, "size": 0}).json()
        url = "/api/transfers/" + transfer["id"]
        if complete:
            assert client.post(url + "/complete", json={"sha256": hashlib.sha256(b"").hexdigest()}).is_success
        result = client.delete(url)
        assert result.is_success
        if complete:
            assert result.json() == {"ok": True, "done": True, "path": "finished (2).txt"}
            assert client.get(url).json()["done"]
            assert (settings.file_browser_root / "finished (2).txt").is_file()
        else:
            assert result.json() == {"ok": True}
            assert client.get(url).status_code == 404
    assert [e["code"] for e in client.get("/api/timeline?kind=transfer").json()["events"]] == [
        "transfer.canceled", "transfer.started", "transfer.complete", "transfer.started",
    ]


@pytest.mark.parametrize("query", ["demo=true", "demo=0&demo=1", "demo=YES&demo=0"])
def test_demo_query_never_selects_live_activity(client, query):
    live = client.app.state.alerts.activity
    live.add("alert.disk", "private-peer")
    for endpoint in ("alerts", "timeline"):
        response = client.get(f"/api/{endpoint}?{query}")
        assert response.json()["mode"] == "demo"
        assert "private-peer" not in response.text
    assert client.post("/api/alerts/test?" + query).status_code == 403
    assert len(live.recent()) == 1
    with client.websocket_connect("ws://localhost/ws/terminal?" + query, headers={"Origin": "http://localhost"}) as ws:
        assert ws.receive_json()["mode"] == "demo"


def test_activity_without_posix_flags(tmp_path, monkeypatch):
    path = tmp_path / "activity.jsonl"
    monkeypatch.delattr(os, "O_NONBLOCK", raising=False)
    monkeypatch.delattr(os, "fchmod", raising=False)
    event = Activity(path).add("device.online", "lab")
    assert Activity(path).recent() == [event]


def test_dotted_device_alert_and_timeline(tmp_path):
    path = tmp_path / "activity.jsonl"
    feed = Alerts(Activity(path), AlertConfig(grace_seconds=0))
    feed.observe_fleet(snapshot(device="office.pc"), now=1)
    event, = feed.observe_fleet(snapshot("offline", device="office.pc"), now=2)
    assert event["code"] == "alert.offline" and event["device_id"] == "office.pc"
    restored = Alerts(Activity(path), AlertConfig())
    assert restored.timeline(1, "alert", "office.pc")[0]["id"] == event["id"]
    assert restored.activity.recent(device_id="office.pc")[0]["id"] == event["id"]


def test_blank_timeline_filters(client):
    events = client.get("/api/timeline?demo=1").json()["events"]
    assert events and client.get("/api/timeline?demo=1&kind=&device_id=").json()["events"] == events
    filtered = client.get("/api/timeline?demo=1&kind=device&device_id=").json()["events"]
    assert filtered == [e for e in events if e["kind"] == "device"]


@pytest.mark.parametrize("path", ["/api/terminal/key", "/api/transfers"])
@pytest.mark.parametrize("local", [True, False])
def test_demo_rejects_before_body_validation(settings, path, local):
    with authenticated(replace(settings, demo_mode=local)) as client:
        response = client.post(path if local else path + "?demo=1&demo=0", json={})
        assert response.status_code == 403
        expected = "Terminal keys require live tmux" if path == "/api/terminal/key" else "Read-only demo"
        assert response.json()["detail"] == expected
