from __future__ import annotations

import dataclasses
import httpx
import pytest

from nodehq.config import Settings
from nodehq.main import create_app
from nodehq.services.local_ai import LocalAITelemetryService
from fastapi.testclient import TestClient

IDLE_SLOTS = [{"id": 0, "is_processing": False, "n_ctx": 32768, "n_past": 0}]
BUSY_SLOTS = [{"id": 0, "is_processing": True, "n_ctx": 32768, "n_past": 120,
               "timings": {"predicted_per_second": 31.5}}]


def test_idle_slot_after_speedtest_keeps_last_measured_generation_and_draft():
    svc = LocalAITelemetryService("http://localhost:8080")
    svc.record_speedtest({
        "backend": "llama.cpp",
        "avg_tps": 4.2,
        "peak_tps": 14.0,
        "prompt_tps": 88.4,
        "draft_accept_pct": 23.3,
        "samples": [{"sec": 1, "tps": 3}, {"sec": 2, "tps": 14}],
        "tokens_generated": 120,
    })
    snap = svc.build_live_snapshot(
        {"status": "ok"}, {"model_path": "/models/Muse-Glimmer-1.5-30B-GGUF.gguf"},
        IDLE_SLOTS, "", host_telemetry={},
    )
    perf = snap["performance"]
    assert perf["gen_tps"] == 4.2
    assert perf["draft_accept_pct"] == 23.3
    assert perf["prompt_tps"] == 88.4
    assert perf["peak_tps"] == 14.0
    assert perf["metrics_source"] == "speedtest"
    # History keeps the raw idle poll (null) so the sparkline is not rewritten.
    assert snap["history"][-1]["gen_tps"] is None
    assert any(p.get("source") == "speedtest" for p in snap["history"])


def test_live_generation_takes_precedence_over_last_speedtest():
    svc = LocalAITelemetryService("http://localhost:8080")
    svc.record_speedtest({"backend": "llama.cpp", "avg_tps": 4.2, "draft_accept_pct": 23.3,
                          "samples": [{"sec": 1, "tps": 4}]})
    snap = svc.build_live_snapshot(
        {"status": "ok"}, {"model_path": "/models/m.gguf"}, BUSY_SLOTS,
        "llamacpp:predicted_tokens_seconds 31.5\n", host_telemetry={},
    )
    assert snap["performance"]["gen_tps"] == 31.5
    assert snap["performance"].get("metrics_source") is None


def test_idle_retains_each_measurement_source():
    svc = LocalAITelemetryService("http://example.invalid")
    svc.record_speedtest({"model": "one", "avg_tps": 4, "peak_tps": 10,
                          "prompt_tps": 75, "draft_accept_pct": 25})

    def poll(speed=None):
        slots = [{"is_processing": speed is not None}]
        metrics = "" if speed is None else f"llamacpp:predicted_tokens_seconds {speed}"
        return svc.build_live_snapshot({}, {"model_path": "one"}, slots, metrics, host_telemetry={})["performance"]

    assert poll()["metrics_source"] == "speedtest"
    live = poll(8)
    assert live["gen_tps"] == 8 and live["draft_accept_pct"] is None and live["prompt_tps"] is None
    assert "metrics_sources" not in live
    idle = poll()
    assert (idle["gen_tps"], idle["prompt_tps"], idle["draft_accept_pct"], idle["peak_tps"]) == (8, 75, 25, 10)
    assert idle["metrics_source"] == "mixed"
    assert idle["metrics_sources"] == {
        "gen_tps": "last_run", "prompt_tps": "speedtest",
        "draft_accept_pct": "speedtest", "peak_tps": "speedtest",
    }
    poll(12)
    updated = poll()
    assert updated["peak_tps"] == 12
    assert updated["metrics_sources"] == {**idle["metrics_sources"], "peak_tps": "last_run"}


def test_idle_without_any_measurement_stays_blank():
    svc = LocalAITelemetryService("http://localhost:8080")
    snap = svc.build_live_snapshot({"status": "ok"}, {"model_path": "/models/m.gguf"}, IDLE_SLOTS, "", host_telemetry={})
    assert snap["performance"]["gen_tps"] is None
    assert snap["performance"]["draft_accept_pct"] is None


def _live_backend(monkeypatch, model_path="/models/Muse-Glimmer-1.5-30B-GGUF.gguf"):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/props":
            return httpx.Response(200, json={"model_path": model_path, "default_generation_settings": {"n_ctx": 32768}})
        if path == "/slots":
            return httpx.Response(200, json=IDLE_SLOTS)
        if path == "/metrics":
            return httpx.Response(200, text="")
        return httpx.Response(404)

    real_async = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: real_async(*a, **{**kw, "transport": httpx.MockTransport(handler)}))


@pytest.fixture
def live_client(settings):
    settings = dataclasses.replace(settings, llama_server_url="http://127.0.0.1:18080")
    return TestClient(create_app(settings), base_url="http://localhost", headers={"X-API-Token": settings.api_token})


def test_single_model_server_without_switcher_lists_active_model(monkeypatch, live_client):
    _live_backend(monkeypatch)
    models = live_client.get("/api/local-ai/models").json()
    assert models["switch_supported"] is False
    assert models["active_model_id"] == "active"
    assert [m["label"] for m in models["models"]] == ["Muse-Glimmer-1.5-30B-GGUF.gguf"]

    snap = live_client.get("/api/local-ai").json()
    assert snap["models"]["models"][0]["label"] == "Muse-Glimmer-1.5-30B-GGUF.gguf"
    assert snap["models"]["switch_supported"] is False


def test_api_idle_after_speedtest_reports_last_test(monkeypatch, live_client):
    _live_backend(monkeypatch)
    live_client.app.state.local_ai.record_speedtest({
        "backend": "llama.cpp", "avg_tps": 4.2, "peak_tps": 14.0, "prompt_tps": 90.0,
        "draft_accept_pct": 23.3, "samples": [{"sec": 1, "tps": 14}], "tokens_generated": 50,
    })
    perf = live_client.get("/api/local-ai").json()["performance"]
    assert perf["gen_tps"] == 4.2
    assert perf["draft_accept_pct"] == 23.3
    assert perf["metrics_source"] == "speedtest"


def test_demo_models_unchanged(client):
    models = client.get("/api/local-ai/models?demo=1").json()
    assert models["switch_supported"] is True
    assert len(models["models"]) == 3
