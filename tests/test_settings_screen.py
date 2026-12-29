"""Tests for NodeHQ v1.4 Device Settings Screen (GET/PUT /api/settings/devices)."""

from __future__ import annotations

import asyncio
import colorsys
import json
import os
import re
import stat
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from nodehq.devices import clear_devices_cache, load_wol_allowlist
from nodehq.main import SETTINGS_MAX_BYTES, STATIC_DIR, create_app
from nodehq.services.device_settings import allowed_icon_keys


SAMPLE_TAILSCALE_STATUS = {
    "MagicDNSSuffix": "example.tailnet.ts.net",
    "Self": {
        "ID": "self-1",
        "HostName": "mac-studio",
        "DNSName": "mac-studio.tailnet.ts.net.",
        "TailscaleIPs": ["100.64.0.11"],
        "OS": "macOS",
        "Online": True,
    },
    "Peer": {
        "p1": {
            "ID": "p1",
            "HostName": "mini-pc",
            "DNSName": "mini-pc.tailnet.ts.net.",
            "TailscaleIPs": ["100.64.0.40"],
            "OS": "linux",
            "Online": True,
            "CurAddr": "192.0.2.40:41641",
        },
        "p2": {
            "ID": "p2",
            "HostName": "workstation-pc",
            "DNSName": "workstation-pc.tailnet.ts.net.",
            "TailscaleIPs": ["100.64.0.12"],
            "OS": "windows",
            "Online": True,
            "CurAddr": "192.0.2.12:41641",
        },
    },
}


def _setup_devices_file(tmp_path: Path, monkeypatch, data: dict | None = None) -> Path:
    path = tmp_path / "devices.local.json"
    if data is not None:
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    clear_devices_cache()
    return path


URL = "/api/settings/devices"
FIELDS = ("aliases", "icons", "groups", "primary", "revision")


def _payload(client, **kwargs):
    response = client.get(URL, **kwargs)
    assert response.status_code == 200
    data = response.json()
    return {field: data[field] for field in FIELDS}


def _audit_events(audit_path: Path) -> list[dict]:
    if not audit_path.exists():
        return []
    return [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_get_settings_devices_live_happy_path_and_no_secret_leaks(client: TestClient, tmp_path: Path, monkeypatch) -> None:
    devices_path = _setup_devices_file(
        tmp_path,
        monkeypatch,
        {
            "aliases": {"mini-pc": "Build Box", "offline-node": "Archive NAS"},
            "icons": {"mini-pc": "ai", "offline-node": "linux"},
            "primary": ["mini-pc"],
            "groups": {"mini-pc": "Build Lab"},
            "lan_devices": [
                {
                    "id": "alienware-pc",
                    "name": "Alienware PC",
                    "hostname": "alienware-pc",
                    "lan_ip": "192.0.2.25",
                    "mac": "02:00:00:00:00:25",
                    "icon": "gaming",
                }
            ],
            "WOL_ALLOWLIST_JSON": {"alienware-pc": "02:00:00:00:00:25"},
        },
    )
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: SAMPLE_TAILSCALE_STATUS)

    res = client.get("/api/settings/devices")
    assert res.status_code == 200
    body = res.json()
    assert body["mode"] == "live"
    assert body["read_only"] is False
    assert body["aliases"] == {"mini-pc": "Build Box", "offline-node": "Archive NAS"}
    assert body["icons"] == {"mini-pc": "ai", "offline-node": "linux"}
    assert body["primary"] == ["mini-pc"]
    assert body["groups"] == {"mini-pc": "Build Lab"}

    icon_keys = {item["key"] for item in body["available_icons"]}
    assert icon_keys == allowed_icon_keys()
    assert {"mac", "windows", "gaming", "linux", "iphone", "ipad", "ai", "shared"} <= icon_keys
    assert all(item["url"].startswith("/static/devices/") for item in body["available_icons"])

    by_key = {row["key"]: row for row in body["devices"]}
    assert {"mac-studio", "mini-pc", "workstation-pc", "alienware-pc", "offline-node"} <= set(by_key)
    assert by_key["mini-pc"]["alias"] == "Build Box"
    assert by_key["mini-pc"]["icon"] == "ai"
    assert by_key["mini-pc"]["group"] == "Build Lab"
    assert by_key["mini-pc"]["primary"] is True
    assert by_key["offline-node"]["status"] == "saved_override"

    # Never expose raw host filesystem paths, MAC addresses, or WoL allowlists.
    raw_text = res.text
    assert str(devices_path) not in raw_text
    assert str(tmp_path) not in raw_text
    assert "02:00:00:00:00:25" not in raw_text
    assert "WOL_ALLOWLIST_JSON" not in raw_text


def test_put_atomic_save_and_immediate_fleet_reflection(settings, tmp_path: Path, monkeypatch) -> None:
    devices_path = _setup_devices_file(tmp_path, monkeypatch, None)
    audit_path = tmp_path / "settings_audit.jsonl"
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: SAMPLE_TAILSCALE_STATUS)

    cfg = replace(settings, audit_log=audit_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://localhost", headers={"X-API-Token": cfg.api_token}) as client:
        before = client.get("/api/fleet").json()
        before_by_host = {d["hostname"]: d for d in before["devices"]}
        assert before_by_host["mini-pc.tailnet.ts.net"]["name"] == "mini-pc"
        assert before_by_host["mini-pc.tailnet.ts.net"]["tier"] == "other"
        assert before_by_host["workstation-pc.tailnet.ts.net"]["tier"] == "primary"

        payload = {
            "revision": _payload(client)["revision"],
            "aliases": {"mini-pc": "Studio Build Node", "workstation-pc": "Alienware PC"},
            "icons": {"mini-pc": "ai", "workstation-pc": "gaming"},
            "primary": ["mini-pc"],
            "groups": {"mini-pc": "Studio", "workstation-pc": "Secondary"},
        }
        put_res = client.put("/api/settings/devices", json=payload)
        assert put_res.status_code == 200
        saved = put_res.json()
        assert saved["ok"] is True
        assert saved["saved"] is True
        assert saved["aliases"] == payload["aliases"]
        assert saved["icons"] == payload["icons"]
        assert saved["primary"] == ["mini-pc"]
        assert saved["groups"] == payload["groups"]

        # Immediate reflection in GET /api/fleet without restarting the server.
        after = client.get("/api/fleet").json()
        after_by_host = {d["hostname"]: d for d in after["devices"]}
        mini = after_by_host["mini-pc.tailnet.ts.net"]
        win = after_by_host["workstation-pc.tailnet.ts.net"]
        assert mini["name"] == "Studio Build Node"
        assert mini["image"] == "/static/devices/ai-node.svg"
        assert mini["tier"] == "primary"
        assert mini["group"] == "Studio"
        assert win["name"] == "Alienware PC"
        assert win["image"] == "/static/devices/gaming-pc.png"
        assert win["tier"] == "other"
        assert win["group"] == "Secondary"

    # No leftover temporary files from atomic write.
    assert devices_path.is_file()
    assert not list(tmp_path.glob(".devices.local.*.tmp"))

    # Audit log recorded the save.
    events = _audit_events(audit_path)
    assert any(ev["event"] == "settings.devices.save" and ev["result"] == "ok" and ev["actor"] == "token" for ev in events)


def test_put_preserves_lan_devices_and_extra_keys(client: TestClient, tmp_path: Path, monkeypatch) -> None:
    original = {
        "_comment": "Keep my local notes intact.",
        "aliases": {"old-node": "Old Name"},
        "icons": {"old-node": "linux"},
        "primary": ["old-node"],
        "lan_devices": [
            {
                "id": "render-node",
                "name": "Render Workstation",
                "hostname": "render-node",
                "match": ["render-node"],
                "subtitle": "Studio LAN",
                "os": "Windows 11",
                "lan_ip": "192.0.2.12",
                "mac": "02:00:00:00:00:12",
                "icon": "gaming",
            }
        ],
        "WOL_ALLOWLIST_JSON": {"backup-rig": "02:00:00:00:00:99"},
        "custom_section": {"keep": True, "items": [1, 2, 3]},
    }
    devices_path = _setup_devices_file(tmp_path, monkeypatch, original)
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: SAMPLE_TAILSCALE_STATUS)

    res = client.put(
        "/api/settings/devices",
        json={
            "revision": _payload(client)["revision"],
            "aliases": {"mini-pc": "Linux Builder"},
            "icons": {"mini-pc": "linux"},
            "primary": ["mini-pc"],
            "groups": {"mini-pc": "CI"},
        },
    )
    assert res.status_code == 200

    on_disk = json.loads(devices_path.read_text(encoding="utf-8"))
    assert on_disk["_comment"] == original["_comment"]
    assert on_disk["lan_devices"] == original["lan_devices"]
    assert on_disk["WOL_ALLOWLIST_JSON"] == original["WOL_ALLOWLIST_JSON"]
    assert on_disk["custom_section"] == original["custom_section"]
    assert on_disk["aliases"] == {"mini-pc": "Linux Builder"}
    assert on_disk["icons"] == {"mini-pc": "linux"}
    assert on_disk["primary"] == ["mini-pc"]
    assert on_disk["groups"] == {"mini-pc": "CI"}

    # Wake-on-LAN allowlist still resolves both preserved targets.
    assert load_wol_allowlist() == {
        "render-node": "02:00:00:00:00:12",
        "backup-rig": "02:00:00:00:00:99",
    }


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions check")
def test_put_enforces_0600_permissions(client: TestClient, tmp_path: Path, monkeypatch) -> None:
    devices_path = _setup_devices_file(tmp_path, monkeypatch, {"aliases": {}})
    os.chmod(devices_path, 0o644)
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: SAMPLE_TAILSCALE_STATUS)

    res = client.put(
        "/api/settings/devices",
        json={**_payload(client), "aliases": {"mini-pc": "Private Box"}},
    )
    assert res.status_code == 200
    assert stat.S_IMODE(devices_path.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"icons": {"mini-pc": "not-a-real-icon"}},
        {"icons": {"mini-pc": "../icon-192.png"}},
        {"icons": {"mini-pc": "mac-studio.png"}},
        {"aliases": {"mini-pc": "A" * 65}},
        {"aliases": {"mini-pc": "   "}},
        {"aliases": {"mini-pc": "Line1\nLine2"}},
        {"groups": {"mini-pc": "G" * 33}},
        {"groups": {"mini-pc": "Bad\tGroup"}},
        {"aliases": {"../escape": "Bad Key"}},
        {"aliases": {"bad host name": "Spaces"}},
        {"aliases": {"": "Empty Key"}},
        {"primary": ["bad/key"]},
        {"lan_devices": [{"id": "injected", "mac": "02:00:00:00:00:12"}]},
        {"WOL_ALLOWLIST_JSON": {"injected": "02:00:00:00:00:12"}},
        {"aliases": ["wrong-type"]},
        {"icons": "wrong-type"},
        {"primary": "wrong-type"},
        {"groups": ["wrong-type"]},
        ["not-an-object"],
    ],
)
def test_put_validation_errors_reject_and_do_not_mutate_file(settings, tmp_path: Path, monkeypatch, bad_payload) -> None:
    initial = {"aliases": {"mini-pc": "Original"}, "lan_devices": [{"id": "keep-me", "name": "Keep Me"}]}
    devices_path = _setup_devices_file(tmp_path, monkeypatch, initial)
    audit_path = tmp_path / "validation_audit.jsonl"
    cfg = replace(settings, audit_log=audit_path)

    with TestClient(create_app(cfg), base_url="http://localhost", headers={"X-API-Token": cfg.api_token}) as client:
        if isinstance(bad_payload, dict):
            bad_payload = {**_payload(client), **bad_payload}
        res = client.put("/api/settings/devices", json=bad_payload)
        assert res.status_code == 400

    assert json.loads(devices_path.read_text(encoding="utf-8")) == initial
    events = _audit_events(audit_path)
    assert any(ev["event"] == "settings.devices.save" and ev["result"] == "rejected" for ev in events)


def test_put_rejects_malformed_json_body(client: TestClient, tmp_path: Path, monkeypatch) -> None:
    _setup_devices_file(tmp_path, monkeypatch, {"aliases": {}})
    res = client.put(
        "/api/settings/devices",
        content=b"{not valid json",
        headers={"Content-Type": "application/json"},
    )
    assert res.status_code == 400


def test_put_refuses_corrupt_existing_json_and_symlinks(client: TestClient, tmp_path: Path, monkeypatch) -> None:
    corrupt = tmp_path / "devices.local.json"
    corrupt.write_text("{corrupt", encoding="utf-8")
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(corrupt))
    clear_devices_cache()

    res = client.put("/api/settings/devices", json={"aliases": {"mini-pc": "Safe"}})
    assert res.status_code == 409
    assert corrupt.read_text(encoding="utf-8") == "{corrupt"

    if os.name == "posix":
        target = tmp_path / "target.json"
        target.write_text('{"keep": true}', encoding="utf-8")
        link = tmp_path / "symlink.devices.json"
        link.symlink_to(target)
        monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(link))
        clear_devices_cache()
        res_link = client.put("/api/settings/devices", json={"aliases": {"mini-pc": "Safe"}})
        assert res_link.status_code == 409
        assert json.loads(target.read_text(encoding="utf-8")) == {"keep": True}


@pytest.mark.parametrize("mode", ["server-demo", "hosted-demo", "query-demo"])
def test_demo_mode_get_is_isolated_and_put_returns_403(settings, tmp_path: Path, monkeypatch, mode: str) -> None:
    devices_path = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(devices_path))
    clear_devices_cache()

    def forbidden(*args, **kwargs):
        pytest.fail("Demo mode must never read local devices.local.json")

    monkeypatch.setattr("nodehq.services.device_settings.local_devices", forbidden)
    monkeypatch.setattr("nodehq.services.fleet._local_config", forbidden)

    cfg = replace(
        settings,
        demo_mode=mode != "query-demo",
        hosted_demo=mode == "hosted-demo",
    )
    headers = {"Origin": "http://localhost"}
    if mode != "hosted-demo":
        headers["X-API-Token"] = cfg.api_token
    params = {"demo": "1"} if mode == "query-demo" else {}

    with TestClient(create_app(cfg), base_url="http://localhost", headers=headers) as client:
        get_res = client.get("/api/settings/devices", params=params)
        assert get_res.status_code == 200
        body = get_res.json()
        assert body["mode"] == "demo"
        assert body["read_only"] is True
        assert len(body["devices"]) == 6
        assert body["aliases"] == {}
        assert body["revision"] is None
        assert "Alienware PC" in {row["name"] for row in body["devices"]}

        put_res = client.put(
            "/api/settings/devices",
            params=params,
            json={"aliases": {"mac-studio": "Should Not Save"}},
        )
        assert put_res.status_code == 403
        assert put_res.json()["detail"] == "Read-only demo"

    assert not devices_path.exists()


def test_auth_and_origin_enforcement(settings, tmp_path: Path, monkeypatch) -> None:
    _setup_devices_file(tmp_path, monkeypatch, {"aliases": {}})
    audit_path = tmp_path / "auth_audit.jsonl"
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: SAMPLE_TAILSCALE_STATUS)

    cfg = replace(
        settings,
        api_token="strong-settings-api-token",
        tailscale_allowed_users=("admin@example.com",),
        audit_log=audit_path,
    )
    app = create_app(cfg)

    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 5555)) as client:
        # Unauthenticated GET & PUT rejected.
        assert client.get("/api/settings/devices").status_code == 401
        assert client.put("/api/settings/devices", json={"aliases": {}}).status_code == 401

        # Disallowed Tailscale user rejected.
        assert client.get(
            "/api/settings/devices",
            headers={"Tailscale-User-Login": "intruder@example.com"},
        ).status_code == 403
        assert client.put(
            "/api/settings/devices",
            headers={"Tailscale-User-Login": "intruder@example.com", "Origin": "http://localhost"},
            json={"aliases": {}},
        ).status_code == 403

        # Allowed Tailscale user without Origin or with cross-site Origin rejected on PUT (CSRF).
        assert client.put(
            "/api/settings/devices",
            headers={"Tailscale-User-Login": "admin@example.com"},
            json={"aliases": {}},
        ).status_code == 403
        assert client.put(
            "/api/settings/devices",
            headers={"Tailscale-User-Login": "admin@example.com", "Origin": "https://evil.example"},
            json={"aliases": {}},
        ).status_code == 403

        # Allowed Tailscale user with matching Origin succeeds and logs actor.
        admin_payload = _payload(client, headers={"Tailscale-User-Login": "Admin@Example.com"})
        ok_res = client.put(
            "/api/settings/devices",
            headers={"Tailscale-User-Login": "Admin@Example.com", "Origin": "http://localhost"},
            json={**admin_payload, "aliases": {"mini-pc": "Admin Named"}, "icons": {"mini-pc": "linux"}, "primary": ["mini-pc"], "groups": {}},
        )
        assert ok_res.status_code == 200
        assert ok_res.json()["aliases"] == {"mini-pc": "Admin Named"}

        # Bearer token works too.
        bearer_res = client.get(
            "/api/settings/devices",
            headers={"Authorization": "Bearer strong-settings-api-token"},
        )
        assert bearer_res.status_code == 200

    events = _audit_events(audit_path)
    assert any(ev["event"] == "settings.devices.save" and ev["actor"] == "admin@example.com" and ev["result"] == "ok" for ev in events)


def test_frontend_settings_sheet_wiring_and_apple_palette() -> None:
    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css = (STATIC_DIR / "settings-sheet.css").read_text(encoding="utf-8")
    js = (STATIC_DIR / "settings-sheet.js").read_text(encoding="utf-8")

    # Clean wiring in index.html.
    assert '/static/settings-sheet.css' in index_html
    for element_id in (
        'id="settings-open-btn"',
        'id="settings-dialog"',
        'id="settings-demo-banner"',
        'id="settings-save-btn"',
        'id="settings-reset-btn"',
        'id="settings-cancel-btn"',
    ):
        assert element_id in index_html

    # Accessibility & responsive CSS requirements.
    assert "prefers-reduced-transparency" in css
    assert "prefers-reduced-motion" in css
    assert "@media (max-width: 640px)" in css

    fonts = re.findall(r"font:\s*([^;]+);", css)
    assert len(fonts) >= 6 and all(font.endswith("var(--font-sans)") for font in fonts)

    # Settings JS calls the dedicated API and handles demo read-only state.
    assert '"/api/settings/devices"' in js
    assert "read_only" in js


@pytest.mark.parametrize("missing", FIELDS)
def test_put_requires_complete_snapshot(client, tmp_path, monkeypatch, missing):
    original = {"aliases": {"a": "A"}, "icons": {"a": "ai"}, "groups": {"a": "Lab"}, "primary": ["a"]}
    path = _setup_devices_file(tmp_path, monkeypatch, original)
    payload = _payload(client)
    del payload[missing]
    assert client.put(URL, json=payload).status_code == 400
    assert json.loads(path.read_text()) == original


def test_concurrent_writers_only_one_revision_wins(settings, tmp_path, monkeypatch):
    path = _setup_devices_file(tmp_path, monkeypatch)
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: SAMPLE_TAILSCALE_STATUS)
    with TestClient(create_app(settings), base_url="http://localhost",
                    headers={"X-API-Token": settings.api_token}) as client:
        snapshot = _payload(client)
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(
                lambda name: client.put(URL, json={**snapshot, "aliases": {"mini-pc": name}}),
                ["Editor A", "Editor B"],
            ))
        assert sorted(r.status_code for r in responses) == [200, 409]
        saved = next(r.json() for r in responses if r.status_code == 200)
        assert saved["revision"] != snapshot["revision"]
        assert saved["revision"] == _payload(client)["revision"]
        assert json.loads(path.read_text())["aliases"] == saved["aliases"]
        path.write_text('{"aliases":{"other":"Manual edit"}}')
        assert client.put(URL, json={k: saved[k] for k in FIELDS}).status_code == 409
        assert json.loads(path.read_text())["aliases"] == {"other": "Manual edit"}


def test_settings_io_runs_outside_event_loop(client, tmp_path, monkeypatch):
    from nodehq import main

    _setup_devices_file(tmp_path, monkeypatch)
    calls = []

    def off_loop(fn):
        def wrapped(*args, **kwargs):
            with pytest.raises(RuntimeError, match="no running event loop"):
                asyncio.get_running_loop()
            calls.append(fn.__name__)
            return fn(*args, **kwargs)
        return wrapped

    monkeypatch.setattr(main, "get_device_settings", off_loop(main.get_device_settings))
    monkeypatch.setattr(main, "save_device_settings", off_loop(main.save_device_settings))
    assert client.put(URL, json=_payload(client)).status_code == 200
    assert calls == ["get_device_settings", "save_device_settings", "get_device_settings"]


def test_stream_limit_applies_before_json_with_and_without_content_length(client, tmp_path, monkeypatch):
    path = _setup_devices_file(tmp_path, monkeypatch)
    data = json.dumps(_payload(client)).encode().ljust(SETTINGS_MAX_BYTES)
    for content in (data + b" ", iter([data, b" "])):
        assert client.put(URL, content=content).status_code == 413
        assert not path.exists()
    assert client.put(URL, content=data).status_code == 200


@pytest.mark.parametrize("joined", [False, True])
def test_dotted_hosts_have_distinct_round_trip_keys(client, tmp_path, monkeypatch, joined):
    _setup_devices_file(tmp_path, monkeypatch, {
        "lan_devices": [{"id": "lan-home", "hostname": "lab.home", "icon": "mac"},
                        {"id": "lan-work", "hostname": "lab.work", "icon": "windows"}],
    })
    status = {"Peer": {
        "one": {"ID": "one", "HostName": "lab.home", "DNSName": "lab.home."},
        "two": {"ID": "two", "HostName": "lab.work", "DNSName": "lab.work."},
    }}
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: status if joined else None)
    rows = client.get(URL).json()["devices"]
    assert {row["key"] for row in rows} == {"lab.home", "lab.work"}
    data = _payload(client)
    data["aliases"] = {"lab.home": "Home", "lab.work": "Office"}
    data["icons"] = {"lab.home": "ai"}
    data["groups"] = {"lab.work": "Secondary"}
    saved = client.put(URL, json=data)
    assert saved.status_code == 200
    home, work = saved.json()["devices"]
    assert (home["effective_icon"], home["automatic_icon"]) == ("ai", "mac")
    assert home["automatic_image"].endswith("mac-studio.png")
    assert work["tier"] == "other"
    fleet = client.get("/api/fleet").json()["devices"]
    assert [(d["id"], d["name"]) for d in fleet] == [(home["id"], "Home"), (work["id"], "Office")]
    assert fleet[0]["image"].endswith("ai-node.svg")
    assert fleet[1]["image"].endswith("windows-pc.png")


def test_legacy_wizard_hostname_and_custom_icons_round_trip(client, tmp_path, monkeypatch):
    from nodehq.init_wizard import starter_devices

    status = {"Self": {"HostName": "Studio Mac", "ID": "self-1", "OS": "macOS"}}
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: status)
    original = starter_devices(status)
    original["icons"] = {"self-1": "Tower.webp", "offline": "archive.svg"}
    path = _setup_devices_file(tmp_path, monkeypatch, {
        **original, "icons": {**original["icons"], "self-1": " Tower.webp "},
    })
    data = _payload(client)
    assert data["icons"] == original["icons"]
    data["aliases"]["other"] = "Archive"
    saved = client.put(URL, json=data)
    assert saved.status_code == 200
    row = next(row for row in saved.json()["devices"] if row["is_self"])
    assert row["key"] == "self-1" and row["alias"] == "Studio Mac"
    assert row["image"].endswith("Tower.webp") and row["automatic_icon"] == "mac"
    assert json.loads(path.read_text())["icons"] == original["icons"]
    data = _payload(client)
    data["icons"]["self-1"] = "replacement.webp"
    assert client.put(URL, json=data).status_code == 400
    del data["icons"]["self-1"]
    result = client.put(URL, json=data).json()
    assert result["icons"] == {"offline": "archive.svg"}
    assert result["devices"][0]["effective_icon"] == "mac"


def test_primary_uses_exact_ids_before_shared_heuristic(client, tmp_path, monkeypatch):
    _setup_devices_file(tmp_path, monkeypatch, {"primary": ["lab", "peer-1", "shared"]})
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {"Peer": {
        "a": {"ID": "peer-1", "HostName": "device-of-shared-to-user"},
        "b": {"ID": "peer-10", "HostName": "lab-backup"},
        "c": {"ID": "peer-2", "HostName": "shared"},
        "d": {"ID": "peer-3", "HostName": "other", "OS": "shared"},
    }})
    tiers = {d["id"]: d["tier"] for d in client.get("/api/fleet").json()["devices"]}
    assert tiers == {"peer-1": "primary", "peer-10": "other", "peer-2": "primary", "peer-3": "other"}


def test_environment_name_precedence_without_persisting_env(client, tmp_path, monkeypatch):
    path = _setup_devices_file(tmp_path, monkeypatch, {"aliases": {"mini-pc": "Local"}})
    monkeypatch.setenv("NODEHQ_ALIASES", '{"MINI-PC":"Managed","absent":"Offline"}')
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: SAMPLE_TAILSCALE_STATUS)
    rows = {r["key"]: r for r in client.get(URL).json()["devices"]}
    for key, label in [("mini-pc", "Managed"), ("absent", "Offline")]:
        assert rows[key]["alias_read_only"] and rows[key]["alias"] == rows[key]["name"] == label
    payload = _payload(client)
    assert client.put(URL, json={**payload, "aliases": {}}).status_code == 400
    payload["icons"]["mini-pc"] = "ai"
    assert client.put(URL, json=payload).status_code == 200
    assert json.loads(path.read_text())["aliases"] == {"mini-pc": "Local"}
    assert "Managed" in {d["name"] for d in client.get("/api/fleet").json()["devices"]}


def test_compose_writable_config_directory():
    root = STATIC_DIR.parents[1]
    compose = (root / "docker-compose.yml").read_text()
    image = (root / "Dockerfile").read_text()
    assert "NODEHQ_DEVICES_FILE: /app/config/devices.local.json" in compose
    assert re.search(r"^ +- nodehq-config:/app/config(:rw)?$", compose, re.M)
    assert "devices.local.json:ro" not in compose
    assert "chmod 0700 /app/config" in image
    assert image.index("chown -R nodehq:nodehq /app") < image.index("USER nodehq")
    for doc in ("README.md", ".env.example"):
        text = (root / doc).read_text()
        assert "/app/config/devices.local.json" in text
        assert "NODEHQ_ALIASES" in text and "takes precedence" in text


def _palette_colors(source):
    for match in re.finditer(r"#([0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})\b", source, re.I):
        value = match[1]
        if len(value) < 5:
            value = "".join(ch * 2 for ch in value)
        yield match[0], tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    for match in re.finditer(r"rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)", source, re.I):
        yield match[0], tuple(map(float, match.groups()))


def test_settings_and_shared_palette():
    for asset in STATIC_DIR.glob("*"):
        if asset.suffix not in {".css", ".js"}:
            continue
        for token, rgb in _palette_colors(asset.read_text()):
            hue, saturation, _ = colorsys.rgb_to_hsv(*rgb)
            assert saturation < 0.25 or not (18 <= hue * 360 <= 65 or 255 <= hue * 360 <= 320), (asset.name, token)


def test_ambiguous_peers_without_ids_keep_separate_keys(client, tmp_path, monkeypatch):
    _setup_devices_file(tmp_path, monkeypatch)
    peers = {key: {"HostName": "localhost"} for key in ("first-peer", "second-peer")}
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {"Peer": peers})
    response = client.get(URL)
    assert "first-peer" not in response.text
    a, b = response.json()["devices"]
    assert a["key"] != b["key"]
    payload = _payload(client)
    payload["aliases"] = {a["key"]: "A", b["key"]: "B"}
    assert client.put(URL, json=payload).status_code == 200
    assert [d["name"] for d in client.get("/api/fleet").json()["devices"]] == ["A", "B"]


def test_managed_lan_alternate_keys_and_automatic_filename(client, tmp_path, monkeypatch):
    _setup_devices_file(tmp_path, monkeypatch, {
        "lan_devices": [{"id": "tower", "hostname": "lab.home", "icon": "Tower.webp"}],
        "icons": {"tower": "gaming"},
        "aliases": {"tower": "Local"},
    })
    monkeypatch.setenv("NODEHQ_ALIASES", '{"lab.home":"Managed"}')
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {
        "Peer": {"example": {"ID": "node-id", "HostName": "lab.home", "DNSName": "joined.example."}},
    })
    row, = client.get(URL).json()["devices"]
    assert row["alias_read_only"] and row["alias"] == "Managed"
    assert {"tower", "lab.home", "node-id", "joined.example"} <= set(row["override_keys"])
    assert row["automatic_icon"] == "Tower.webp"
    assert row["automatic_image"] == "/static/devices/Tower.webp"
    assert row["effective_icon"] == "gaming"
    fleet_row, = client.get("/api/fleet").json()["devices"]
    assert "override_keys" not in fleet_row
    data = _payload(client)
    data["aliases"]["node-id"] = "Hidden edit"
    assert client.put(URL, json=data).status_code == 400
