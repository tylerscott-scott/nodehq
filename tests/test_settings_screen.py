"""Tests for NodeHQ v1.3 Device Settings Screen (GET/PUT /api/settings/devices)."""

from __future__ import annotations

import asyncio
import colorsys
import json
import os
import re
import stat
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient
from status_palette import STATUS_RGB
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

    styles_css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    hw_name_block = re.search(r"\.hw-name\s*\{([^}]+)\}", styles_css)
    assert hw_name_block is not None
    assert "overflow-wrap: anywhere" in hw_name_block.group(1)
    assert "min-width: 0" in hw_name_block.group(1)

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
    from PIL import Image

    # Enforce strict Apple blue-and-white palette across CSS, JS, and HTML:
    # every chromatic color (saturation >= 0.15) must sit in the blue band (190..245 deg).
    for asset in sorted(STATIC_DIR.glob("*")):
        if asset.suffix not in {".css", ".js", ".html"}:
            continue
        for token, rgb in _palette_colors(asset.read_text(encoding="utf-8")):
            if tuple(rgb) in STATUS_RGB:
                continue
            hue, saturation, _ = colorsys.rgb_to_hsv(*(c / 255.0 for c in rgb))
            hue_deg = hue * 360.0
            assert saturation < 0.15 or (190.0 <= hue_deg <= 245.0), (asset.name, token, round(hue_deg, 1), round(saturation, 2))

    # Verify every CSS-referenced background/wallpaper image also adheres to blue-and-white.
    referenced: set[Path] = set()
    for css_file in sorted(STATIC_DIR.glob("*.css")):
        for ref in re.findall(r"""url\(\s*['"]?([^'")]+?)['"]?\s*\)""", css_file.read_text(encoding="utf-8")):
            if ref.startswith("/static/"):
                referenced.add(STATIC_DIR / ref.removeprefix("/static/"))
    assert STATIC_DIR / "wallpapers" / "dusk-mountains.jpg" in referenced
    assert STATIC_DIR / "wallpapers" / "glacier-blue.jpg" in referenced
    for img_path in sorted(referenced):
        assert img_path.is_file(), img_path
        with Image.open(img_path) as image:
            assert not image.getexif(), img_path.name
            assert not {"exif", "xmp", "comment", "XML:com.adobe.xmp"}.intersection(image.info), img_path.name
            rgb_img = image.convert("RGB")
            rgb_img.thumbnail((256, 256))
            pixels = getattr(rgb_img, "get_flattened_data", rgb_img.getdata)
            for r, g, b in pixels():
                hue, saturation, value = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                if saturation >= 0.15 and value >= 0.10:
                    hue_deg = hue * 360.0
                    assert 190.0 <= hue_deg <= 245.0, (img_path.name, (r, g, b), round(hue_deg, 1), round(saturation, 2))


def test_ambiguous_peers_without_ids_keep_separate_keys(client, tmp_path, monkeypatch):
    _setup_devices_file(tmp_path, monkeypatch)
    peers = {key: {"HostName": "localhost"} for key in ("first-peer", "second-peer")}
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {"Peer": peers})
    response = client.get(URL)
    assert "first-peer" not in response.text
    a, b = response.json()["devices"]
    assert a["key"] != b["key"]
    assert a["id"] == a["key"] and b["id"] == b["key"]
    payload = _payload(client)
    payload["aliases"] = {a["key"]: "A", b["key"]: "B"}
    assert client.put(URL, json=payload).status_code == 200
    fleet = client.get("/api/fleet").json()["devices"]
    assert [d["name"] for d in fleet] == ["A", "B"]
    assert [d["id"] for d in fleet] == [a["key"], b["key"]]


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


def test_oversized_existing_section_round_trips_but_rejects_growth(client, tmp_path, monkeypatch):
    aliases = {f"peer-{i}": f"Peer {i}" for i in range(201)}
    path = _setup_devices_file(tmp_path, monkeypatch, {"aliases": aliases})
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: SAMPLE_TAILSCALE_STATUS)

    # Unrelated icon edit preserves all 201 existing aliases.
    payload = _payload(client)
    assert len(payload["aliases"]) == 201
    payload["icons"]["mini-pc"] = "ai"
    res = client.put(URL, json=payload)
    assert res.status_code == 200
    assert len(json.loads(path.read_text(encoding="utf-8"))["aliases"]) == 201
    assert json.loads(path.read_text(encoding="utf-8"))["icons"] == {"mini-pc": "ai"}

    # Increasing beyond the existing oversized section size is rejected.
    grow = _payload(client)
    grow["aliases"]["peer-201"] = "Too Many"
    assert client.put(URL, json=grow).status_code == 400
    assert len(json.loads(path.read_text(encoding="utf-8"))["aliases"]) == 201


def test_dns_only_peers_keep_full_dns_key_and_never_target_unknown(client, tmp_path, monkeypatch):
    _setup_devices_file(tmp_path, monkeypatch)
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {
        "Peer": {
            "dns-peer": {"DNSName": "lab.home.", "OS": "linux", "Online": True},
            "anon-peer": {"OS": "linux", "Online": True},
        },
    })
    rows = client.get(URL).json()["devices"]
    by_host = {row["hostname"]: row for row in rows}
    assert by_host["lab.home"]["key"] == "lab.home"
    anon = by_host[None]
    assert anon["key"].startswith("device-")
    assert anon["id"] == anon["key"]
    assert "unknown" not in anon["override_keys"]

    payload = _payload(client)
    payload["aliases"]["lab.home"] = "Home Lab"
    assert client.put(URL, json=payload).status_code == 200

    # Discovery changes to lab.work (DNS-only): alias for lab.home must NOT transfer.
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {
        "Peer": {"dns-peer-2": {"DNSName": "lab.work.", "OS": "linux", "Online": True}},
    })
    fleet_devices = client.get("/api/fleet").json()["devices"]
    assert len(fleet_devices) == 1
    assert fleet_devices[0]["name"] == "lab.work"
    assert fleet_devices[0]["id"] == "lab.work"


def test_idless_peers_keep_stable_synthetic_ids_across_settings_fleet_and_topology(settings, tmp_path, monkeypatch):
    from nodehq.services.v2_hub import NodeHQV2Manager

    _setup_devices_file(tmp_path, monkeypatch)
    colliding = {
        "Self": {"HostName": "host-hub", "OS": "macOS", "Online": True, "TailscaleIPs": ["100.64.0.11"]},
        "Peer": {
            "first-peer": {"HostName": "localhost", "OS": "linux", "Online": True, "TailscaleIPs": ["100.64.0.21"], "CurAddr": "192.0.2.21:41641"},
            "second-peer": {"HostName": "localhost", "OS": "linux", "Online": True, "TailscaleIPs": ["100.64.0.42"], "Relay": "ord"},
            "lab-a": {"HostName": "lab", "OS": "linux", "Online": True, "TailscaleIPs": ["100.64.0.40"], "CurAddr": "192.0.2.40:41641"},
            "lab-b": {"HostName": "lab", "OS": "linux", "Online": True, "TailscaleIPs": ["100.64.0.41"], "CurAddr": "192.0.2.41:41641"},
        },
    }
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: colliding)
    hub = NodeHQV2Manager(settings)
    monkeypatch.setattr(hub, "_tailscale_status_json", lambda: colliding)
    monkeypatch.setattr(hub, "_schedule_pings", lambda targets: None)

    with TestClient(create_app(settings), base_url="http://localhost", headers={"X-API-Token": settings.api_token}) as client:
        settings_rows = [r for r in client.get(URL).json()["devices"] if not r["is_self"]]
        fleet_rows = [d for d in client.get("/api/fleet").json()["devices"] if not d["is_self"]]
        topo = hub.get_topology()
        topo_peer_ids = {n["id"] for n in topo["nodes"] if not n["is_hub"]}
        topo_link_targets = {l["to"] for l in topo["links"]}

        assert len({r["key"] for r in settings_rows}) == 4
        assert {r["id"] for r in settings_rows} == {d["id"] for d in fleet_rows} == topo_peer_ids == topo_link_targets
        assert all(d["id"].startswith("device-") for d in fleet_rows)

        # Save an alias for lab-a under its generated synthetic ID, then resolve the collision.
        lab_a_id = next(d["id"] for d in fleet_rows if d["ip"] == "100.64.0.40")
        payload = _payload(client)
        payload["aliases"][lab_a_id] = "Lab Alpha"
        assert client.put(URL, json=payload).status_code == 200

        resolved = {
            "Self": colliding["Self"],
            "Peer": {"lab-a": colliding["Peer"]["lab-a"]},
        }
        monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: resolved)
        monkeypatch.setattr(hub, "_tailscale_status_json", lambda: resolved)

        after_settings = [r for r in client.get(URL).json()["devices"] if not r["is_self"]]
        assert len(after_settings) == 1
        assert after_settings[0]["key"] == lab_a_id
        assert after_settings[0]["id"] == lab_a_id
        assert after_settings[0]["alias"] == "Lab Alpha"

        after_fleet = [d for d in client.get("/api/fleet").json()["devices"] if not d["is_self"]]
        assert len(after_fleet) == 1
        assert after_fleet[0]["id"] == lab_a_id and after_fleet[0]["name"] == "Lab Alpha"

        after_topo = hub.get_topology()
        assert [n["id"] for n in after_topo["nodes"] if not n["is_hub"]] == [lab_a_id]
        assert [l["to"] for l in after_topo["links"]] == [lab_a_id]


def test_legacy_filenames_and_unrecognized_icons_preserved_without_allowing_new_ones(client, tmp_path, monkeypatch):
    original_icons = {
        "self-1": "Tower.PNG",
        "mini-pc": "Studio PC.webp",
        "legacy-node": "/custom/unrecognized/icon.gif",
        "other-node": "custom-unknown-key",
    }
    path = _setup_devices_file(tmp_path, monkeypatch, {"icons": original_icons})
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: SAMPLE_TAILSCALE_STATUS)

    res = client.get(URL)
    assert res.status_code == 200
    assert "/custom/unrecognized/icon.gif" not in res.text
    assert "custom-unknown-key" not in res.text
    body = res.json()
    assert body["icons"] == {"self-1": "Tower.PNG", "mini-pc": "Studio PC.webp"}

    # Unrelated alias save preserves both legacy filenames AND hidden unrecognized icons.
    payload = _payload(client)
    payload["aliases"]["workstation-pc"] = "Desk PC"
    assert client.put(URL, json=payload).status_code == 200
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["icons"] == original_icons

    # New arbitrary filenames are still rejected for other keys.
    for forbidden in ("Tower.PNG", "Studio PC.webp", "/custom/unrecognized/icon.gif"):
        bad = _payload(client)
        bad["icons"]["workstation-pc"] = forbidden
        assert client.put(URL, json=bad).status_code == 400

    # Replacing an unrecognized icon with a valid shipped icon cleanly overwrites it.
    replace_payload = _payload(client)
    replace_payload["icons"]["legacy-node"] = "ai"
    assert client.put(URL, json=replace_payload).status_code == 200
    assert json.loads(path.read_text(encoding="utf-8"))["icons"]["legacy-node"] == "ai"


def test_trailing_dns_dots_normalized_across_env_storage_and_discovery(client, tmp_path, monkeypatch):
    _setup_devices_file(tmp_path, monkeypatch, {
        "icons": {"studio.local.": "mac"},
        "groups": {"studio.local.": "Studio"},
        "primary": ["studio.local."],
    })
    monkeypatch.setenv("NODEHQ_ALIASES", '{"studio.local.": "Managed Studio"}')
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {
        "Peer": {"p1": {"ID": "p1", "HostName": "studio.local.", "DNSName": "studio.local.", "OS": "linux", "Online": True}},
    })

    rows = client.get(URL).json()["devices"]
    assert len(rows) == 1
    row = rows[0]
    assert row["key"] == "studio.local"
    assert row["alias_read_only"] is True
    assert row["alias"] == row["name"] == "Managed Studio"
    assert row["icon"] == "mac"
    assert row["group"] == "Studio"

    bad = _payload(client)
    bad["aliases"]["studio.local"] = "Override Attempt"
    assert client.put(URL, json=bad).status_code == 400


def test_undiscovered_env_alias_with_spaces_allows_icon_and_group_edits(client, tmp_path, monkeypatch):
    path = _setup_devices_file(tmp_path, monkeypatch, {})
    monkeypatch.setenv("NODEHQ_ALIASES", '{"Studio Mac": "Managed Studio", "bad/key": "Unsafe Env"}')
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {"Peer": {}})

    rows = {row["key"]: row for row in client.get(URL).json()["devices"]}
    assert rows["studio mac"]["alias_read_only"] is True
    assert rows["studio mac"]["overrides_disabled"] is False
    assert rows["bad/key"]["overrides_disabled"] is True

    # Editing icon and group on the safe undiscovered env key succeeds.
    payload = _payload(client)
    payload["icons"]["studio mac"] = "mac"
    payload["groups"]["studio mac"] = "Production"
    payload["primary"] = ["studio mac"]
    assert client.put(URL, json=payload).status_code == 200
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["icons"] == {"studio mac": "mac"}
    assert saved["groups"] == {"studio mac": "Production"}
    assert saved["primary"] == ["studio mac"]

    # Alias remains read-only and unsafe env keys remain rejected.
    bad_alias = _payload(client)
    bad_alias["aliases"]["studio mac"] = "Renamed"
    assert client.put(URL, json=bad_alias).status_code == 400

    bad_key = _payload(client)
    bad_key["icons"]["bad/key"] = "linux"
    assert client.put(URL, json=bad_key).status_code == 400


def test_alias_does_not_promote_linux_tier_and_explicit_secondary_persists_on_join(client, tmp_path, monkeypatch):
    _setup_devices_file(tmp_path, monkeypatch, {
        "aliases": {"mini-pc": "Machine 1", "other-host": "iOS Builder"},
        "groups": {"other-host": "Secondary"},
    })
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {
        "Self": SAMPLE_TAILSCALE_STATUS["Self"],
        "Peer": {
            "p1": SAMPLE_TAILSCALE_STATUS["Peer"]["p1"],
            "p3": {"ID": "p3", "HostName": "other-host", "DNSName": "other-host.tailnet.ts.net.", "OS": "macOS", "Online": True},
        },
    })
    devices = {d["id"]: d for d in client.get("/api/fleet").json()["devices"]}
    # Renaming Linux peer to "Machine 1" must NOT promote it to primary.
    assert devices["p1"]["name"] == "Machine 1"
    assert devices["p1"]["tier"] == "other"
    # Saved Secondary override keeps other-host in Secondary even when joining as macOS.
    assert devices["p3"]["name"] == "iOS Builder"
    assert devices["p3"]["tier"] == "other"
    assert devices["p3"]["group"] == "Secondary"


def test_put_rejects_unpaired_unicode_surrogates_with_400_and_audit(settings, tmp_path, monkeypatch):
    initial = {"aliases": {"mini-pc": "Original"}}
    path = _setup_devices_file(tmp_path, monkeypatch, initial)
    audit_path = tmp_path / "surrogate_audit.jsonl"
    cfg = replace(settings, audit_log=audit_path)

    with TestClient(create_app(cfg), base_url="http://localhost", headers={"X-API-Token": cfg.api_token}) as client:
        rev = _payload(client)["revision"]
        for raw_body in (
            f'{{"revision":"{rev}","aliases":{{"mini-pc":"Bad \\ud800"}},"icons":{{}},"primary":[],"groups":{{}}}}',
            f'{{"revision":"{rev}","aliases":{{}},"icons":{{}},"primary":[],"groups":{{"mini-pc":"Grp \\udfff"}}}}',
            f'{{"revision":"{rev}","aliases":{{"bad\\ud800":"Name"}},"icons":{{}},"primary":[],"groups":{{}}}}',
        ):
            res = client.put(URL, content=raw_body.encode("utf-8"), headers={"Content-Type": "application/json"})
            assert res.status_code == 400

    assert json.loads(path.read_text(encoding="utf-8")) == initial
    events = _audit_events(audit_path)
    assert sum(1 for ev in events if ev["event"] == "settings.devices.save" and ev["result"] == "rejected") == 3


def test_wizard_hostname_alias_does_not_override_saved_synthetic_id_after_collision_resolves(settings, tmp_path, monkeypatch):
    from nodehq.init_wizard import starter_devices
    from nodehq.services.v2_hub import NodeHQV2Manager

    colliding = {
        "Self": {"HostName": "host-hub", "OS": "macOS", "Online": True, "TailscaleIPs": ["100.64.0.11"]},
        "Peer": {
            "lab-a": {"HostName": "lab", "OS": "linux", "Online": True, "TailscaleIPs": ["100.64.0.40"], "CurAddr": "192.0.2.40:41641"},
            "lab-b": {"HostName": "lab", "OS": "linux", "Online": True, "TailscaleIPs": ["100.64.0.41"], "CurAddr": "192.0.2.41:41641"},
        },
    }
    _setup_devices_file(tmp_path, monkeypatch, starter_devices(colliding))
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: colliding)
    hub = NodeHQV2Manager(settings)
    monkeypatch.setattr(hub, "_tailscale_status_json", lambda: colliding)
    monkeypatch.setattr(hub, "_schedule_pings", lambda targets: None)

    with TestClient(create_app(settings), base_url="http://localhost", headers={"X-API-Token": settings.api_token}) as client:
        fleet_rows = [d for d in client.get("/api/fleet").json()["devices"] if not d["is_self"]]
        lab_a_id = next(d["id"] for d in fleet_rows if d["ip"] == "100.64.0.40")
        assert lab_a_id.startswith("device-")

        payload = _payload(client)
        assert payload["aliases"]["lab"] == "lab"
        payload["aliases"][lab_a_id] = "Lab Alpha"
        assert client.put(URL, json=payload).status_code == 200

        # Resolve the hostname collision while wizard's "lab": "lab" alias remains stored.
        resolved = {"Self": colliding["Self"], "Peer": {"lab-a": colliding["Peer"]["lab-a"]}}
        monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: resolved)
        monkeypatch.setattr(hub, "_tailscale_status_json", lambda: resolved)

        after_settings = [r for r in client.get(URL).json()["devices"] if not r["is_self"]]
        assert len(after_settings) == 1
        assert after_settings[0]["key"] == lab_a_id
        assert after_settings[0]["id"] == lab_a_id
        assert after_settings[0]["alias"] == "Lab Alpha"

        after_fleet = [d for d in client.get("/api/fleet").json()["devices"] if not d["is_self"]]
        assert len(after_fleet) == 1
        assert after_fleet[0]["id"] == lab_a_id
        assert after_fleet[0]["name"] == "Lab Alpha"

        after_topo = hub.get_topology()
        assert [n["id"] for n in after_topo["nodes"] if not n["is_hub"]] == [lab_a_id]
        assert [n["label"] for n in after_topo["nodes"] if not n["is_hub"]] == ["Lab Alpha"]


def test_hidden_legacy_icons_counted_in_section_size_limit(client, tmp_path, monkeypatch):
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: SAMPLE_TAILSCALE_STATUS)

    # 200-entry section (199 valid + 1 hidden unrecognized): cannot grow to 201, can replace hidden entry.
    icons_200 = {f"peer-{i}": "linux" for i in range(199)}
    icons_200["legacy-hidden"] = "/custom/unrecognized/icon.gif"
    path = _setup_devices_file(tmp_path, monkeypatch, {"icons": icons_200})

    grow_201 = _payload(client)
    assert len(grow_201["icons"]) == 199
    grow_201["icons"]["brand-new"] = "ai"
    assert client.put(URL, json=grow_201).status_code == 400
    assert len(json.loads(path.read_text(encoding="utf-8"))["icons"]) == 200

    replace_in_200 = _payload(client)
    replace_in_200["icons"]["legacy-hidden"] = "ai"
    assert client.put(URL, json=replace_in_200).status_code == 200
    disk_200 = json.loads(path.read_text(encoding="utf-8"))["icons"]
    assert len(disk_200) == 200
    assert disk_200["legacy-hidden"] == "ai"

    # 201-entry section (200 valid + 1 hidden unrecognized): replacing hidden icon succeeds, growing to 202 fails.
    icons_201 = {f"peer-{i}": "linux" for i in range(200)}
    icons_201["legacy-hidden"] = "/custom/unrecognized/icon.gif"
    path = _setup_devices_file(tmp_path, monkeypatch, {"icons": icons_201})

    grow_202 = _payload(client)
    grow_202["icons"]["brand-new"] = "ai"
    assert client.put(URL, json=grow_202).status_code == 400
    assert len(json.loads(path.read_text(encoding="utf-8"))["icons"]) == 201

    replace_in_201 = _payload(client)
    replace_in_201["icons"]["legacy-hidden"] = "ai"
    assert client.put(URL, json=replace_in_201).status_code == 200
    disk_201 = json.loads(path.read_text(encoding="utf-8"))["icons"]
    assert len(disk_201) == 201
    assert disk_201["legacy-hidden"] == "ai"


def test_oversized_existing_dns_key_round_trips_while_new_oversized_keys_rejected(client, tmp_path, monkeypatch):
    long_dns = "a" * 135 + ".tailnet.ts.net"
    assert len(long_dns) > 128
    path = _setup_devices_file(tmp_path, monkeypatch, {
        "aliases": {long_dns: long_dns},
        "icons": {long_dns: "linux"},
        "groups": {long_dns: "Archive"},
        "primary": [long_dns],
    })
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: SAMPLE_TAILSCALE_STATUS)

    # Unrelated save succeeds and preserves unchanged oversized mappings.
    payload = _payload(client)
    payload["aliases"]["mini-pc"] = "Build Box"
    assert client.put(URL, json=payload).status_code == 200
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["aliases"][long_dns] == long_dns
    assert on_disk["aliases"]["mini-pc"] == "Build Box"

    # Modifying the oversized alias value is rejected.
    mod_alias = _payload(client)
    mod_alias["aliases"][long_dns] = "Modified"
    assert client.put(URL, json=mod_alias).status_code == 400

    # Introducing a brand-new oversized key is rejected.
    new_long = _payload(client)
    new_long["aliases"]["b" * 129] = "Too Long Key"
    assert client.put(URL, json=new_long).status_code == 400

    # Introducing an existing oversized alias key into another section where it did not exist is rejected.
    path_alias_only = _setup_devices_file(tmp_path, monkeypatch, {"aliases": {long_dns: long_dns}})
    cross_section = _payload(client)
    cross_section["icons"][long_dns] = "ai"
    assert client.put(URL, json=cross_section).status_code == 400
    assert json.loads(path_alias_only.read_text(encoding="utf-8")) == {"aliases": {long_dns: long_dns}}


def test_leading_underscore_and_hyphen_legacy_filenames_supported(client, tmp_path, monkeypatch):
    original_icons = {"self-1": "_Tower.png", "mini-pc": "-custom-node.svg"}
    path = _setup_devices_file(tmp_path, monkeypatch, {
        "icons": original_icons,
        "lan_devices": [{"id": "studio-lan", "name": "Studio LAN", "hostname": "studio-lan", "icon": "_Studio.webp"}],
    })
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: SAMPLE_TAILSCALE_STATUS)

    settings_data = client.get(URL).json()
    assert settings_data["icons"] == original_icons

    fleet = {d["id"]: d for d in client.get("/api/fleet").json()["devices"]}
    assert fleet["self-1"]["image"] == "/static/devices/_Tower.png"
    assert fleet["p1"]["image"] == "/static/devices/-custom-node.svg"
    assert fleet["studio-lan"]["image"] == "/static/devices/_Studio.webp"

    payload = _payload(client)
    payload["aliases"]["workstation-pc"] = "Desk PC"
    assert client.put(URL, json=payload).status_code == 200
    assert json.loads(path.read_text(encoding="utf-8"))["icons"] == original_icons

    # Hidden dotfiles remain rejected.
    bad = _payload(client)
    bad["icons"]["workstation-pc"] = ".hidden.png"
    assert client.put(URL, json=bad).status_code == 400


def test_unrecognized_legacy_icon_does_not_shadow_shipped_icon_or_auto_image(client, tmp_path, monkeypatch):
    status = {"Self": {"HostName": "Studio Mac", "ID": "self-1", "OS": "macOS", "Online": True}}
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: status)
    path = _setup_devices_file(tmp_path, monkeypatch, {
        "icons": {"Studio Mac": "/custom/unrecognized/icon.gif", "self-1": "ai"},
    })

    settings_row, = client.get(URL).json()["devices"]
    fleet_row, = client.get("/api/fleet").json()["devices"]
    assert settings_row["icon"] == "ai"
    assert settings_row["effective_icon"] == "ai"
    assert settings_row["image"] == "/static/devices/ai-node.svg"
    assert fleet_row["image"] == "/static/devices/ai-node.svg"

    # Unrelated save preserves the unrecognized legacy icon on disk while keeping effective icon as "ai".
    payload = _payload(client)
    payload["aliases"]["self-1"] = "Main Mac"
    assert client.put(URL, json=payload).status_code == 200
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["icons"]["Studio Mac"] == "/custom/unrecognized/icon.gif"
    assert on_disk["icons"]["self-1"] == "ai"

    # Without a shipped override, an unrecognized icon must not overwrite automatic mac-studio.png with mini-pc.png.
    _setup_devices_file(tmp_path, monkeypatch, {"icons": {"Studio Mac": "/custom/unrecognized/icon.gif"}})
    fleet_auto, = client.get("/api/fleet").json()["devices"]
    assert fleet_auto["image"] == "/static/devices/mac-studio.png"


@pytest.fixture(scope="module")
def settings_sheet_code_point_checks():
    root = STATIC_DIR.parents[1]
    script = r"""
    import fs from "node:fs";

    const src = fs.readFileSync("./nodehq/static/settings-sheet.js", "utf8");
    const fnStart = src.indexOf("function codePointLength(");
    const fnEnd = src.indexOf("function hasControlChars(");
    if (fnStart < 0 || fnEnd <= fnStart) {
      throw new Error("Could not locate codePointLength in settings-sheet.js");
    }
    const codePointLength = new Function(src.slice(fnStart, fnEnd) + "\nreturn codePointLength;")();
    console.log(JSON.stringify({
      emoji33: codePointLength("🚀".repeat(33)),
      emoji64: codePointLength("🚀".repeat(64)),
      emoji65: codePointLength("🚀".repeat(65)),
      sparkle32: codePointLength("✨".repeat(32)),
    }));
    """
    return json.loads(subprocess.check_output(["node", "--input-type=module", "-e", script], cwd=root, text=True, timeout=30))


def test_emoji_code_point_limits_match_between_backend_and_settings_sheet(
    client, tmp_path, monkeypatch, settings_sheet_code_point_checks
):
    _setup_devices_file(tmp_path, monkeypatch, {})
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: SAMPLE_TAILSCALE_STATUS)

    # Backend counts Unicode code points: 33-emoji and 64-emoji aliases and 32-emoji groups succeed.
    payload = _payload(client)
    payload["aliases"]["mini-pc"] = "🚀" * 33
    payload["groups"]["mini-pc"] = "✨" * 32
    assert client.put(URL, json=payload).status_code == 200

    payload_64 = _payload(client)
    payload_64["aliases"]["mini-pc"] = "🚀" * 64
    assert client.put(URL, json=payload_64).status_code == 200

    too_long_alias = _payload(client)
    too_long_alias["aliases"]["mini-pc"] = "🚀" * 65
    assert client.put(URL, json=too_long_alias).status_code == 400

    too_long_group = _payload(client)
    too_long_group["groups"]["mini-pc"] = "✨" * 33
    assert client.put(URL, json=too_long_group).status_code == 400

    # Frontend settings-sheet.js counts Unicode code points and sizes maxLength for UTF-16 surrogate pairs.
    assert settings_sheet_code_point_checks == {
        "emoji33": 33,
        "emoji64": 64,
        "emoji65": 65,
        "sparkle32": 32,
    }
    src = (STATIC_DIR / "settings-sheet.js").read_text(encoding="utf-8")
    assert "codePointLength(row.alias.trim()) > MAX_ALIAS_LEN" in src
    assert "codePointLength(row.groupTag.trim()) > MAX_GROUP_LEN" in src
    assert "nameInput.maxLength = (MAX_ALIAS_LEN + 8) * 2;" in src
    assert "groupInput.maxLength = (MAX_GROUP_LEN + 8) * 2;" in src


@pytest.fixture(scope="module")
def constellation_and_topology_checks():
    root = STATIC_DIR.parents[1]
    script = r"""
    import fs from "node:fs";

    const src = fs.readFileSync("./nodehq/static/app.js", "utf8");

    // 1. Constellation node resolution prioritizes exact ID before unique label fallback.
    const findStart = src.indexOf("function findTopologyNode(");
    const findEnd = src.indexOf("function focusConstellationNode(");
    if (findStart < 0 || findEnd <= findStart) {
      throw new Error("Could not locate findTopologyNode in app.js");
    }
    const makeFinder = (devices) => new Function(
      "fleetDevices",
      src.slice(findStart, findEnd) + "\nreturn findTopologyNode;",
    )(() => devices);

    const dupDevices = [
      { id: "device-aaa", name: "localhost" },
      { id: "device-bbb", name: "localhost" },
    ];
    const dupTopo = {
      nodes: [
        { id: "device-aaa", label: "localhost", sub: "Direct" },
        { id: "device-bbb", label: "localhost", sub: "DERP ord" },
      ],
    };
    const findDup = makeFinder(dupDevices);
    const dupExactMatch = findDup(dupTopo, "device-bbb", dupDevices[1])?.id ?? null;
    const dupMissingMatch = findDup({ nodes: [dupTopo.nodes[0]] }, "device-bbb", dupDevices[1]);

    const uniqueDevices = [{ id: "workstation", name: "Mac Studio" }];
    const uniqueTopo = { nodes: [{ id: "legacy-id", label: "Mac Studio", sub: "Host" }] };
    const uniqueLabelFallback = makeFinder(uniqueDevices)(uniqueTopo, "workstation", uniqueDevices[0])?.id ?? null;

    // 2. fetchTopology cancels superseded requests and ignores stale responses/errors.
    const topoStart = src.indexOf("let topologyReqSeq = 0;");
    const topoEnd = src.indexOf("let wolToastTimer = null;");
    if (topoStart < 0 || topoEnd <= topoStart) {
      throw new Error("Could not locate fetchTopology in app.js");
    }

    const rendered = [];
    const errors = [];
    const pending = [];
    const apiFetch = (_url, options) => new Promise((resolve, reject) => {
      pending.push({ resolve, reject, signal: options?.signal });
    });
    const fetchTopology = new Function(
      "apiFetch",
      "apiUrl",
      "renderTopology",
      "console",
      src.slice(topoStart, topoEnd) + "\nfunction setRequestError() {} function stampLatencyAge() {} function scheduleLatencyExpiry() {}" + "\nreturn fetchTopology;",
    )(apiFetch, (p) => p, (data) => rendered.push(data), { error: (e) => errors.push(String(e)) });

    const p1 = fetchTopology();
    const p2 = fetchTopology();
    const firstAborted = pending[0].signal.aborted;
    const secondAborted = pending[1].signal.aborted;

    // Newer request completes first, then older stale response arrives: stale must not overwrite.
    pending[1].resolve({ ok: true, json: async () => ({ nodes: [{ id: "fresh" }] }) });
    await p2;
    pending[0].resolve({ ok: true, json: async () => ({ nodes: [{ id: "stale" }] }) });
    await p1;
    const renderedAfterStale = [...rendered];

    // Superseded request rejecting with an error must not surface a stale error.
    const p3 = fetchTopology();
    const p4 = fetchTopology();
    pending[2].reject(new Error("stale network error"));
    pending[3].resolve({ ok: true, json: async () => ({ nodes: [{ id: "latest" }] }) });
    await Promise.all([p3, p4]);

    console.log(JSON.stringify({
      dupExactMatch,
      dupMissingMatch,
      uniqueLabelFallback,
      firstAborted,
      secondAborted,
      renderedAfterStale,
      errors,
      latestRendered: rendered.at(-1),
    }));
    """
    return json.loads(subprocess.check_output(["node", "--input-type=module", "-e", script], cwd=root, text=True, timeout=30))


def test_constellation_focus_and_topology_fetch_cancellation(constellation_and_topology_checks):
    assert constellation_and_topology_checks == {
        "dupExactMatch": "device-bbb",
        "dupMissingMatch": None,
        "uniqueLabelFallback": "legacy-id",
        "firstAborted": True,
        "secondAborted": False,
        "renderedAfterStale": [{"nodes": [{"id": "fresh"}]}],
        "errors": [],
        "latestRendered": {"nodes": [{"id": "latest"}]},
    }
