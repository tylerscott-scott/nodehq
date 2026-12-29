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
        "model": "/models/Muse-Glimmer-1.5-30B-GGUF.gguf",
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
    svc.record_speedtest({"backend": "llama.cpp", "model": "/models/m.gguf", "avg_tps": 4.2, "draft_accept_pct": 23.3,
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
        "model": "/models/Muse-Glimmer-1.5-30B-GGUF.gguf",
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


def _benchmark_backend(monkeypatch, final_model="", props=None):
    final = {"stop": True, "model": final_model, "tokens_predicted": 17,
             "timings": {"predicted_per_second": 17, "prompt_per_second": 88,
                         "draft_n": 4, "draft_n_accepted": 1}}

    def handler(request):
        if request.url.path == "/props":
            return metadata(str(request.url))
        assert request.url.path == "/completion"
        return httpx.Response(200, json=final)

    def metadata(url, **kwargs):
        assert url.endswith("/props")
        if props is None:
            # Even a matching path in a failed response is not evidence.
            return httpx.Response(503, json={"model_path": "second/model.gguf"})
        return httpx.Response(200, json=props)

    factory = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: factory(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(httpx, "get", metadata)
    monkeypatch.setattr("nodehq.services.local_ai.collect_host_telemetry", lambda: {})


@pytest.mark.parametrize(("final_model", "props"), [
    ("", None),
    ("", {}),
    ("first/model.gguf", None),
    ("", {"model_path": "first/model.gguf"}),
    ("model.gguf", None),
])
def test_benchmark_identity_before_first_poll(monkeypatch, live_client, final_model, props):
    _benchmark_backend(monkeypatch, final_model, props)
    _live_backend(monkeypatch, "second/model.gguf")
    response = live_client.post("/api/local-ai/speedtest")
    assert response.is_success and response.json()["avg_tps"] == 17
    assert "first/" not in response.text
    assert response.json()["model"] == ("model.gguf" if final_model or props else "llama-server model")
    idle = live_client.get("/api/local-ai")
    assert "first/" not in idle.text and "second/" not in idle.text
    perf = idle.json()["performance"]
    assert all(perf.get(k) is None for k in ("gen_tps", "prompt_tps", "peak_tps", "draft_accept_pct"))
    assert "metrics_sources" not in perf


def test_benchmark_matches_full_path_and_measurement_order(monkeypatch, live_client):
    _benchmark_backend(monkeypatch, "first/model.gguf")
    _live_backend(monkeypatch, "first/model.gguf")
    assert live_client.post("/api/local-ai/speedtest").is_success
    perf = live_client.get("/api/local-ai").json()["performance"]
    assert (perf["gen_tps"], perf["prompt_tps"], perf["draft_accept_pct"], perf["peak_tps"]) == (17, 88, 25, 17)
    assert perf["metrics_source"] == "speedtest"

    # Delivery from the worker can lag behind a newer reading.
    service = live_client.app.state.local_ai
    delayed = live_client.app.state.v2.run_speedtest()
    props = {"model_path": "second/model.gguf"}
    service.build_live_snapshot({}, props, BUSY_SLOTS, "llamacpp:prompt_tokens_seconds 90", host_telemetry={})
    service.record_speedtest(delayed)
    idle = service.build_live_snapshot({}, props, IDLE_SLOTS, "", host_telemetry={})
    assert idle["performance"]["prompt_tps"] == 90
    assert idle["performance"]["gen_tps"] is None
    assert idle["history"][-2]["prompt_tps"] == 90


@pytest.mark.anyio
@pytest.mark.parametrize("delay", ["health", "host", "other_model", "slots"])
async def test_concurrent_idle_and_measurement_order(monkeypatch, delay):
    service = LocalAITelemetryService("http://example.invalid")
    service.record_speedtest({"model": "one", "avg_tps": 5, "prompt_tps": 80}, now=9)
    waiting, release = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr("nodehq.services.local_ai.time", Mock(time=lambda: 10.0))

    async def pause():
        waiting.set()
        await release.wait()

    async def host_lookup(collect):
        if delay in ("host", "other_model") and not waiting.is_set():
            await pause()
        return {}

    monkeypatch.setattr(asyncio, "to_thread", host_lookup)
    rates = iter([70, 90, None])

    async def respond(request):
        if delay in ("health", "slots") and request.url.path == "/" + delay and not waiting.is_set():
            await pause()
        if request.url.path == "/props":
            name = "two" if delay in ("other_model", "slots") and not waiting.is_set() else "one"
            return httpx.Response(200, json={"model_path": name})
        if request.url.path == "/metrics":
            speed = next(rates) if delay == "health" else None
            return httpx.Response(200, text=f"llamacpp:prompt_tokens_seconds {speed}" if speed else "")
        return httpx.Response(200, json=IDLE_SLOTS if request.url.path == "/slots" else {})

    async with asyncio.timeout(5), httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        first = asyncio.create_task(service.get_snapshot(client=client))
        try:
            await waiting.wait()
            second = await service.get_snapshot(client=client)
        finally:
            release.set()
            delayed = await first
        idle = await service.get_snapshot(client=client)
    if delay == "health":
        assert second["performance"]["prompt_tps"] == 70
        assert delayed["performance"]["prompt_tps"] == idle["performance"]["prompt_tps"] == 90
        assert [p["prompt_tps"] for p in idle["history"]] == [80, 70, 90, None]
    else:
        assert (second["performance"]["gen_tps"], second["performance"]["prompt_tps"]) == (5, 80)
        if delay == "host":
            assert delayed["performance"] == second["performance"]
        else:
            assert delayed["performance"]["gen_tps"] is delayed["performance"]["prompt_tps"] is None
        assert idle["performance"] == second["performance"]
        assert len(idle["history"]) == 3


def test_cumulative_readings_keep_their_sources(monkeypatch, live_client):
    _live_backend(monkeypatch, "one")
    monkeypatch.setattr("nodehq.services.local_ai.collect_host_telemetry", lambda: {})
    service = live_client.app.state.local_ai
    counters = ("llamacpp:predicted_tokens_total 4000\nllamacpp:predicted_tokens_seconds_total 100\n"
                "llamacpp_prompt_tokens_total 2000\nllamacpp_prompt_tokens_seconds_total 10\n"
                "llamacpp:draft_tokens_accepted 13\nllamacpp:draft_tokens_total 100")
    live = service.build_live_snapshot({}, {"model_path": "one"}, BUSY_SLOTS, counters, host_telemetry={}, now=1)
    fields = ("gen_tps", "prompt_tps", "draft_accept_pct")
    assert live["performance"]["metrics_sources"] == dict.fromkeys(fields, "aggregate")
    idle = live_client.get("/api/local-ai").json()["performance"]
    assert (idle["gen_tps"], idle["prompt_tps"], idle["draft_accept_pct"]) == (40, 200, 13)
    assert idle["metrics_sources"] == dict.fromkeys(fields, "cached")
    assert idle["measured_at"] == 1 and "peak_tps" not in idle

    service.build_live_snapshot({}, {"model_path": "one"}, BUSY_SLOTS,
                                counters + "\nllamacpp_prompt_tokens_seconds 77", host_telemetry={})
    updated = live_client.get("/api/local-ai").json()["performance"]
    assert updated["prompt_tps"] == 77
    assert updated["metrics_sources"] == {**idle["metrics_sources"], "prompt_tps": "last_run"}

    # Draft counts in a slot describe a request, unlike the server totals.
    slots = [{"is_processing": True, "timings": {"draft_n": 4, "draft_n_accepted": 3}}]
    service.build_live_snapshot({}, {"model_path": "one"}, slots, "", host_telemetry={})
    from_slot = live_client.get("/api/local-ai").json()["performance"]
    assert from_slot["draft_accept_pct"] == 75
    assert from_slot["metrics_sources"]["draft_accept_pct"] == "last_run"


@pytest.mark.anyio
async def test_ollama_benchmark_requires_same_backend_and_digest(monkeypatch, live_client):
    current = {"name": "sample", "digest": "version-one"}
    service = live_client.app.state.local_ai

    def respond(request):
        if request.url.path == "/health":
            return httpx.Response(404)
        if request.url.path == "/api/generate":
            return httpx.Response(200, json={"done": True, "eval_count": 7, "eval_duration": 1000000000})
        assert request.url.path in ("/api/tags", "/api/ps")
        return httpx.Response(200, json={"models": [current]})

    factory = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: factory(transport=httpx.MockTransport(respond)))
    monkeypatch.setattr(httpx, "get", lambda url, **kw: respond(httpx.Request("GET", url)))
    monkeypatch.setattr("nodehq.services.local_ai.collect_host_telemetry", lambda: {})

    def benchmark():
        result = live_client.app.state.v2._live_speedtest_ollama("http://example.invalid")
        assert "version-one" not in str(result)
        service.record_speedtest(result)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        benchmark()
        assert (await service.get_snapshot(client=client))["performance"]["gen_tps"] == 7
        current["digest"] = "version-two"
        assert (await service.get_snapshot(client=client))["performance"]["gen_tps"] is None
        benchmark()
        other = service.build_live_snapshot({}, {"model_path": "sample"}, IDLE_SLOTS, "", host_telemetry={})
        assert other["performance"]["gen_tps"] is None


def test_benchmark_stops_before_slow_stream_cleanup(monkeypatch, live_client):
    service = live_client.app.state.local_ai
    props = {"model_path": "one"}

    class DelayedClose(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"stop":true,"model":"one","tokens_predicted":17,"timings":{"predicted_per_second":17}}\n'

        def close(self):
            # A new scrape arrives after the final token, before the worker returns.
            service.build_live_snapshot({}, props, BUSY_SLOTS, "llamacpp:predicted_tokens_seconds 24",
                                        host_telemetry={})

    factory = httpx.Client
    paths = []

    def respond(request):
        paths.append(request.url.path)
        if request.url.path == "/props":
            return httpx.Response(200, json=props)
        return httpx.Response(200, stream=DelayedClose())

    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(httpx, "Client", lambda **kw: factory(transport=transport))
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: pytest.fail("Unexpected metadata lookup"))
    benchmark = live_client.app.state.v2.run_speedtest()
    assert paths == ["/props", "/completion"]
    assert benchmark["avg_tps"] == 17
    service.record_speedtest(benchmark)
    idle = service.build_live_snapshot({}, props, IDLE_SLOTS, "", host_telemetry={})
    assert idle["performance"]["gen_tps"] == 24
    assert idle["performance"]["metrics_source"] == "last_run"


@pytest.mark.anyio
@pytest.mark.parametrize("delay", ["slots", "metrics", "host"])
@pytest.mark.parametrize("newer", ["empty", "generation", "slot", "aggregate", "switch", "reload", "unload"])
async def test_poll_field_order_and_model_boundaries(monkeypatch, delay, newer):
    """A poll can be older at /slots but newer at /metrics. Wall time cannot break ties."""
    service = LocalAITelemetryService("http://example.invalid")
    waiting, release = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr("nodehq.services.local_ai.time", Mock(time=lambda: 10.0))

    async def pause():
        waiting.set()
        await release.wait()

    async def host_lookup(collect):
        if delay == "host" and not waiting.is_set():
            await pause()
        return {}

    monkeypatch.setattr(asyncio, "to_thread", host_lookup)
    model = "first/sample"
    original = "llamacpp:predicted_tokens_seconds 17\nllamacpp:prompt_tokens_seconds 88"
    partial = {
        "generation": "llamacpp:predicted_tokens_seconds 24",
        "aggregate": "llamacpp:draft_tokens_accepted 1\nllamacpp:draft_tokens_total 2",
    }.get(newer, "")

    async def poll(kind):
        async def respond(request):
            if request.url.path == "/props":
                return httpx.Response(200, json={"model_path": model})
            if kind == "slow" and request.url.path == "/" + delay:
                await pause()
            if request.url.path == "/slots":
                if kind == "slow" or (kind == "fast" and newer == "slot"):
                    return httpx.Response(200, json=[{"is_processing": True, "n_draft": 4,
                                                      "n_accept": 1 if kind == "slow" else 3}])
                return httpx.Response(200, json=BUSY_SLOTS if kind == "fast" and partial else IDLE_SLOTS)
            if request.url.path == "/metrics":
                return httpx.Response(200, text={"slow": original, "fast": partial}.get(kind, ""))
            return httpx.Response(200, json={})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await service.get_snapshot(client=client)

    async with asyncio.timeout(5):
        slow = asyncio.create_task(poll("slow"))
        try:
            await waiting.wait()
            if newer in ("switch", "reload", "unload"):
                model = "" if newer == "unload" else "second/sample"
            await poll("fast")
            if newer in ("reload", "unload"):
                model = "first/sample"
                await poll("idle")
        finally:
            release.set()
            await slow
        left, right = await asyncio.gather(poll("idle"), poll("idle"))
    perf = left["performance"]
    assert perf == right["performance"]
    if newer in ("switch", "reload", "unload"):
        assert all(perf.get(k) is None for k in ("gen_tps", "prompt_tps", "draft_accept_pct", "peak_tps"))
        return
    speed = 24 if newer == "generation" and delay != "slots" else 17
    assert (perf["gen_tps"], perf["prompt_tps"], perf["draft_accept_pct"]) == (
        speed, 88, {"slot": 75, "aggregate": 50}.get(newer, 25))
    assert perf["peak_tps"] == (24 if newer == "generation" else 17)
    assert perf["metrics_sources"]["prompt_tps"] == (
        "last_run" if newer == "empty" or delay == "slots" else "cached")
    if newer == "aggregate":
        assert perf["metrics_sources"]["draft_accept_pct"] == "cached"


@pytest.mark.parametrize("backend", ["llama.cpp", "ollama"])
@pytest.mark.parametrize("cleanup", ["empty", "generation", "slower", "switch", "incomplete"])
def test_stream_completion_boundary(monkeypatch, live_client, backend, cleanup):
    from nodehq.services.v2_hub import SpeedtestUnavailableError

    service = live_client.app.state.local_ai
    hub = live_client.app.state.v2
    clock = 10.0
    monkeypatch.setattr("nodehq.services.v2_hub.time", Mock(time=lambda: clock, perf_counter=lambda: clock))
    model = "one/sample"
    complete = cleanup != "incomplete"
    newer_speed = {"generation": 24, "slower": 8, "incomplete": 24}.get(cleanup)

    def poll(metrics=""):
        return service.build_live_snapshot({}, {"model_path": model}, BUSY_SLOTS if metrics else IDLE_SLOTS,
                                           metrics, host_telemetry={}, now=clock)

    async def ollama_poll():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await service.get_snapshot(client=client)

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal clock
            clock += 1
            if backend == "ollama":
                yield b'{"done":true,"eval_count":17}\n' if complete else b'{"response":"text"}\n'
            elif complete:
                yield (b'{"stop":true,"tokens_predicted":17,"timings":'
                       b'{"prompt_per_second":88,"draft_n":4,"draft_n_accepted":1}}\n')
            else:
                yield b'{"stop":false,"tokens_predicted":17}\n'

        def close(self):
            nonlocal clock, model
            clock += 2
            if cleanup == "switch":
                model = "two/sample"
            if backend == "llama.cpp":
                poll(f"llamacpp:predicted_tokens_seconds {newer_speed}" if newer_speed else "")
            elif newer_speed:
                service.record_speedtest({"model": "sample", "digest": model, "backend": "ollama",
                                          "avg_tps": newer_speed})
            else:
                asyncio.run(ollama_poll())

    def respond(request):
        if request.url.path == "/health":
            return httpx.Response(404)
        if request.url.path == "/props":
            return httpx.Response(200, json={"model_path": model})
        if request.url.path in ("/api/ps", "/api/tags"):
            return httpx.Response(200, json={"models": [{"name": "sample", "digest": model}]})
        assert request.url.path in ("/completion", "/api/generate")
        return httpx.Response(200, stream=Stream())

    factory = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: factory(transport=httpx.MockTransport(respond)))
    monkeypatch.setattr(httpx, "get", lambda url, **kw: respond(httpx.Request("GET", url)))
    monkeypatch.setattr("nodehq.services.local_ai.collect_host_telemetry", lambda: {})

    def run():
        if backend == "ollama":
            return hub._live_speedtest_ollama("http://example.invalid")
        return hub._live_speedtest_llamacpp()

    if not complete:
        with pytest.raises(SpeedtestUnavailableError):
            run()
        if backend == "llama.cpp":
            assert poll()["performance"]["gen_tps"] == 24
        return
    result = run()
    assert (result["duration_sec"], result["avg_tps"], result["measured_wall_tps"]) == (1, 17, 17)
    assert result["completed_at"] == 11
    service.record_speedtest(result)
    if backend == "ollama":
        idle = asyncio.run(ollama_poll())
        if cleanup == "switch":
            assert not result.model_id.identifier
            assert idle["performance"]["gen_tps"] is None
        else:
            assert result.model_id.digest == model
            assert idle["performance"]["gen_tps"] == (newer_speed or 17)
        return
    idle = poll()
    perf = idle["performance"]
    if cleanup == "switch":
        assert result["model"] == "llama-server model"
        assert all(perf.get(k) is None for k in ("gen_tps", "prompt_tps", "draft_accept_pct", "peak_tps"))
    else:
        assert [p["gen_tps"] for p in idle["history"] if p.get("source") == "speedtest"] == [17]
        assert perf["gen_tps"] == (newer_speed or 17)
        assert perf["peak_tps"] == max(newer_speed or 0, 17)
        assert perf["prompt_tps"] == 88 and perf["draft_accept_pct"] == 25
        assert perf["metrics_sources"]["prompt_tps"] == "speedtest"
        assert perf["metrics_measured_at"]["prompt_tps"] == 11


@pytest.mark.parametrize("delayed", [False, True])
def test_ordered_measurement_sources_and_counters(delayed):
    from nodehq.services.local_ai import measurement_order
    from nodehq.services.token_store import TokenUsageStore

    service = LocalAITelemetryService("http://example.invalid", token_store=TokenUsageStore(":memory:"))
    props = {"model_path": "sample"}

    def orders():
        return measurement_order(), measurement_order()

    def sample(stamps, total, speed, accepted):
        slot_order, order = stamps
        slots = [{"is_processing": True, "n_draft": 4, "n_accept": accepted}]
        metrics = f"llamacpp:predicted_tokens_total {total}\nllamacpp:predicted_tokens_seconds {speed}"
        return service.build_live_snapshot({}, props, slots, metrics, host_telemetry={}, now=20,
                                           metrics_started_at=20, poll_order=order, slot_order=slot_order,
                                           slots_started_at=19)

    def idle():
        return service.build_live_snapshot({}, props, IDLE_SLOTS, "", host_telemetry={}, now=20)

    sample(orders(), 100, 5, 0)
    readings = [(orders(), 101, 32, 1), (orders(), 102, 24, 3)]
    for reading in reversed(readings) if delayed else readings:
        sample(*reading)
    snapshot = idle()
    perf = snapshot["performance"]
    assert snapshot["token_usage_24h"]["gen_tokens_24h"] == 2
    assert (perf["gen_tps"], perf["draft_accept_pct"], perf["peak_tps"]) == (24, 75, 32)
    assert perf["metrics_sources"] == {"gen_tps": "last_run", "draft_accept_pct": "last_run", "peak_tps": "cached"}
    assert perf["metrics_measured_at"] == {"gen_tps": 20, "draft_accept_pct": 19, "peak_tps": 20}


@pytest.mark.anyio
async def test_switch_during_scrape_cannot_bind_metrics_to_previous_model(monkeypatch):
    service = LocalAITelemetryService("http://example.invalid")
    monkeypatch.setattr("nodehq.services.local_ai.collect_host_telemetry", lambda: {})
    model = "first/sample"

    def respond(request):
        nonlocal model
        if request.url.path == "/props":
            return httpx.Response(200, json={"model_path": model})
        if request.url.path == "/slots":
            model = "second/sample"
            return httpx.Response(200, json=BUSY_SLOTS)
        if request.url.path == "/metrics":
            return httpx.Response(200, text="llamacpp:predicted_tokens_seconds 24")
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        mixed = await service.get_snapshot(client=client)
    assert mixed["performance"]["gen_tps"] is None
    for path in ("first/sample", "second/sample"):
        idle = service.build_live_snapshot({}, {"model_path": path}, IDLE_SLOTS, "", host_telemetry={})
        assert idle["performance"]["gen_tps"] is None


@pytest.mark.parametrize(("slot", "expected"), [
    ({"n_draft": 4}, 75),
    ({"timings": {"draft_n": 4}}, 75),
    ({"n_draft": 4, "n_accept": 0, "timings": {"draft_n": 4, "draft_n_accepted": 1}}, 0),
])
def test_partial_slot_counts_do_not_invent_acceptance(slot, expected):
    service = LocalAITelemetryService("http://example.invalid")
    service.record_speedtest({"model": "sample", "draft_accept_pct": 75})
    props = {"model_path": "sample"}
    service.build_live_snapshot({}, props, [{"is_processing": True, **slot}], "", host_telemetry={})
    idle = service.build_live_snapshot({}, props, IDLE_SLOTS, "", host_telemetry={})
    assert idle["performance"]["draft_accept_pct"] == expected
    assert idle["performance"]["metrics_source"] == ("speedtest" if expected else "last_run")


@pytest.mark.parametrize("completion", ["first/sample.gguf", "sample.gguf", "alias", "", "other", "other/sample.gguf"])
@pytest.mark.parametrize("after", ["stable", "switch", "missing", "renamed"])
@pytest.mark.parametrize("late_delivery", [False, True])
def test_benchmark_model_evidence(monkeypatch, settings, completion, after, late_delivery):
    """Only matching metadata can expand a short completion name to a path."""
    from nodehq.services.v2_hub import NodeHQV2Manager

    before = {"model_path": r"first\sample.gguf", "model_alias": "alias"}
    confirmed = {
        "stable": {**before, "model_path": "first/sample.gguf"},
        "switch": {**before, "model_path": "second/sample.gguf"},
        "missing": {},
        "renamed": {**before, "model_alias": "changed"},
    }[after]
    metadata = iter([before, confirmed])

    def respond(request):
        if request.url.path == "/props":
            return httpx.Response(200, json=next(metadata))
        assert request.url.path == "/completion"
        return httpx.Response(200, json={
            "stop": True, "model": completion, "tokens_predicted": 17,
            "timings": {"predicted_per_second": 17, "prompt_per_second": 88, "draft_n": 4, "draft_n_accepted": 1},
        })

    factory = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: factory(transport=httpx.MockTransport(respond)))
    result = NodeHQV2Manager(settings)._live_speedtest_llamacpp()
    assert result["avg_tps"] == result["peak_tps"] == 17
    assert "first/" not in str(result) and "other/" not in str(result)
    service = LocalAITelemetryService("http://example.invalid")
    if late_delivery:
        # A slower generation completes after the stream but before publication.
        live = service.build_live_snapshot({}, confirmed or before, BUSY_SLOTS, "llamacpp:predicted_tokens_seconds 14",
                                           host_telemetry={}, now=result["completed_at"])
        assert live["performance"]["gen_tps"] == 14
    service.record_speedtest(result)
    idle = service.build_live_snapshot({}, confirmed or before, [], "", host_telemetry={})
    perf = idle["performance"]
    usable = (completion == "first/sample.gguf" and after != "switch"
              or completion in ("sample.gguf", "") and after in ("stable", "renamed")
              or completion == "alias" and after == "stable")
    fields = ("gen_tps", "prompt_tps", "draft_accept_pct", "peak_tps")
    expected = dict(zip(fields, (17, 88, 25, 17))) if usable else {}
    sources = dict.fromkeys(expected, "speedtest")
    if late_delivery:
        expected["gen_tps"] = 14
        sources["gen_tps"] = "last_run"
        expected.setdefault("peak_tps", 14)
        sources.setdefault("peak_tps", "last_run")
    assert {k: perf.get(k) for k in fields if perf.get(k) is not None} == expected
    assert perf.get("metrics_sources", {}) == sources
    assert perf.get("metrics_measured_at", {}) == dict.fromkeys(expected, result["completed_at"])
    assert [p["gen_tps"] for p in idle["history"]] == ([17] if usable else []) + ([14] if late_delivery else []) + [None]
    assert sum(p.get("source") == "speedtest" for p in idle["history"]) == int(usable)
    assert "first/" not in str(idle) and "second/" not in str(idle)


@pytest.mark.anyio
@pytest.mark.parametrize("busy", [False, True])
@pytest.mark.parametrize("tie", [False, True])
@pytest.mark.parametrize("delay", ["slots", "metrics", "host"])
@pytest.mark.parametrize("intervening", ["empty", "generation", "draft_and_generation", "benchmark", "switch"])
async def test_endpoint_measurement_order(monkeypatch, busy, tie, delay, intervening):
    """Pause a mixed poll on either side of /metrics, with or without clock resolution."""
    service = LocalAITelemetryService("http://example.invalid")
    waiting, release = asyncio.Event(), asyncio.Event()
    model = "first/sample"
    clock = 10
    monkeypatch.setattr("nodehq.services.local_ai.time", Mock(time=lambda: clock))

    async def pause():
        waiting.set()
        await release.wait()

    async def host_lookup(collect):
        if delay == "host" and not waiting.is_set():
            await pause()
        return {}

    monkeypatch.setattr(asyncio, "to_thread", host_lookup)

    async def poll(kind):
        async def respond(request):
            path = request.url.path
            if kind == "slow" and path == "/" + delay:
                await pause()
            if path == "/props":
                return httpx.Response(200, json={"model_path": model})
            if path == "/slots":
                slot = {"is_processing": busy if kind == "slow" else kind in ("generation", "draft_and_generation")}
                if kind in ("slow", "draft_and_generation"):
                    slot.update(n_accept=1 if kind == "slow" else 3, n_draft=4)
                return httpx.Response(200, json=[slot])
            if path == "/metrics":
                rates = {"slow": "prompt_tokens_seconds 88", "generation": "predicted_tokens_seconds 24",
                         "draft_and_generation": "predicted_tokens_seconds 24"}
                return httpx.Response(200, text="llamacpp:" + rates[kind] if kind in rates else "")
            return httpx.Response(200, json={})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await service.get_snapshot(client=client)

    mid, late, end = (10, 10, 10) if tie else (11, 12, 13)
    async with asyncio.timeout(5):
        slow = asyncio.create_task(poll("slow"))
        try:
            await waiting.wait()
            clock = mid
            if intervening == "switch":
                model = "second/sample"
            if intervening == "benchmark":
                service.record_speedtest({"model": model, "avg_tps": 17, "peak_tps": 30}, now=mid)
            fast = await poll(intervening)
        finally:
            clock = late
            release.set()
            delayed = await slow
        clock = end
        idle = await poll("idle")

    performance = idle["performance"]
    if intervening == "switch":
        for snap in (fast, delayed, idle):
            assert not any(p["prompt_tps"] or p["draft_accept_pct"] for p in snap["history"])
            assert "metrics_sources" not in snap["performance"]
        assert performance["draft_accept_pct"] is performance["prompt_tps"] is None
        return

    has_draft = intervening == "draft_and_generation"
    benchmark = intervening == "benchmark"
    speed = 17 if benchmark else None if intervening == "empty" else 24
    assert fast["performance"]["gen_tps"] == speed
    assert fast["performance"]["draft_accept_pct"] == (75 if has_draft else None)
    returned = delayed["performance"]
    assert returned["gen_tps"] == (None if busy else speed)
    assert returned["prompt_tps"] == 88
    if has_draft and not busy:
        assert returned["draft_accept_pct"] == 75
        assert returned["draft_accepted"] is returned["draft_total"] is None
    else:
        assert returned["draft_accept_pct"] == 25
        assert (returned["draft_accepted"], returned["draft_total"]) == (1, 4)
    assert performance["draft_accepted"] is performance["draft_total"] is None
    assert (performance["gen_tps"], performance["prompt_tps"], performance["draft_accept_pct"],
            performance.get("peak_tps")) == (speed, 88, 75 if has_draft else 25, 30 if benchmark else speed)

    prompt_time = late if delay == "slots" else 10
    times = {"prompt_tps": prompt_time, "draft_accept_pct": mid if has_draft else 10}
    sources = {
        "prompt_tps": "last_run" if busy and (delay == "slots" or speed is None) else "cached",
        "draft_accept_pct": "last_run" if has_draft or (busy and speed is None) else "cached",
    }
    if speed is not None:
        times.update(gen_tps=mid, peak_tps=mid)
        source = "speedtest" if benchmark else "last_run"
        sources.update(gen_tps=source, peak_tps=source)
    assert performance["metrics_measured_at"] == times
    assert performance["metrics_sources"] == sources
    assert set(performance["metrics_filled"]) == sources.keys() - {"peak_tps"}
    labels = set(sources.values())
    assert performance["metrics_source"] == (labels.pop() if len(labels) == 1 else "mixed")
    filled = set() if busy else sources.keys() - {"prompt_tps", "draft_accept_pct"}
    if not busy and has_draft:
        filled.add("draft_accept_pct")
    assert returned.get("metrics_sources", {}) == {key: sources[key] for key in filled}
    assert returned.get("metrics_measured_at", {}) == {key: times[key] for key in filled}

    def trace(snap, field):
        return [(p["ts"], p[field]) for p in snap["history"] if p[field] is not None]

    for snap in (delayed, idle):
        assert trace(snap, "prompt_tps") == [(prompt_time, 88)]
        assert trace(snap, "gen_tps") == ([(mid, speed)] if speed else [])
        assert trace(snap, "draft_accept_pct") == ([(mid, 75)] if has_draft else [(10, 25)])
        assert not any(p["draft_accept_pct"] is not None and p["prompt_tps"] is not None for p in snap["history"])
        assert [p["ts"] for p in snap["history"]] == sorted(p["ts"] for p in snap["history"])
        assert sum(p.get("source") == "speedtest" for p in snap["history"]) == int(benchmark)
    assert idle["history"][:-1] == delayed["history"]
    assert idle["history"][-1]["ts"] == end
    # Ties still follow acquisition order. The delayed prefill was acquired
    # after the intervening generation only if /slots was held up.
    sequence = [key for point in idle["history"] for key in ("draft_accept_pct", "gen_tps", "prompt_tps")
                if point[key] is not None]
    if not speed:
        assert sequence == ["draft_accept_pct", "prompt_tps"]
    elif delay == "slots":
        assert sequence == ["draft_accept_pct", "gen_tps", "prompt_tps"]
    elif has_draft:
        assert sequence == ["prompt_tps", "draft_accept_pct", "gen_tps"]
    else:
        assert sequence == ["draft_accept_pct", "prompt_tps", "gen_tps"]


@pytest.mark.anyio
@pytest.mark.parametrize("tie", [False, True])
@pytest.mark.parametrize("shared_connection", [False, True])
@pytest.mark.parametrize("delayed_fields", ["prompt", "predicted", "both"])
async def test_shared_counter_order(tmp_path, monkeypatch, tie, shared_connection, delayed_fields):
    from nodehq.services.token_store import TokenUsageStore

    db = tmp_path / "usage.db"
    store = TokenUsageStore(":memory:" if shared_connection else db)
    first = LocalAITelemetryService("http://example.invalid", token_store=store)
    second = LocalAITelemetryService("http://example.invalid",
                                     token_store=store if shared_connection else TokenUsageStore(db))
    waiting, release = asyncio.Event(), asyncio.Event()
    clock = 10
    monkeypatch.setattr("nodehq.services.local_ai.time", Mock(time=lambda: clock))
    monkeypatch.setattr("nodehq.services.local_ai.collect_host_telemetry", lambda: {})

    async def poll(worker, prompt, generated, hold=False):
        async def respond(request):
            if request.url.path == "/props":
                return httpx.Response(200, json={"model_path": "first/sample"})
            if request.url.path != "/metrics":
                return httpx.Response(200, json={})
            if hold:
                waiting.set()
                await release.wait()
            text = "\n".join(f"llamacpp:{field}_tokens_total {count}"
                             for field, count in (("prompt", prompt), ("predicted", generated))
                             if not hold or delayed_fields in ("both", field))
            return httpx.Response(200, text=text)

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            snap = await worker.get_snapshot(client=client)
        assert snap["reachable"] and snap["performance"]["gen_tps"] is None
        assert "metrics_sources" not in snap["performance"] and "peak_tps" not in snap["performance"]
        usage = snap["token_usage_24h"]
        return usage["prompt_tokens_24h"], usage["gen_tokens_24h"], usage["total_tokens_24h"]

    async with asyncio.timeout(5):
        assert await poll(first, 200, 100) == (0, 0, 0)
        old = asyncio.create_task(poll(first, 201, 101, hold=True))
        try:
            await waiting.wait()
            clock = 10 if tie else 11
            assert await poll(second, 203, 102) == (3, 2, 5)
        finally:
            release.set()
            delayed = await old
        assert delayed == (3, 2, 5)
        assert await poll(first, 203, 102) == (3, 2, 5)
        if tie:
            # A decrease in one counter must not suppress growth in the other.
            assert await poll(first, 202, 104) == (3, 4, 7)
        assert await poll(second, 204, 105) == (4, 5, 9)
        clock += 1
        assert await poll(first, 2, 1) == (6, 6, 12)
        assert await poll(second, 4, 2) == (8, 7, 15)


@pytest.mark.parametrize("tie", [False, True])
@pytest.mark.parametrize("first_count", [7, 10])
@pytest.mark.parametrize("completion", ["first/sample", "sample", "alias", ""])
def test_benchmark_samples_interleave_with_poll(monkeypatch, settings, tie, first_count, completion):
    """A recording pause and an intervening poll must not backdate the final timings."""
    import json
    from nodehq.services.v2_hub import NodeHQV2Manager

    props = {"model_path": "first/sample", "model_alias": "alias"}
    service = LocalAITelemetryService("http://example.invalid")
    elapsed = 0.0

    def wall():
        return 10 if tie else 10 + elapsed

    monkeypatch.setattr("nodehq.services.v2_hub.time", Mock(time=wall, perf_counter=lambda: elapsed))

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal elapsed
            elapsed = 0.5
            yield json.dumps({"tokens_predicted": first_count}).encode() + b"\n"
            elapsed = 1.0
            live = service.build_live_snapshot({}, props, BUSY_SLOTS, "llamacpp:predicted_tokens_seconds 8",
                                               host_telemetry={}, now=wall())
            assert live["performance"]["gen_tps"] == 8
            elapsed = 1.2
            yield json.dumps({"stop": True, "model": completion, "tokens_predicted": 17,
                              "timings": {"predicted_per_second": 9, "prompt_per_second": 88,
                                          "draft_n": 4, "draft_n_accepted": 1}}).encode() + b"\n"

    def respond(request):
        if request.url.path == "/props":
            return httpx.Response(200, json=props)
        assert request.url.path == "/completion"
        return httpx.Response(200, stream=Stream())

    factory = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: factory(transport=httpx.MockTransport(respond)))
    result = NodeHQV2Manager(settings)._live_speedtest_llamacpp()
    assert result["samples"] == [{"sec": 1, "tps": first_count}, {"sec": 2, "tps": 17 - first_count}]
    service.record_speedtest(result)
    idle = service.build_live_snapshot({}, props, [], "", host_telemetry={}, now=12)
    perf = idle["performance"]
    assert (perf["gen_tps"], perf["prompt_tps"], perf["draft_accept_pct"], perf["peak_tps"]) == (9, 88, 25, 10)
    assert perf["metrics_source"] == "speedtest"
    start, mid, stop = (10, 10, 10) if tie else (10.5, 11, 11.2)
    assert perf["metrics_measured_at"] == {
        "gen_tps": stop, "prompt_tps": stop, "draft_accept_pct": stop,
        "peak_tps": start if first_count == 10 else stop,
    }
    assert [(p["ts"], p["gen_tps"], p["prompt_tps"], p["draft_accept_pct"]) for p in idle["history"]] == [
        (start, first_count, None, None), (mid, 8, None, None),
        (stop, 17 - first_count, 88, 25), (12, None, None, None),
    ]
