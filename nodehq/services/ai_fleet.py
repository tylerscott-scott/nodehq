"""Read-only AI machine projections. Never serialize upstream documents or host identities."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx

from nodehq.helper.readings import number
from nodehq.services.job_progress import InferenceProgress
from nodehq.services.local_ai import _normalize_slots_payload, llama_model_path, parse_prometheus_metrics
from nodehq.services.telemetry import HostReadings, demo_hardware

BUDGET = 1.8
GIB = 2**30


@dataclass(slots=True)
class Machine:
    name: str
    backend: str
    status: str
    model: str | None = None
    context: int | None = None
    role: str = "Standalone"
    head: str | None = None
    decode: float | None = None
    prefill: float | None = None
    running: int | None = None
    queued: int | None = None
    memory_used: float | None = None
    memory_total: float | None = None
    model_gb: float | None = None
    system_gb: float | None = None
    other_gb: float | None = None
    unified: bool = False
    gpu_load: float | None = None
    cpu_load: float | None = None
    gpu_temp: float | None = None
    cpu_temp: float | None = None
    gpu_power: float | None = None
    cpu_power: float | None = None
    storage_used: float | None = None
    storage_total: float | None = None


class Collector(Protocol):
    async def collect(self) -> list[Machine]: ...


def demo_machines(model: dict[str, Any]) -> list[Machine]:
    hw = demo_hardware()
    used = hw["unified_mem_used_gb"]
    return [
        Machine("Mac Studio", "llama.cpp", "online", model["label"], model["ctx_total"],
                decode=model["est_tps"], prefill=485.7, running=2, queued=1,
                unified=True, memory_used=used, memory_total=32, model_gb=9, system_gb=4,
                other_gb=round(used - 13, 1), gpu_load=hw["gpu_load_pct"], cpu_load=hw["cpu_load_pct"],
                gpu_temp=49, cpu_temp=52.5, gpu_power=32.4, cpu_power=11.6, storage_used=541, storage_total=932),
        Machine("Studio 2", "exo", "online", "Demo Model XL", 131072, role="Head",
                decode=22.6, prefill=317.2, running=1, queued=0, unified=True,
                memory_used=98, memory_total=128, model_gb=80, system_gb=12, other_gb=6,
                gpu_load=91, cpu_load=36, gpu_temp=64, cpu_temp=57, gpu_power=61.5,
                cpu_power=14.1, storage_used=1260, storage_total=1863),
        Machine("Mini 1", "exo", "online", "Demo Model XL", 131072, role="Worker", head="Studio 2",
                unified=True, memory_used=51, memory_total=64, model_gb=40, system_gb=8, other_gb=3,
                gpu_load=83, cpu_load=27, gpu_temp=61, cpu_temp=54, gpu_power=26.7,
                cpu_power=8.3, storage_used=212, storage_total=465),
        Machine("Mini 2", "llama.cpp RPC", "idle", "Demo Model S", 32768, role="Head",
                running=0, queued=0, unified=True, memory_used=22, memory_total=32,
                model_gb=14, system_gb=6, other_gb=2, gpu_load=0, cpu_load=6,
                gpu_temp=34, cpu_temp=38, gpu_power=0.6, cpu_power=2.1, storage_used=195, storage_total=465),
        Machine("Mini 3", "llama.cpp RPC", "offline", role="Worker", head="Mini 2"),
    ]


def _count(raw: object) -> int | None:
    value = number(raw, 2**53 - 1)
    return int(value) if value is not None and value.is_integer() else None


def _public_model(path: str) -> str | None:
    # Filenames, custom aliases and blob identifiers can all identify the operator.
    if not path:
        return None
    name = path.rsplit("/", 1)[-1]
    if name.startswith(("sha256-", "sha256:")):
        name = os.getenv("LLAMA_MODEL_ALIAS", "")
    # Keep both the input length and grammar bounded even on malformed props.
    if len(name) > 96:
        return "Local model"
    match = re.fullmatch(
        r"(llama|qwen|gemma|mistral|deepseek|gpt-oss|phi)"
        r"(\d*(?:[- ._](?:\d+[bm]?|instruct|chat|q\d(?:_k(?:_[msl])?)?|int4))*)(?:\.gguf)?",
        name, re.I | re.ASCII,
    )
    return "".join(match.groups()) if match else "Local model"


def _hardware(machine: Machine, hw: dict[str, Any]) -> None:
    machine.unified = hw.get("gpu_memory_type") == "unified"
    machine.memory_used = number(hw.get("unified_mem_used_gb"), 2**20)
    machine.memory_total = number(hw.get("unified_mem_total_gb"), 2**20)
    # Attribute memory only when the provider can distinguish non-overlapping pools.
    model = number(hw.get("model_gb"), 2**20)
    system = number(hw.get("system_gb"), 2**20)
    if (machine.memory_used is not None and model is not None and system is not None
            and model + system <= machine.memory_used <= (machine.memory_total or 0)):
        machine.model_gb, machine.system_gb = model, system
        machine.other_gb = machine.memory_used - model - system
    machine.cpu_load = number(hw.get("cpu_load_pct"))
    machine.gpu_load = number(hw.get("gpu_load_pct"))
    machine.cpu_temp = number(hw.get("cpu_temp_c"), 150)
    machine.gpu_temp = number(hw.get("gpu_temp_c"), 150)
    machine.cpu_power = number(hw.get("cpu_power_w"), 10000)
    machine.gpu_power = number(hw.get("gpu_power_w"), 10000)
    disk = hw.get("disk") or {}
    used, total = _count(disk.get("used")), _count(disk.get("total"))
    if total and used is not None and used <= total:
        machine.storage_used, machine.storage_total = used / GIB, total / GIB


async def _read(client: httpx.AsyncClient, url: str) -> bytes:
    async with client.stream("GET", url) as response:
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > 512 * 1024:
                raise ValueError("Stats response too large")
            body.extend(chunk)
        return bytes(body)


async def _optional(client: httpx.AsyncClient, url: str) -> bytes:
    try:
        return await _read(client, url)
    except (ValueError, httpx.HTTPError, OSError):
        return b""


def _slots(raw: bytes) -> list[dict[str, Any]] | None:
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if isinstance(data, dict) and any(k in data for k in ("active", "idle")):
        if not all(isinstance(data.get(k, []), list) for k in ("active", "idle")):
            return None
        items = data.get("active", []) + data.get("idle", [])
    elif isinstance(data, list):
        items = data
    else:
        return None
    if not items or not all(isinstance(s, dict) for s in items):
        return None
    slots = _normalize_slots_payload(data)
    for slot in slots:
        legacy = slot.get("state")
        if "is_processing" not in slot and type(legacy) is int and legacy in (0, 1):
            slot["is_processing"] = legacy == 1
        if type(slot.get("is_processing")) is not bool:
            return None
    return slots


def _decoded(slot: dict[str, Any]) -> int | None:
    nested = slot.get("next_token")
    for item in (nested if isinstance(nested, list) else [nested]) + [slot]:
        if isinstance(item, dict) and (value := _count(item.get("n_decoded"))) is not None:
            return value
    return None


@dataclass(frozen=True)
class Sample:
    model: str
    at: float
    tasks: tuple[tuple[int, int], ...]
    decoded: int | None
    processed: int | None


class LlamaCollector:
    """A single configured backend. Host stats belong only to loopback instances."""

    def __init__(self, url: str, host: HostReadings, stall_seconds: int) -> None:
        self.base = url.partition("?")[0].partition("#")[0].rstrip("/")
        self.host = host if urlsplit(self.base).hostname in {"127.0.0.1", "::1", "localhost"} else None
        self.stall_seconds = stall_seconds
        self.progress = InferenceProgress(stall_seconds)
        self.previous: Sample | None = None
        self.lock = asyncio.Lock()

    async def collect(self) -> list[Machine]:
        machine = Machine("This Mac" if self.host and sys.platform == "darwin" else
                          "This host" if self.host else "AI server", "llama.cpp", "offline")
        try:
            async with asyncio.timeout(BUDGET), self.lock:
                try:
                    async with httpx.AsyncClient(timeout=0.65, trust_env=False) as client:
                        await self._scrape(client, machine)
                finally:
                    if machine.status in {"offline", "changing"}:
                        self.previous = None
        except (TimeoutError, httpx.TimeoutException):
            machine.status = "timeout"
        except (httpx.HTTPError, ValueError, OSError, RecursionError):
            pass  # Offline or unreadable. Never return an upstream message.
        if self.host:
            _hardware(machine, await asyncio.to_thread(self.host.snapshot, wait=True))
        return [machine]

    async def _scrape(self, client: httpx.AsyncClient, machine: Machine) -> None:
        async def props() -> dict[str, Any]:
            doc = json.loads(await _read(client, self.base + "/props"))
            if not isinstance(doc, dict) or not isinstance(doc.get("model_path") or doc.get("model_alias"), str):
                raise ValueError("Missing model")
            return doc

        before = await props()
        path = llama_model_path(before)

        async def read_slots() -> tuple[bytes, float]:
            data = await _optional(client, self.base + "/slots")
            return data, time.monotonic()

        async def read_metrics() -> bytes:
            if before.get("endpoint_metrics") is False:
                return b""
            return await _optional(client, self.base + "/metrics")

        (slots_raw, now), metrics_raw = await asyncio.gather(read_slots(), read_metrics())
        if not path or llama_model_path(await props()) != path:
            self.previous = None
            machine.status = "changing"
            return
        defaults = before.get("default_generation_settings")
        machine.context = _count(defaults.get("n_ctx") if isinstance(defaults, dict) else None) or _count(before.get("n_ctx"))
        machine.model = _public_model(path)
        metrics = parse_prometheus_metrics(metrics_raw.decode(errors="replace"))

        def metric(name: str) -> float | None:
            return metrics.get("llamacpp:" + name, metrics.get("llamacpp_" + name))

        slots = _slots(slots_raw)
        active = [s for s in slots or [] if s["is_processing"]]
        machine.running = len(active) if slots else _count(metric("requests_processing"))
        machine.queued = _count(metric("requests_deferred"))
        machine.status = "idle" if machine.running == 0 and not machine.queued else "online"
        if machine.running != 0:
            machine.decode = number(metric("predicted_tokens_seconds"), 10**9)
            machine.prefill = number(metric("prompt_tokens_seconds"), 10**9)
        if all(value is None for value in (machine.running, machine.queued, machine.decode, machine.prefill)):
            machine.status = "unknown"
        # Request timings describe one slot. Never present one slot as a multi-slot rate.
        if len(active) == 1 and isinstance(timings := active[0].get("timings"), dict):
            if machine.decode is None:
                machine.decode = number(timings.get("predicted_per_second"), 10**9)
            if machine.prefill is None:
                machine.prefill = number(timings.get("prompt_per_second"), 10**9)
        self._observe(machine, path, active, now)

    def _observe(self, machine: Machine, path: str, active: list[dict[str, Any]], now: float) -> None:
        progress_slots = [
            dict(id=_count(s.get("id")), id_task=_count(s.get("id_task")), state="generating",
                 n_past=_count(s.get("n_past")), n_decoded=_decoded(s),
                 n_prompt_tokens_processed=_count(s.get("n_prompt_tokens_processed"))) for s in active
        ]
        previous, self.previous = self.previous, None
        if not active or any(s["id"] is None or s["id_task"] is None for s in progress_slots):
            self.progress.observe([], False, path, (None, None), now)
            return

        def total(key: str) -> int | None:
            counts = [s[key] for s in progress_slots]
            return sum(counts) if None not in counts else None

        tasks = tuple(sorted((s["id"], s["id_task"]) for s in progress_slots))
        sample = Sample(path, now, tasks, total("n_decoded"), total("n_prompt_tokens_processed"))
        if previous is None or now - previous.at > 10:
            self.progress = InferenceProgress(self.stall_seconds)
        if sample.decoded is None and sample.processed is None:
            return
        state = self.progress.observe(progress_slots, True, path, (None, None), now)
        if state and state.get("progress_state") == "stalled":
            machine.status = "stalled"
        # Without Prometheus, use only consecutive observations of the exact same work.
        self.previous = sample
        if previous and previous.model == path and previous.tasks == tasks and 0.25 <= now - previous.at <= 10:
            def rate(old: int | None, new: int | None) -> float | None:
                return (new - old) / (now - previous.at) if old is not None and new is not None and new >= old else None

            if machine.decode is None:
                machine.decode = rate(previous.decoded, sample.decoded)
            if machine.prefill is None:
                machine.prefill = rate(previous.processed, sample.processed)
