from __future__ import annotations

import asyncio
import dataclasses
from unittest.mock import Mock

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


def test_successive_generations_keep_original_reading_times():
    svc = LocalAITelemetryService("http://example.invalid")

    def poll(now, metrics=""):
        return svc.build_live_snapshot({}, {"model_path": "one"}, BUSY_SLOTS if metrics else IDLE_SLOTS,
                                       metrics, host_telemetry={}, now=now)["performance"]

    poll(1, "llamacpp:predicted_tokens_seconds 12\nllamacpp:prompt_tokens_seconds 80\n"
            "llamacpp:draft_acceptance_rate 0.4")
    assert poll(2)["metrics_source"] == "last_run"
    poll(3, "llamacpp:predicted_tokens_seconds 8")
    idle = poll(4)
    assert (idle["gen_tps"], idle["prompt_tps"], idle["draft_accept_pct"], idle["peak_tps"]) == (8, 80, 40, 12)
    assert idle["metrics_sources"] == {
        "gen_tps": "last_run", "prompt_tps": "cached", "draft_accept_pct": "cached", "peak_tps": "cached",
    }
    assert idle["metrics_measured_at"] == {"gen_tps": 3, "prompt_tps": 1, "draft_accept_pct": 1, "peak_tps": 1}
    assert poll(5)["metrics_sources"] == idle["metrics_sources"]
    assert "measured_at" not in idle


@pytest.mark.parametrize("busy", [True, False])
def test_partial_readings_replace_only_measured_fields(busy):
    svc = LocalAITelemetryService("http://example.invalid")
    svc.record_speedtest({"model": "one", "avg_tps": 4, "prompt_tps": 75,
                          "draft_accept_pct": 25, "peak_tps": 10}, now=1)

    def poll(now, slots=IDLE_SLOTS, metrics=""):
        return svc.build_live_snapshot({}, {"model_path": "one"}, slots, metrics,
                                       host_telemetry={}, now=now)["performance"]

    slots = BUSY_SLOTS if busy else IDLE_SLOTS
    partial = poll(2, slots, "llamacpp:prompt_tokens_seconds 90\nllamacpp:draft_acceptance_rate 0.5")
    assert partial["prompt_tps"] == 90 and partial["draft_accept_pct"] == 50
    if busy:
        assert partial["gen_tps"] is None and "metrics_sources" not in partial
    poll(3, BUSY_SLOTS, "llamacpp:predicted_tokens_seconds 8")
    idle = poll(4)
    assert (idle["gen_tps"], idle["prompt_tps"], idle["draft_accept_pct"], idle["peak_tps"]) == (8, 90, 50, 10)
    assert idle["metrics_sources"] == {
        "gen_tps": "last_run", "prompt_tps": "cached", "draft_accept_pct": "cached", "peak_tps": "speedtest",
    }
    assert idle["metrics_measured_at"] == {"gen_tps": 3, "prompt_tps": 2, "draft_accept_pct": 2, "peak_tps": 1}
    poll(5, slots, "llamacpp:draft_acceptance_rate 0")
    assert poll(6)["draft_accept_pct"] == 0
    poll(7, slots, "llamacpp:prompt_tokens_seconds 95")
    assert poll(8)["prompt_tps"] == 95


def test_prompt_only_poll_survives_next_generation():
    svc = LocalAITelemetryService("http://example.invalid")
    svc.record_speedtest({"model": "one", "avg_tps": 4, "prompt_tps": 75, "draft_accept_pct": 25}, now=1)

    def poll(slots, metrics=""):
        # Two consecutive polls can share the same rounded timestamp.
        return svc.build_live_snapshot({}, {"model_path": "one"}, slots, metrics,
                                       host_telemetry={}, now=10)["performance"]

    poll(BUSY_SLOTS, "llamacpp:prompt_tokens_seconds 90")
    poll(BUSY_SLOTS, "llamacpp:predicted_tokens_seconds 8")
    idle = poll(IDLE_SLOTS)
    assert idle["prompt_tps"] == 90 and idle["metrics_sources"]["prompt_tps"] == "cached"
    assert idle["draft_accept_pct"] == 25 and idle["metrics_sources"]["draft_accept_pct"] == "speedtest"
    assert idle["metrics_sources"]["gen_tps"] == "last_run"
    svc.record_speedtest({"model": "one", "prompt_tps": 100}, now=11)
    updated = svc.build_live_snapshot({}, {"model_path": "one"}, IDLE_SLOTS, "", host_telemetry={}, now=12)
    assert updated["performance"]["prompt_tps"] == 100
    assert updated["performance"]["metrics_sources"]["draft_accept_pct"] == "cached"


@pytest.mark.anyio
@pytest.mark.parametrize("older_model", ["one", "two"])
async def test_delayed_poll_cannot_replace_newer_readings(monkeypatch, older_model):
    svc = LocalAITelemetryService("http://example.invalid")
    waiting, release = asyncio.Event(), asyncio.Event()
    # Even the unrounded clock may return the same time for consecutive polls.
    monkeypatch.setattr("nodehq.services.local_ai.time", Mock(time=lambda: 10.0))

    async def host_lookup(collect):
        if not waiting.is_set():
            waiting.set()
            await release.wait()
        return {}

    monkeypatch.setattr(asyncio, "to_thread", host_lookup)

    async def poll(model, metrics=""):
        responses = {
            "/health": httpx.Response(200, json={}),
            "/props": httpx.Response(200, json={"model_path": model}),
            "/slots": httpx.Response(200, json=BUSY_SLOTS if metrics else IDLE_SLOTS),
            "/metrics": httpx.Response(200, text=metrics),
        }
        transport = httpx.MockTransport(lambda request: responses[request.url.path])
        async with httpx.AsyncClient(transport=transport) as client:
            return await svc.get_snapshot(client=client)

    async with asyncio.timeout(5):
        older = asyncio.create_task(poll(older_model, "llamacpp:prompt_tokens_seconds 70"))
        try:
            await waiting.wait()
            newer = await poll("one", "llamacpp:prompt_tokens_seconds 90\nllamacpp:predicted_tokens_seconds 12")
            assert newer["performance"]["prompt_tps"] == 90
        finally:
            release.set()
            delayed = await older
        assert delayed["performance"]["prompt_tps"] == 70
        idle = await poll("one")
    perf = idle["performance"]
    assert perf["prompt_tps"] == 90
    assert perf["gen_tps"] == perf["peak_tps"] == 12
    assert perf["metrics_source"] == "last_run"
    assert [point["prompt_tps"] for point in idle["history"]] == [90, None]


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
