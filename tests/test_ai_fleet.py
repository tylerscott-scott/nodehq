"""Only synthetic backend documents and host counters enter the fleet tests."""

import asyncio
import secrets
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from nodehq.main import create_app
from nodehq.services import ai_fleet as fleet
from nodehq.services.telemetry import HostReadings

URL = "/api/local-ai/fleet"
PROPS = {"model_path": "/private/example/Llama-3.1.gguf", "default_generation_settings": {"n_ctx": 131072}}
SLOT = {"id": 0, "id_task": 7, "is_processing": True, "next_token": [{"n_decoded": 25}],
        "n_prompt_tokens_processed": 200, "prompt": "private input"}


@pytest.fixture
def backend(monkeypatch):
    calls = []
    data = {
        "/props": PROPS.copy(), "/slots": [SLOT.copy()],
        "/metrics": "llamacpp:predicted_tokens_seconds 36.2\nllamacpp_prompt_tokens_seconds 310\n"
                    "llamacpp:requests_deferred 2\nllamacpp:tokens_predicted_total 9000",
    }

    async def handle(request):
        assert request.method == "GET" and not request.url.query
        path = request.url.path
        calls.append(path)
        value = data[path]
        if callable(value):
            return await value()
        if isinstance(value, Exception):
            raise value
        if isinstance(value, httpx.Response):
            return value
        return httpx.Response(200, text=value) if isinstance(value, str) else httpx.Response(200, json=value)

    original = httpx.AsyncClient
    monkeypatch.setattr(fleet.httpx, "AsyncClient",
                        lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs))
    hardware = Mock(return_value={
        "gpu_memory_type": "unified", "unified_mem_used_gb": 40, "unified_mem_total_gb": 64,
        "model_gb": 20, "system_gb": 8, "gpu_load_pct": 0, "cpu_load_pct": 50,
        "cpu_temp_c": 44, "gpu_temp_c": 49, "gpu_power_w": 16.5, "cpu_power_w": 6,
        "disk": {"used": 3 * fleet.GIB, "total": 4 * fleet.GIB}, "host": "private hostname",
    })
    monkeypatch.setattr(HostReadings, "snapshot", hardware)
    return SimpleNamespace(data=data, calls=calls, hardware=hardware, client=original)


@pytest.fixture
def clock(monkeypatch):
    clock = Mock(return_value=100.0)
    monkeypatch.setattr("nodehq.main.time", Mock(wraps=time, monotonic=clock))
    return clock


def api(settings, **changes):
    cfg = replace(settings, local_llm_configured=True, local_llm_label="private name", **changes)
    return TestClient(create_app(cfg), base_url="http://localhost", headers={"X-API-Token": cfg.api_token})


def test_read_only_projection(backend, settings):
    client = api(settings)
    response = client.get(URL + "?demo=0&url=http://example.invalid")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["mode"] == "live"
    machine, = data["machines"]
    assert machine["model"] == "Llama-3.1" and machine["context"] == 131072
    assert (machine["decode"], machine["prefill"]) == (36.2, 310)
    assert (machine["running"], machine["queued"], machine["status"]) == (1, 2, "online")
    assert machine["unified"] and machine["other_gb"] == 12
    assert (machine["gpu_load"], machine["gpu_power"], machine["cpu_temp"]) == (0, 16.5, 44)
    assert (machine["storage_used"], machine["storage_total"]) == (3, 4)
    assert not any(word in response.text for word in ("private", "token", "cost", "127.0.0.1", "9000"))
    assert client.post(URL).status_code == 405
    assert sorted(backend.calls) == ["/metrics", "/props", "/props", "/slots"]


def test_no_access_and_no_configuration(backend, settings):
    client = api(settings)
    client.headers.clear()
    assert client.get(URL).status_code in (401, 403)
    assert api(settings, llama_server_url="").get(URL).json() == {"mode": "live", "machines": []}
    assert not backend.calls and not backend.hardware.called


@pytest.mark.parametrize("mode", ["hosted", "demo", "query"])
def test_demo_never_probes(backend, settings, mode):
    client = api(settings, demo_mode=mode != "query", hosted_demo=mode == "hosted")
    response = client.get(URL + ("?demo=1&demo=0" if mode == "query" else "?demo=0"))
    data = response.json()
    assert data["mode"] == "demo" and "private" not in response.text
    assert not backend.calls and not backend.hardware.called
    machines = data["machines"]
    assert {m["backend"] for m in machines} == {"llama.cpp", "llama.cpp RPC", "exo"}
    for m in machines:
        if m["role"] == "Worker":
            assert any(h["name"] == m["head"] and h["role"] == "Head" for h in machines)


@pytest.mark.parametrize(("failure", "status"), [
    (httpx.ConnectError("private"), "offline"), (httpx.ReadTimeout("private"), "timeout"),
    (httpx.Response(503, text="private"), "offline"), (httpx.Response(302, headers={"location": "/write"}), "offline"),
    (httpx.Response(200, text="not JSON"), "offline"), (" " * 524289, "offline"),
])
def test_down_timeout_and_recovery(backend, settings, failure, status, clock):
    client = api(settings)
    backend.data["/props"] = failure
    response = client.get(URL)
    machine, = response.json()["machines"]
    assert machine["status"] == status and "private" not in response.text
    assert machine["decode"] is machine["model"] is None and machine["cpu_load"] == 50
    backend.data["/props"] = PROPS
    clock.return_value += 3
    assert client.get(URL).json()["machines"][0]["status"] == "online"


@pytest.mark.anyio
async def test_total_deadline(backend, monkeypatch):
    async def hung():
        await asyncio.Event().wait()

    backend.data["/props"] = hung
    monkeypatch.setattr(fleet, "BUDGET", 0.05)
    collector = fleet.LlamaCollector("http://example.invalid", HostReadings(), 30)
    machine, = await asyncio.wait_for(collector.collect(), timeout=1)
    assert machine.status == "timeout" and not backend.hardware.called


@pytest.mark.anyio
async def test_slot_rates_only_for_consecutive_work(backend, monkeypatch):
    backend.data["/props"]["endpoint_metrics"] = False
    backend.data["/props"]["model_path"] = "/private/sha256-blob"
    monkeypatch.setenv("LLAMA_MODEL_ALIAS", "Llama 3.1")
    clock = Mock(side_effect=[100, 102, 105, 106, 107, 108])
    monkeypatch.setattr(fleet, "time", SimpleNamespace(monotonic=clock))
    collector = fleet.LlamaCollector("http://localhost:9001", HostReadings(), 3)
    first, = await collector.collect()
    assert first.model == "Llama 3.1" and first.decode is first.prefill is first.queued is None
    slot = backend.data["/slots"][0]
    slot.update(next_token={"n_decoded": 65}, n_prompt_tokens_processed=300)
    active, = await collector.collect()
    assert (active.decode, active.prefill) == (20, 50)
    stalled, = await collector.collect()
    assert stalled.status == "stalled" and stalled.decode == 0
    slot.update(id_task=8)
    new, = await collector.collect()
    assert new.decode is None and new.status == "online"
    slot.update(is_processing=False)
    idle, = await collector.collect()
    assert idle.status == "idle" and idle.running == 0
    slot.update(is_processing=True)
    assert (await collector.collect())[0].decode is None
    assert "/metrics" not in backend.calls


def test_remote_private_model_and_partial_data(backend, settings):
    backend.data.update({"/slots": {"active": 1}, "/metrics": "llamacpp:predicted_tokens_seconds NaN\n"
                         "llamacpp:requests_processing 3\nllamacpp:requests_deferred -1"})
    backend.data["/props"]["model_path"] = "private-finetune.gguf"
    response = api(settings, llama_server_url="https://example.invalid").get(URL)
    machine, = response.json()["machines"]
    assert machine["model"] == "Local model" and "private" not in response.text
    assert machine["decode"] is machine["queued"] is machine["memory_total"] is None
    assert machine["running"] == 3 and not backend.hardware.called


def test_changed_model_discards_scrape(backend, settings):
    readings = iter([PROPS, dict(PROPS, model_path="/another/Llama-3.1.gguf")])

    async def props():
        return httpx.Response(200, json=next(readings))

    backend.data["/props"] = props
    machine, = api(settings).get(URL).json()["machines"]
    assert machine["status"] == "changing" and machine["model"] is machine["decode"] is None


@pytest.mark.parametrize(("payload", "running"), [
    ({"active": [{"id": 1, "id_task": 2, "timings": {"predicted_per_second": 12.5}}]}, 1),
    ({"idle": [{"id": 1}]}, 0),
    ([{"id": 1, "state": 0}], 0),
    ([{"id": 1, "state": 1, "timings": {"predicted_per_second": 12.5}}], 1),
    ([{"state": 4}], None),
    ({"active": [None], "idle": []}, None),
])
def test_legacy_slots_without_prometheus(backend, settings, payload, running):
    backend.data["/props"]["endpoint_metrics"] = False
    backend.data["/slots"] = payload
    machine, = api(settings).get(URL).json()["machines"]
    assert machine["running"] == running
    assert machine["status"] == {None: "unknown", 0: "idle", 1: "online"}[running]
    assert machine["decode"] == (12.5 if running else None)


def test_no_activity_signals_are_unknown(backend, settings):
    backend.data.update({"/slots": httpx.Response(404), "/metrics": httpx.Response(404)})
    machine, = api(settings).get(URL).json()["machines"]
    assert machine["status"] == "unknown"
    assert machine["running"] is machine["queued"] is machine["decode"] is machine["prefill"] is None
    assert machine["context"] == 131072 and machine["storage_used"] == 3


def test_viewer_denied_even_with_cached_readings(backend, settings):
    client = api(settings, viewer_token=secrets.token_urlsafe())
    assert client.get(URL).status_code == 200
    client.headers.clear()
    client.headers["X-API-Token"] = client.app.state.settings.viewer_token
    for query in ("", "?demo=1"):
        response = client.get(URL + query)
        assert response.status_code == 403 and "machines" not in response.json()
    assert backend.calls.count("/slots") == 1


@pytest.mark.anyio
async def test_tabs_share_one_scrape_until_expiry(backend, settings, clock):
    app = api(settings).app
    transport = httpx.ASGITransport(app=app)
    headers = {"X-API-Token": settings.api_token}
    async with backend.client(transport=transport, base_url="http://localhost", headers=headers) as client:
        replies = await asyncio.gather(*(client.get(URL) for _ in range(4)))
        assert all(r.status_code == 200 and r.json() == replies[0].json() for r in replies)
        assert backend.calls.count("/slots") == backend.calls.count("/metrics") == 1
        assert backend.hardware.call_count == 1
        assert (await client.get(URL + "?demo=1")).json()["mode"] == "demo"
        backend.data["/slots"] = [{"is_processing": False}]
        clock.return_value = 101.9
        assert (await client.get(URL)).json() == replies[0].json()
        clock.return_value = 103.0
        fresh = await client.get(URL)
        assert fresh.json()["machines"][0]["running"] == 0
        assert backend.calls.count("/slots") == backend.calls.count("/metrics") == 2


@pytest.mark.parametrize("disk", [None, {"used": 300, "total": 700}])
def test_telemetry_disk_is_additive(monkeypatch, disk):
    from nodehq.services import telemetry

    sample = dict.fromkeys(telemetry.FIELDS)
    sample.update(ram=None, cpu_pct=17, gpu_pct=0)
    if disk is not None:
        sample["disk"] = disk
    monkeypatch.setattr(telemetry.metrics, "collect", lambda *, hardware: sample)
    result = telemetry.collect_host_telemetry()
    assert result["disk"] == disk
    assert result["cpu_load_pct"] == 17 and result["gpu_load_pct"] == 0
