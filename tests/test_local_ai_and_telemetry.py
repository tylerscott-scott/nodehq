from __future__ import annotations

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from nodehq.services.local_ai import LocalAITelemetryService, extract_draft_acceptance, parse_prometheus_metrics
from nodehq.services.telemetry import (
    collect_host_telemetry,
    parse_memory_pressure,
    parse_swapusage,
    parse_top_cpu,
    parse_vm_stat,
)
from nodehq.services.token_store import TokenUsageStore


@pytest.mark.anyio
async def test_overlapping_metrics_responses_do_not_look_like_a_counter_reset(tmp_path, monkeypatch):
    endpoint = "http://localhost:8080"
    database = tmp_path / "usage.db"
    workers = [LocalAITelemetryService(endpoint, token_store=TokenUsageStore(database)) for _ in range(2)]
    monkeypatch.setattr("nodehq.services.local_ai.collect_host_telemetry", lambda: {})
    older_started = asyncio.Event()
    release_older = asyncio.Event()
    counts = iter([100, 101, 102, 102])

    async def backend(request):
        if request.url.path != "/metrics":
            return httpx.Response(200, json={})
        count = next(counts)
        if count == 101:
            older_started.set()
            await release_older.wait()
        return httpx.Response(200, text=f"llamacpp:predicted_tokens_total {count}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(backend)) as client:
        async def total(worker):
            result = await worker.get_snapshot(client=client)
            return result["token_usage_24h"]["total_tokens_24h"]

        assert await total(workers[0]) == 0
        async with asyncio.timeout(5):
            older = asyncio.create_task(total(workers[0]))
            try:
                await older_started.wait()
                assert await total(workers[1]) == 2
            finally:
                release_older.set()
                older_total = await older
            assert older_total == 2
        assert await total(workers[0]) == 2

SAMPLE_METRICS = """
# HELP llamacpp:predicted_tokens_seconds Generation throughput
# TYPE llamacpp:predicted_tokens_seconds gauge
llamacpp:predicted_tokens_seconds{model="demo-model {q4}"} 41.2 1700000000000
llamacpp:prompt_tokens_seconds 512.8
llamacpp:requests_processing 1
llamacpp:requests_deferred 0
llamacpp:draft_tokens_accepted 820
llamacpp:draft_tokens_total 1000
llamacpp:bad_nan NaN
llamacpp:bad_pos_inf +Inf
llamacpp:bad_neg_inf -Inf
llamacpp:bad_text not_a_number
"""


def test_parse_prometheus_metrics_quoted_labels_nan_inf_and_draft_acceptance() -> None:
    parsed = parse_prometheus_metrics(SAMPLE_METRICS)
    assert parsed["llamacpp:predicted_tokens_seconds"] == pytest.approx(41.2)
    assert parsed["llamacpp:prompt_tokens_seconds"] == pytest.approx(512.8)
    assert "llamacpp:bad_nan" not in parsed
    assert "llamacpp:bad_pos_inf" not in parsed
    assert "llamacpp:bad_neg_inf" not in parsed
    assert "llamacpp:bad_text" not in parsed

    pct, acc, tot = extract_draft_acceptance(parsed, [])
    assert pct == pytest.approx(82.0)
    assert acc == 820
    assert tot == 1000


def test_counter_pair_rate_fallback_and_dict_slots_and_live_token_store() -> None:
    store = TokenUsageStore(":memory:")
    svc = LocalAITelemetryService("http://127.0.0.1:8080", token_store=store)
    counter_only_metrics = """
llamacpp:prompt_tokens_total 10000
llamacpp:prompt_tokens_seconds_total 20.0
llamacpp:predicted_tokens_total 4000
llamacpp:predicted_tokens_seconds_total 100.0
llamacpp:draft_acceptance_rate 0.815
"""
    snap = svc.build_live_snapshot(
        health={"status": "ok"},
        props={"model_path": r"C:\models\demo-model-a.gguf", "n_ctx": 16384},
        slots_raw={"active": [{"id": 0, "n_ctx": 16384, "n_past": 4096}], "idle": [{"id": 1, "n_ctx": 16384}]},
        metrics_text=counter_only_metrics,
        now=1700000000.0,
    )
    assert snap["model"]["name"] == "demo-model-a.gguf"
    assert snap["performance"]["gen_tps"] == pytest.approx(40.0)
    assert snap["performance"]["prompt_tps"] == pytest.approx(500.0)
    assert snap["performance"]["draft_accept_pct"] == pytest.approx(81.5)
    assert snap["slots"]["active"] == 1
    assert snap["slots"]["total"] == 2
    assert snap["token_usage_24h"]["prompt_tokens_24h"] == 0
    assert snap["token_usage_24h"]["gen_tokens_24h"] == 0


def test_extract_draft_acceptance_from_slot_timings_fallback() -> None:
    slots = [
        {"id": 0, "is_processing": True, "timings": {"draft_n": 200, "draft_n_accepted": 156}},
    ]
    pct, acc, tot = extract_draft_acceptance({}, slots)
    assert pct == pytest.approx(78.0)
    assert acc == 156
    assert tot == 200


def test_local_ai_live_snapshot_parses_endpoints_and_honest_gpu(monkeypatch) -> None:
    monkeypatch.setattr("nodehq.helper.gpu.gpu_details", lambda: {})
    svc = LocalAITelemetryService("http://127.0.0.1:8080")
    snap = svc.build_live_snapshot(
        health={"status": "ok"},
        props={"model_path": "/models/demo-model-a-Q4_K_M.gguf", "default_generation_settings": {"n_ctx": 32768}},
        slots_raw=[{"id": 0, "is_processing": True, "n_ctx": 32768, "n_past": 8192}],
        metrics_text=SAMPLE_METRICS,
        now=1700000000.0,
    )
    assert snap["mode"] == "live"
    assert snap["reachable"] is True
    assert snap["model"]["name"] == "demo-model-a-Q4_K_M.gguf"
    assert snap["model"]["ctx_pct"] == pytest.approx(25.0)
    assert snap["performance"]["gen_tps"] == pytest.approx(41.2)
    assert snap["performance"]["draft_accept_pct"] == pytest.approx(82.0)
    assert snap["slots"]["active"] == 1
    assert snap["hardware"]["gpu_load_pct"] is None
    assert snap["hardware"]["gpu_status"] == "Unavailable"


def test_local_ai_demo_snapshot_clearly_labeled_demo(client: TestClient) -> None:
    res = client.get("/api/local-ai?demo=1")
    assert res.status_code == 200
    data = res.json()
    assert data["mode"] == "demo"
    assert data["telemetry_label"] == "Demo"
    assert data["performance"]["gen_tps"] > 30.0
    assert data["performance"]["draft_accept_pct"] > 50.0
    assert data["token_usage_24h"]["cloud_saved_usd_24h"] > 5.0
    assert data["hardware"]["source"] == "demo"
    assert len(data["history"]) >= 25


@pytest.mark.anyio
async def test_local_ai_fallback_shares_poll_deadline(monkeypatch):
    paths = []

    async def stalled(request):
        paths.append(request.url.path)
        if request.url.path == "/health":
            await asyncio.sleep(1.5)
            raise httpx.ReadTimeout("health timed out")
        await asyncio.Event().wait()

    service = LocalAITelemetryService("http://localhost:8080")
    monkeypatch.setattr(service, "_hardware", lambda: {"smart_status": "failing"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(stalled)) as http:
        async with asyncio.timeout(2.75):
            snap = await service.get_snapshot(client=http)
    assert paths == ["/health", "/api/tags"]
    assert snap["status"] == "unreachable" and not snap["reachable"]
    assert snap["performance"]["gen_tps"] is None
    assert snap["hardware"]["smart_status"] == "failing"


def test_local_ai_snapshot_does_not_reprobe_unknown_model(client, monkeypatch):
    paths = []

    def backend(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={})

    factory = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: factory(transport=httpx.MockTransport(backend), **kw))
    monkeypatch.setattr("nodehq.services.telemetry.collect_host_telemetry", lambda: {"smart_status": "healthy"})
    snap = client.get("/api/local-ai").json()
    assert snap["reachable"] and not snap["models"]["models"]
    assert paths.count("/props") == 1 and "/api/ps" not in paths
    assert snap["hardware"]["instance_id"] == client.get("/api/telemetry/hardware").json()["instance_id"]


@pytest.mark.anyio
async def test_local_ai_unreachable_live_degrades_gracefully(monkeypatch) -> None:
    monkeypatch.setattr("nodehq.helper.gpu.gpu_details", lambda: {})
    def _fail(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    transport = httpx.MockTransport(_fail)
    svc = LocalAITelemetryService("http://127.0.0.1:18999")
    async with httpx.AsyncClient(transport=transport) as http:
        snap = await svc.get_snapshot(demo=False, client=http)

    assert snap["mode"] == "live"
    assert snap["reachable"] is False
    assert snap["status"] == "unreachable"
    assert snap["hardware"]["gpu_load_pct"] is None


def test_macos_non_root_telemetry_parsers(monkeypatch) -> None:
    monkeypatch.setattr("nodehq.helper.gpu.gpu_details", lambda: {"gpu_pct": 26})
    vm_sample = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               102400.
Pages active:                             800000.
Pages inactive:                           200000.
Pages wired down:                         400000.
Pages occupied by compressor:             100000.
"""
    vm = parse_vm_stat(vm_sample)
    assert vm["page_size_bytes"] == 16384
    assert vm["used_gb"] > 19.0

    mp = parse_memory_pressure("The system has 68719476736 bytes\nSystem-wide memory free percentage: 44%\n")
    assert mp["free_pct"] == pytest.approx(44.0)
    assert mp["level"] == "normal"

    sw = parse_swapusage("vm.swapusage: total = 2048.00M  used = 512.00M  free = 1536.00M  (encrypted)")
    assert sw["total_gb"] == pytest.approx(2.0)
    assert sw["used_gb"] == pytest.approx(0.5)

    cpu = parse_top_cpu("CPU usage: 22.5% user, 8.5% sys, 69.0% idle")
    assert cpu["used_pct"] == pytest.approx(31.0)

    host = collect_host_telemetry()
    assert host["gpu_load_pct"] == 26
    assert host["gpu_status"] == "Measured"

def test_unmeasured_live_performance_and_slots_stay_unknown():
    service = LocalAITelemetryService("http://localhost:8080")
    snap = service.build_live_snapshot({}, {}, None, None, host_telemetry={})
    assert snap["model"]["ctx_total"] is None
    assert snap["performance"]["gen_tps"] is None
    assert snap["performance"]["baseline_tps"] is None
    assert snap["slots"] == {"active": None, "total": None, "queued": None, "items": []}
    snap = service.build_live_snapshot({}, {}, [], "llamacpp:predicted_tokens_seconds 0", host_telemetry={})
    assert snap["slots"]["total"] == 0
    assert snap["performance"]["gen_tps"] == 0


def test_llamacpp_speedtest_counts_tokens_not_stream_chunks(settings, monkeypatch):
    from nodehq.services.v2_hub import NodeHQV2Manager, SpeedtestUnavailableError
    import json

    final = {"stop": True, "model": "model"}
    def handler(request):
        messages = [{"content": "A multiple-word chunk"}, {"content": "and another."}, final]
        return httpx.Response(200, text="\n".join("data: " + json.dumps(m) for m in messages))

    client_factory = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client_factory(transport=httpx.MockTransport(handler)))
    hub = NodeHQV2Manager(settings)
    with pytest.raises(SpeedtestUnavailableError):
        hub._live_speedtest_llamacpp()
    final["timings"] = {"predicted_n": 8, "predicted_per_second": 2}
    benchmark = hub._live_speedtest_llamacpp()
    assert benchmark["tokens_generated"] == 8
    assert benchmark["avg_tps"] == 2
    assert benchmark["peak_tps"] is None
    assert benchmark["samples"] == []
    svc = LocalAITelemetryService("http://localhost:8080")
    svc.record_speedtest(benchmark)
    snap = svc.build_live_snapshot({}, {}, None, None, host_telemetry={})
    assert any(p.get("source") == "speedtest" and p["gen_tps"] == 2 for p in snap["history"])


def test_demo_snapshot_and_benchmark_follow_selected_model(client):
    assert client.post("/api/local-ai/switch?demo=1", json={"model_id": "demo-model-b"}).is_success
    snapshot = client.get("/api/local-ai?demo=1").json()
    benchmark = client.post("/api/local-ai/speedtest?demo=1").json()
    assert snapshot["model"]["name"] == benchmark["model"] == "demo-model-b-Q4_K_M.gguf"
    assert snapshot["performance"]["draft_accept_pct"] is None
    assert abs(snapshot["performance"]["gen_tps"] - benchmark["avg_tps"]) < 5


def test_llamacpp_speedtest_counts_final_empty_stop_event(settings, monkeypatch):
    from nodehq.services.v2_hub import NodeHQV2Manager
    import json

    def handler(request):
        messages = [
            {"content": "one", "tokens_predicted": 1, "stop": False},
            {"content": " two", "tokens_predicted": 2, "stop": False},
            {"content": "", "tokens_predicted": 3, "stop": True, "model": "sample",
             "timings": {"predicted_n": 3, "predicted_per_second": 12.0}},
        ]
        return httpx.Response(200, text="\n".join("data: " + json.dumps(m) for m in messages))

    client_factory = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client_factory(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: pytest.fail("Unexpected model metadata request"))
    hub = NodeHQV2Manager(settings)
    benchmark = hub._live_speedtest_llamacpp()
    assert benchmark["tokens_generated"] == 3
    assert benchmark["samples"]
    assert benchmark["peak_tps"] is not None


@pytest.mark.anyio
@pytest.mark.parametrize("load", [0, 42.5, None])
async def test_measured_gpu_history_on_both_backends(monkeypatch, load):
    service = LocalAITelemetryService("http://localhost:8080")
    hardware = {"gpu_load_pct": load}
    llama = service.build_live_snapshot({}, {}, [], None, host_telemetry=hardware)
    assert llama["history"][-1]["gpu_pct"] == load

    monkeypatch.setattr(service, "_hardware", lambda: hardware)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"models": []}))
    async with httpx.AsyncClient(transport=transport) as http:
        ollama = await service._ollama_snapshot(http)
    assert len(ollama["history"]) == 2
    assert ollama["history"][-1]["gpu_pct"] == load
@pytest.mark.parametrize("shape", ["object", "array", "flat"])
@pytest.mark.parametrize("past", [None, 1024])
def test_decoded_growth_refreshes_slot_and_aggregate(shape, past):
    service = LocalAITelemetryService("", job_stall_seconds=5)

    def sample(now, count):
        decoded = {"n_decoded": count}
        slot = {"id": 0, "n_past": past, "is_processing": True}
        if shape == "flat":
            slot.update(decoded)
        else:
            slot["next_token"] = decoded if shape == "object" else [decoded]
        return service.build_live_snapshot({}, {}, [slot], "", host_telemetry={}, now=now)

    sample(10, 1)
    assert sample(15, 1)["progress_state"] == "stalled"
    snap = sample(16, 136)
    item, = snap["slots"]["items"]
    assert item["tokens_used"] == (past or 136)
    assert snap["idle_seconds"] == item["idle_seconds"] == 0
    assert sample(21, 136)["progress_state"] == "stalled"


def test_prefill_growth_refreshes_only_processing_slot_and_aggregate():
    service = LocalAITelemetryService("", job_stall_seconds=5)

    def sample(now, processed):
        slot = {"id": 0, "n_past": 0, "next_token": [{"n_decoded": 0}]}
        if processed is not None:
            slot["n_prompt_tokens_processed"] = processed
        slots = {"active": [slot, {"id": 1, "n_prompt_tokens_processed": 128}]}
        return service.build_live_snapshot({}, {}, slots, "", host_telemetry={}, now=now)

    sample(10, 128)
    assert sample(15, None)["progress_state"] == "stalled"
    snap = sample(16, 4096)
    first, second = snap["slots"]["items"]
    assert snap["progress_state"] == first["progress_state"] == "working"
    assert snap["idle_seconds"] == first["idle_seconds"] == 0
    assert second["progress_state"] == "stalled" and second["idle_seconds"] == 6
    flat = sample(21, 4096)
    assert flat["progress_state"] == flat["slots"]["items"][0]["progress_state"] == "stalled"


def test_unavailable_props_preserve_clocks_until_model_change():
    service = LocalAITelemetryService("", job_stall_seconds=5)

    def sample(now, props):
        slots = [{"id": 1, "n_past": 10, "is_processing": True}]
        snap = service.build_live_snapshot({}, props, slots, "", host_telemetry={}, now=now)
        return snap["idle_seconds"], snap["slots"]["items"][0]["idle_seconds"]

    model = {"model_path": "sample-a.gguf"}
    assert sample(10, model) == (0, 0)
    assert sample(15, None) == (5, 5)
    assert sample(16, model) == (6, 6)
    assert sample(17, {"model_path": "sample-b.gguf"}) == (0, 0)


def test_new_task_resets_only_its_slot_and_aggregate():
    service = LocalAITelemetryService("", job_stall_seconds=5)

    def sample(now, task):
        slots = {"active": [{"id": 0, "id_task": task, "n_past": 4},
                            {"id": 1, "id_task": 7, "n_past": 12}]}
        return service.build_live_snapshot({}, {}, slots, "", host_telemetry={}, now=now)

    sample(10, 0)
    assert sample(15, None)["progress_state"] == "stalled"
    assert sample(16, 0)["progress_state"] == "stalled"
    snap = sample(17, 8)
    first, second = snap["slots"]["items"]
    assert first["id_task"] == 8
    assert snap["idle_seconds"] == first["idle_seconds"] == 0
    assert second["idle_seconds"] == 7 and second["progress_state"] == "stalled"


@pytest.mark.anyio
async def test_delayed_slots_cannot_roll_back_newer_reading(monkeypatch):
    from unittest.mock import Mock

    service = LocalAITelemetryService("http://localhost:8080", job_stall_seconds=5)
    monkeypatch.setattr("nodehq.services.local_ai.collect_host_telemetry", lambda: {})
    clock = Mock()
    monkeypatch.setattr("nodehq.services.local_ai.time", clock)
    started, release = asyncio.Event(), asyncio.Event()
    counts = iter([1, 136, 136, 136])

    async def backend(request):
        if request.url.path != "/slots":
            return httpx.Response(200, json={})
        count = next(counts)
        if count == 1:
            started.set()
            await release.wait()
        return httpx.Response(200, json=[{"id": 0, "is_processing": True, "n_past": count}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(backend)) as client, asyncio.timeout(5):
        clock.time.return_value = 10
        older = asyncio.create_task(service.get_snapshot(client=client))
        try:
            await started.wait()
            clock.time.return_value = 11
            newer = await service.get_snapshot(client=client)
            assert newer["idle_seconds"] == 0
            clock.time.return_value = 16
            latest = await service.get_snapshot(client=client)
            assert latest["progress_state"] == latest["slots"]["items"][0]["progress_state"] == "stalled"
        finally:
            clock.time.return_value = 17
            release.set()
            snap = await older
        assert snap == latest
        assert snap["slots"]["items"][0]["tokens_used"] == 136
        assert snap["idle_seconds"] == snap["slots"]["items"][0]["idle_seconds"] == 5
        assert [point["ctx_used"] for point in snap["history"]] == [136, 136]
        snap["slots"]["items"][0]["tokens_used"] = 0
        assert latest["slots"]["items"][0]["tokens_used"] == 136
        assert service.build_live_snapshot({}, {}, [], "", host_telemetry={}, now=12) == latest
        clock.time.return_value = 18
        following = await service.get_snapshot(client=client)
        assert following["idle_seconds"] == following["slots"]["items"][0]["idle_seconds"] == 7
        assert [point["ctx_used"] for point in following["history"]] == [136, 136, 136]
