from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from nodehq.config import Settings
from nodehq.main import ClipboardEdit, create_app
from nodehq.services import clipboard
from nodehq.services.v2_hub import NodeHQV2Manager

API = "/api/clipboard"


def push(client: TestClient, **payload) -> dict:
    response = client.post(API, json=payload)
    assert response.status_code == 200
    return response.json()


def test_formats_and_legacy_contract(client: TestClient) -> None:
    legacy = push(client, text="café", source_device="iPhone")
    assert UUID(legacy["id"]).version == 4
    assert legacy["kind"] == "text"
    assert legacy["body"] == legacy["text"] == "café"
    assert legacy["bytes"] == 5
    assert legacy["source_device"] == "iPhone"
    assert legacy["created_at"] == legacy["updated_at"]
    assert legacy["ttl_expires_at"] is None
    assert not legacy["pinned"] and not legacy["sensitive"]
    url = push(client, body="https://example.org/docs")
    assert url["kind"] == "url"
    text = push(client, body="https://example.org and some text")
    assert text["kind"] == "text"
    snippet = push(client, kind="snippet", body="a" * 121)
    assert snippet["preview"] == "a" * 120
    listing = client.get(API).json()
    assert listing["latest"] == snippet
    assert listing["history"] == [snippet, text, url, legacy]
    assert listing["max_bytes"] == 100 * 1024
    assert client.post(API, json={"body": "é" * 51201}).status_code == 400


@pytest.mark.parametrize("extra", [{"ttl_seconds": -1}, {"ttl_seconds": True}, {"sensitive": "false"},
                                   {"kind": "file"}, {"body": 42}])
def test_bad_input_never_echoes_content(client: TestClient, extra: dict) -> None:
    response = client.post(API, json={"body": "illustrative words", **extra})
    assert response.status_code == 400
    assert "illustrative words" not in response.text
    assert client.get(API).json()["latest"] is None


def test_reveal_only_requested_item(client: TestClient) -> None:
    a = push(client, body="first sample", sensitive=True)
    b = push(client, text="second sample", sensitive=True)
    for reveal in (None, "missing", a["id"], b["id"]):
        response = client.get(API, params={"reveal": reveal} if reveal else {})
        assert response.headers["cache-control"] == "no-store"
        listing = response.json()
        assert listing["latest"] == listing["history"][0]
        for actual, original in zip(listing["history"], [b, a], strict=True):
            if original["id"] == reveal:
                assert actual["text"] == actual["body"] == original["text"]
            else:
                assert original["text"] not in response.text
                assert not actual["body"] and not actual["text"]
                assert actual["preview"] != original["preview"]
    assert b["body"] not in client.post(f"{API}/{b['id']}/pin").text


def test_edit_delete_and_cap(client: TestClient) -> None:
    clip = push(client, body="one", kind="snippet")
    path = f"{API}/{clip['id']}"
    assert client.put(path, json={"body": "two"}).status_code == 400
    assert client.post(path + "/pin").json()["pinned"]
    for n in range(6):
        push(client, text=f"row {n}")
    history = client.get(API).json()["history"]
    assert [c["text"] for c in history] == [f"row {n}" for n in reversed(range(1, 6))] + ["one"]
    assert client.put(path, json={"body": "x" * 102401}).status_code == 400
    edited = client.put(path, json={"body": "two\nlines"}).json()
    assert edited["kind"] == "snippet" and edited["id"] == clip["id"]
    assert edited["body"] == edited["text"] == edited["preview"] == "two\nlines"
    assert client.put(path, json={"kind": "text", "body": "three"}).json()["kind"] == "text"
    assert not client.post(path + "/unpin").json()["pinned"]
    history = client.get(API).json()["history"]
    assert len(history) == 5 and history[0]["text"] == "three"
    assert client.delete(path).is_success
    assert client.delete(path).status_code == 404
    assert client.post(path + "/pin").status_code == 404
    assert client.put(path, json={"body": "four"}).status_code == 404


@pytest.mark.parametrize("trigger", ["sweep", "read", "write"])
def test_expiry_and_reload(client: TestClient, settings: Settings, tmp_path: Path,
                           monkeypatch: pytest.MonkeyPatch, trigger: str) -> None:
    now = 1000.0
    monkeypatch.setattr(clipboard, "time", SimpleNamespace(time=lambda: now))
    pin = push(client, body="keep this sample", ttl_seconds=1, sensitive=True)
    path = f"{API}/{pin['id']}"
    assert client.post(path + "/pin").json()["ttl_expires_at"] is None
    transient = push(client, body="temporary example", ttl_seconds=1)
    assert transient["ttl_expires_at"] == now + 1
    file = tmp_path / "state/clipboard.json"
    assert file.stat().st_mode & 0o777 == 0o600
    assert len(NodeHQV2Manager(settings).get_clipboard(False)["history"]) == 2
    now += 1
    if trigger == "sweep":
        client.app.state.v2.sweep_clipboards()
    elif trigger == "read":
        assert len(client.get(API).json()["history"]) == 1
    else:
        assert client.post(f"{API}/{transient['id']}/pin").status_code == 404
    assert transient["body"] not in file.read_text()
    restored = NodeHQV2Manager(settings).get_clipboard(False, pin["id"])["latest"]
    assert restored["pinned"] and restored["text"] == pin["text"]
    assert client.put(path, json={"body": "updated sample"}).is_success
    assert client.post(path + "/unpin").json()["ttl_expires_at"] is None
    assert client.delete(path).is_success
    assert NodeHQV2Manager(settings).get_clipboard(False)["latest"] is None
    audit = (tmp_path / "audit.jsonl").read_text()
    assert all(body not in audit for body in [transient["body"], pin["body"], "updated sample"])
    events = [json.loads(line) for line in audit.splitlines()]
    assert all(set(e) == {"time", "actor", "event", "clip_id"} for e in events)
    assert all(e["time"] for e in events)
    expired = next(e for e in events if e["event"] == "clipboard.expire")
    assert expired["clip_id"] == transient["id"] and expired["actor"] is None
    assert all(e["actor"] for e in events if e["event"] != "clipboard.expire")
    assert {e["event"] for e in events} == {
        "clipboard." + key for key in ["push", "expire", "pin", "edit", "unpin", "delete"]
    }


@pytest.mark.parametrize("raw", ["{", '[{"id":"missing-fields"}]', "null"])
def test_corrupt_state(settings: Settings, tmp_path: Path, raw: str) -> None:
    file = tmp_path / "state/clipboard.json"
    file.parent.mkdir()
    file.write_text(raw)
    manager = NodeHQV2Manager(settings)
    assert manager.get_clipboard(False)["latest"] is None
    manager.push_clipboard("recovered", demo=False)
    assert json.loads(file.read_text())[0]["body"] == "recovered"


@pytest.mark.parametrize("mode", ["server", "request", "hosted"])
def test_demo_isolation(settings: Settings, tmp_path: Path, mode: str) -> None:
    cfg = replace(settings, demo_mode=mode != "request", hosted_demo=mode == "hosted")
    with TestClient(create_app(cfg), base_url="http://localhost", headers={"X-API-Token": cfg.api_token}) as demo:
        demo.params = {"demo": int(mode == "request")}
        assert demo.get(API).json()["latest"] is None
        post = demo.post(API, json={"text": "sample", "source_device": "custom label"})
        assert post.status_code == (403 if mode == "hosted" else 200)
        latest = demo.get(API).json()["latest"]
        if mode == "hosted":
            assert latest is None
        else:
            assert latest["text"] == "sample" and latest["source_device"] == "Browser"
        path = f"{API}/{latest['id'] if latest else 'unknown'}"
        for method, suffix in [("PUT", ""), ("DELETE", ""), ("POST", "/pin"), ("POST", "/unpin")]:
            response = demo.request(method, path + suffix, json={"body": "test edit"})
            assert response.status_code == 403
            assert response.json()["error"] == "demo_readonly"
        assert demo.get(API).json()["latest"] == latest
    assert not (tmp_path / "state").exists()


def test_request_demo_cannot_reveal_or_change_live_clip(client: TestClient, tmp_path: Path) -> None:
    live = push(client, text="live-only sample", sensitive=True)
    before = (tmp_path / "state/clipboard.json").read_bytes()
    assert client.get(API, params={"demo": 1, "reveal": live["id"]}).json()["history"] == []
    assert client.delete(f"{API}/{live['id']}?demo=1").status_code == 403
    assert (tmp_path / "state/clipboard.json").read_bytes() == before


def test_duplicate_ids_in_state_are_rejected(settings: Settings, tmp_path: Path) -> None:
    item = NodeHQV2Manager(settings).push_clipboard("first", demo=False, sensitive=True)
    file = tmp_path / "state/clipboard.json"
    file.write_text(json.dumps([item, dict(item, body="second")]))
    assert NodeHQV2Manager(settings).get_clipboard(False, item["id"])["history"] == []


def test_background_sweep_without_reads(settings: Settings, tmp_path: Path,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    monkeypatch.setattr("nodehq.main.CLIPBOARD_SWEEP_SECONDS", 0.02)
    with TestClient(create_app(settings), base_url="http://localhost",
                    headers={"X-API-Token": settings.api_token}) as client:
        push(client, text="brief sample", ttl_seconds=0.05)
        file = tmp_path / "state/clipboard.json"
        deadline = time.monotonic() + 2
        while json.loads(file.read_text()) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert json.loads(file.read_text()) == []


def test_failed_replace_keeps_previous_state(settings: Settings, tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_replace(*args) -> None:
        raise OSError("Failed to save")

    manager = NodeHQV2Manager(settings)
    original = manager.push_clipboard("saved sample", demo=False)
    monkeypatch.setattr(clipboard.os, "replace", fail_replace)
    with pytest.raises(OSError):
        manager.push_clipboard("unsaved sample", demo=False)
    assert manager.get_clipboard(False)["history"] == [original]
    assert NodeHQV2Manager(settings).get_clipboard(False)["history"] == [original]
    assert list((tmp_path / "state").iterdir()) == [tmp_path / "state/clipboard.json"]


def test_corrupt_state_is_moved_aside(settings: Settings, tmp_path: Path) -> None:
    file = tmp_path / "state/clipboard.json"
    file.parent.mkdir()
    file.write_text("{")
    manager = NodeHQV2Manager(settings)
    assert manager.get_clipboard(False)["latest"] is None
    corrupt = tmp_path / "state/clipboard.json.corrupt"
    assert corrupt.read_text() == "{"
    manager.push_clipboard("recovered", demo=False)
    assert corrupt.read_text() == "{"
    assert json.loads(file.read_text())[0]["body"] == "recovered"


def test_pinned_limit(client: TestClient) -> None:
    ids = []
    for n in range(51):
        clip_id = push(client, body=f"pin {n}")["id"]
        ids.append(clip_id)
        if n < 50:
            assert client.post(f"{API}/{clip_id}/pin").status_code == 200
    blocked = client.post(f"{API}/{ids[50]}/pin")
    assert blocked.status_code == 400
    assert "50" in blocked.json()["detail"]
    assert client.post(f"{API}/{ids[0]}/pin").json()["pinned"]
    history = client.get(API).json()["history"]
    assert sum(1 for clip in history if clip["pinned"]) == 50


def test_sensitive_default_ttl(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    now = 5000.0
    monkeypatch.setattr(clipboard, "time", SimpleNamespace(time=lambda: now))
    sensitive = push(client, body="secret sample", sensitive=True)
    assert sensitive["ttl_expires_at"] == now + 300
    plain = push(client, body="plain sample")
    assert plain["ttl_expires_at"] is None
    explicit = push(client, body="timed sample", sensitive=True, ttl_seconds=60)
    assert explicit["ttl_expires_at"] == now + 60


def test_unauthenticated_clipboard_writes_are_rejected(settings: Settings) -> None:
    with TestClient(create_app(settings), base_url="http://localhost") as anon:
        clip_id = "00000000-0000-4000-8000-000000000001"
        for method, suffix in [("DELETE", ""), ("POST", "/pin"), ("POST", "/unpin"), ("PUT", "")]:
            response = anon.request(method, f"{API}/{clip_id}{suffix}", json={"body": "nope"})
            assert response.status_code == 401


def test_demo_handler_does_not_touch_live_store(settings: Settings, tmp_path: Path) -> None:
    live = NodeHQV2Manager(settings)
    saved = live.push_clipboard("live sample", demo=False)
    before = (tmp_path / "state/clipboard.json").read_bytes()
    demo_clip = live.push_clipboard("demo sample", demo=True)
    live.change_clipboard(demo_clip["id"], "pin", demo=True)
    assert live.get_clipboard(True)["latest"]["pinned"]
    assert (tmp_path / "state/clipboard.json").read_bytes() == before
    assert live.get_clipboard(False)["latest"]["id"] == saved["id"]
    assert not live.get_clipboard(False)["latest"]["pinned"]


@pytest.mark.parametrize("action", ["delete", "pin", "unpin", "edit"])
def test_demo_write_handlers_reject_before_storage(
    client: TestClient, tmp_path: Path, action: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(clipboard, "time", SimpleNamespace(time=lambda: 5000.0))
    clip_id = push(client, body="unchanged")["id"]
    if action == "unpin":
        assert client.post(f"{API}/{clip_id}/pin").status_code == 200
    store = tmp_path / "state/clipboard.json"
    before = store.read_bytes()
    live = client.app.state.v2.get_clipboard(False)
    route = next(r for r in client.app.routes if r.name == f"api_clipboard_{action}")
    request = Request({"type": "http", "app": client.app, "query_string": b"demo=true"})
    kwargs = {"payload": ClipboardEdit(body="changed")} if action == "edit" else {}
    response = route.endpoint(clip_id=clip_id, request=request, demo=True, **kwargs)
    assert response.status_code == 403
    assert json.loads(response.body)["error"] == "demo_readonly"
    assert store.read_bytes() == before
    assert client.app.state.v2.get_clipboard(False) == live
