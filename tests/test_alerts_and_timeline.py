"""Local-only alert detection, delivery, audit projection and isolation contracts."""

import hashlib
import json
import os
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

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
    monkeypatch.setattr(alerts, "get_fleet_status", lambda **kwargs: next(snapshots))
    sent = []
    monkeypatch.setattr(alerts, "deliver", lambda config, event: sent.append(event["code"]))
    feed = Alerts(Activity(), AlertConfig(disk_percent=85, grace_seconds=0))
    feed.sample(cfg)
    feed.sample(cfg)
    assert sent == ["alert.disk", "alert.stalled", "alert.offline"]


def test_api_fleet_snapshot_drives_alerts(settings, monkeypatch):
    monkeypatch.setenv("NODEHQ_ALERT_GRACE_SECONDS", "0")
    snapshots = iter([snapshot(), snapshot("offline"), snapshot()])
    monkeypatch.setattr("nodehq.main.get_fleet_status", lambda **kwargs: next(snapshots))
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
    monkeypatch.setattr(alerts, "get_fleet_status", lambda **kwargs: snapshot())
    monkeypatch.setattr(alerts, "inspect_render_progress", MagicMock(side_effect=OSError))
    send = MagicMock()
    monkeypatch.setattr(alerts, "deliver", send)
    feed.sample(replace(settings, blender_render_dir=tmp_path))
    send.assert_called_once()
    assert send.call_args.args[1]["code"] == "alert.disk"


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
    ntfy, hook = MagicMock(), MagicMock()
    monkeypatch.setattr(alerts.http.client, "HTTPSConnection", ntfy)
    monkeypatch.setattr(alerts.http.client, "HTTPConnection", hook)
    for connection in (ntfy, hook):
        connection.return_value.getresponse.return_value.__enter__.return_value.status = 204
    with authenticated(settings) as client:
        response = client.post("/api/alerts/test")
        assert response.json()["delivery"] == {"ntfy": True, "webhook": True}
        ntfy.assert_called_once_with("notify.invalid", None, timeout=4)
        hook.assert_called_once_with("receiver", 8123, timeout=4)
        send = ntfy.return_value.request.call_args
        assert send.args == ("POST", "/private-topic")
        assert send.kwargs["headers"]["Authorization"] == "Bearer fixture-only"
        assert b"NodeHQ test alert" in send.kwargs["body"]
        send = hook.return_value.request.call_args
        assert send.args == ("POST", "/hooks/opaque?key=fixture-query")
        assert "Authorization" not in send.kwargs["headers"]
        payload = json.loads(send.kwargs["body"])
        assert payload["content"] == payload["text"] and payload["event"] == "alert.test"
        assert "device_id" not in payload
        ntfy.return_value.request.side_effect = TimeoutError("fixture-only")
        hook.return_value.getresponse.return_value.__enter__.return_value.status = 302
        failed = client.post("/api/alerts/test")
        assert failed.json()["delivery"] == {"ntfy": False, "webhook": False}
        assert hook.call_count == 2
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
