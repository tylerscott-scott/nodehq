from __future__ import annotations

from dataclasses import replace
from unittest.mock import Mock

import pytest

from nodehq.main import create_app

from fastapi.testclient import TestClient

from nodehq.services import v2_hub


@pytest.fixture
def enabled_client(settings):
    return TestClient(create_app(replace(settings, screen_control_enabled=True)), base_url="http://localhost",
                      headers={"X-API-Token": settings.api_token})


def test_pointer_injection_is_noop_off_macos(monkeypatch) -> None:
    monkeypatch.setattr(v2_hub.sys, "platform", "linux")
    for etype in ("move", "click", "right_click", "scroll"):
        assert v2_hub.apply_macos_pointer_event({"type": etype, "dx": 10, "dy": -5}) is False


def test_screen_input_reports_unavailable_pointer(enabled_client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(v2_hub, "apply_macos_pointer_event", lambda event: False)
    for payload in (
        {"type": "move", "dx": 14, "dy": -8},
        {"type": "click"},
        {"type": "right_click"},
        {"type": "scroll", "dx": 0, "dy": -120},
    ):
        res = enabled_client.post("/api/screen/input", json=payload)
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is False
        assert body["event"]["type"] == payload["type"]
        assert body["applied"] is False


def test_screen_input_demo_never_injects(enabled_client: TestClient, monkeypatch) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(v2_hub, "apply_macos_pointer_event", lambda ev: calls.append(ev) or True)
    res = enabled_client.post("/api/screen/input?demo=1", json={"type": "click", "demo": False})
    assert res.status_code == 200
    assert res.json()["applied"] is False
    assert calls == []

    res = enabled_client.post("/api/screen/input", json={"type": "click", "demo": True})
    assert res.status_code == 200
    assert res.json()["applied"] is True
    assert len(calls) == 1


def test_demo_and_live_pointer_limits_are_independent(enabled_client: TestClient, monkeypatch) -> None:
    # Freeze only the pointer clock, leaving the test client's event loop running.
    clock = Mock()
    clock.monotonic.return_value = 100.0
    monkeypatch.setattr(v2_hub, "time", clock)
    pointer = Mock(return_value=True)
    monkeypatch.setattr(v2_hub, "apply_macos_pointer_event", pointer)

    def click(demo):
        return enabled_client.post("/api/screen/input", params={"demo": demo}, json={"type": "click"})

    for demo in (1, 0):
        for _ in range(30):
            assert click(demo).status_code == 200
        assert click(demo).status_code == 429
    assert click(1).status_code == 429
    assert pointer.call_count == 30
    clock.monotonic.return_value += 1
    assert click(0).json()["applied"] is True
    assert click(1).json()["applied"] is False
    assert pointer.call_count == 31


def test_screen_input_survives_injection_errors(enabled_client: TestClient, monkeypatch) -> None:
    def boom(_ev):
        raise OSError("blocked")

    monkeypatch.setattr(v2_hub, "apply_macos_pointer_event", boom)
    res = enabled_client.post("/api/screen/input", json={"type": "move", "dx": 3, "dy": 3})
    assert res.status_code == 200
    assert res.json()["applied"] is False


def test_live_capture_includes_cursor_flag() -> None:
    from pathlib import Path

    src = Path("nodehq/services/screen.py").read_text(encoding="utf-8")
    assert '"/usr/sbin/screencapture", "-x", "-C", "-t", "jpg"' in src
