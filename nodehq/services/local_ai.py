from __future__ import annotations

import asyncio
import hashlib
import math
import re
import time
from collections import deque
from copy import deepcopy
from dataclasses import dataclass, replace
from itertools import count
from pathlib import Path, PurePath
from typing import Any, NamedTuple

import httpx

from nodehq.config import llm_endpoint
from nodehq.services.job_progress import InferenceProgress, progress
from nodehq.services.demo_models import DEMO_MODELS
from nodehq.services.telemetry import HostReadings, collect_host_telemetry, demo_hardware
from nodehq.services.token_store import TokenUsageStore

_PLACEHOLDER_MODEL_NAMES = {"Not connected", "Not configured", "No model loaded", "Unknown model", "llama-server model", ""}


# Polls and benchmark workers share a sequence, independent of the wall clock.
_measurements = count(1)


def measurement_order() -> int:
    return next(_measurements)


class ModelId(NamedTuple):
    backend: str
    identifier: str
    digest: str = ""


class SpeedtestResult(dict[str, Any]):
    """Only the mapping is public. Keep the raw identity and sequence out of JSON."""

    __slots__ = ("model_id", "order", "sample_stamps")

    def __init__(self, data: dict[str, Any], model_id: ModelId, order: int,
                 sample_stamps: dict[int, tuple[int, float]] | None = None) -> None:
        super().__init__(data)
        self.model_id = model_id
        self.order = order
        self.sample_stamps = sample_stamps or {}


_PERFORMANCE_FIELDS = ("gen_tps", "prompt_tps", "draft_accept_pct", "peak_tps")


@dataclass(frozen=True, slots=True)
class _Measurement:
    """One endpoint acquisition. Only its public readings go on the wire."""

    model: ModelId | None
    endpoint: str
    order: int
    measured_at: float
    gen_tps: float | None = None
    prompt_tps: float | None = None
    draft_accept_pct: float | None = None
    peak_tps: float | None = None
    draft_accepted: int | None = None
    draft_total: int | None = None
    prompt_tokens: int | None = None
    gen_tokens: int | None = None
    received_at: float | None = None
    generating: bool = False
    aggregates: frozenset[str] = frozenset()
    # All buckets from one benchmark share the completion's order. Each
    # bucket has its own acquisition order and chart speed, distinct from
    # the average published at completion.
    benchmark_order: int | None = None
    sample_tps: float | None = None

    def fields(self) -> tuple[str, ...]:
        return tuple(key for key in _PERFORMANCE_FIELDS if getattr(self, key) is not None)

    def supersedes(self, key: str, previous: _Measurement) -> bool:
        # Late samples can still be the fastest. Break equal peaks by order.
        if key == "peak_tps":
            assert self.peak_tps is not None and previous.peak_tps is not None
            return (self.peak_tps, self.order) > (previous.peak_tps, previous.order)
        return self.order > previous.order

    def point(self, ctx_used: int | None, mem_used_gb: float | None) -> dict[str, Any]:
        return {
            "ts": round(self.measured_at, 2),
            "gen_tps": self.sample_tps if self.benchmark_order is not None else self.gen_tps,
            "prompt_tps": self.prompt_tps,
            "draft_accept_pct": self.draft_accept_pct,
            "ctx_used": ctx_used,
            "gpu_pct": None,
            "mem_used_gb": mem_used_gb,
            **({"source": "speedtest"} if self.benchmark_order is not None else {}),
        }

# The dashboard aborts at 3 s. Reserve 750 ms for host readings and room for transit.
_POLL_BUDGET = 1.8

# Handles quoted label values containing spaces/braces, optional trailing timestamp,
# and rejects NaN/Inf/+Inf via _safe_float.
PROM_LINE_RE = re.compile(
    r'^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)'
    r'(?:\{(?P<labels>(?:[^}"\\]|"(?:[^"\\]|\\.)*")*)\})?'
    r'\s+(?P<value>\S+)(?:\s+\S+)?$'
)


def _safe_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def parse_prometheus_metrics(text: str) -> dict[str, float]:
    """Parse Prometheus exposition text into metric_name -> finite float.

    Safely handles quoted label values, trailing timestamps, comments, and NaN/Inf/+Inf.
    """
    metrics: dict[str, float] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = PROM_LINE_RE.match(line)
        if not match:
            continue
        val = _safe_float(match.group("value"))
        if val is not None:
            metrics[match.group("name")] = val
    return metrics


def _counter_rate(metrics: dict[str, float], tokens_keys: tuple[str, ...], sec_keys: tuple[str, ...]) -> float | None:
    toks = next((metrics[k] for k in tokens_keys if k in metrics), None)
    secs = next((metrics[k] for k in sec_keys if k in metrics), None)
    if toks is None or secs is None or secs <= 0 or toks < 0:
        return None
    return round(toks / secs, 1)


def extract_draft_acceptance(
    metrics: dict[str, float],
    slots_list: list[dict[str, Any]],
) -> tuple[float | None, int | None, int | None]:
    """Extract speculative draft-token acceptance rate from /metrics or /slots."""
    accepted_keys = (
        "llamacpp:draft_tokens_accepted",
        "llamacpp_draft_tokens_accepted",
        "llamacpp:speculative_draft_accepted",
        "llamacpp_speculative_draft_accepted",
        "llamacpp:n_draft_accepted",
    )
    total_keys = (
        "llamacpp:draft_tokens_total",
        "llamacpp_draft_tokens_total",
        "llamacpp:speculative_draft_total",
        "llamacpp_speculative_draft_total",
        "llamacpp:n_draft_total",
    )
    acc_val = next((metrics[k] for k in accepted_keys if k in metrics), None)
    tot_val = next((metrics[k] for k in total_keys if k in metrics), None)
    if acc_val is not None and tot_val is not None and tot_val > 0:
        pct = round(min(100.0, max(0.0, (acc_val / tot_val) * 100.0)), 1)
        return pct, int(acc_val), int(tot_val)

    rate_keys = (
        "llamacpp:draft_acceptance_rate",
        "llamacpp_draft_acceptance_rate",
        "llamacpp:speculative_acceptance_rate",
    )
    rate_val = next((metrics[k] for k in rate_keys if k in metrics), None)
    if rate_val is not None:
        pct = round(rate_val * 100.0 if rate_val <= 1.0 else rate_val, 1)
        return min(100.0, max(0.0, pct)), None, None

    return _slot_draft_acceptance(slots_list)


def draft_counts(slot: dict[str, Any]) -> tuple[int, int]:
    """Use a complete pair from one source. Zero accepted tokens is a reading."""
    timings = slot.get("timings") if isinstance(slot.get("timings"), dict) else {}
    for accepted, total in ((slot.get("n_accept"), slot.get("n_draft")),
                            (timings.get("draft_n_accepted"), timings.get("draft_n"))):
        acc, count = _safe_float(accepted), _safe_float(total)
        if acc is not None and count is not None and count > 0 and 0 <= acc <= count:
            return int(acc), int(count)
    return 0, 0


def _slot_draft_acceptance(slots_list: list[dict[str, Any]]) -> tuple[float | None, int | None, int | None]:
    slot_acc = 0
    slot_tot = 0
    for slot in slots_list:
        acc, tot = draft_counts(slot)
        slot_tot += tot
        slot_acc += acc
    if slot_tot > 0:
        pct = round(min(100.0, max(0.0, (slot_acc / slot_tot) * 100.0)), 1)
        return pct, slot_acc, slot_tot

    return None, None, None


def _decoded_tokens(slot: dict[str, Any]) -> int | None:
    # llama.cpp emits next_token as an array of objects or a single object.
    nested = slot.get("next_token")
    entries = nested if isinstance(nested, list) else [nested]
    for entry in [*entries, slot]:
        if isinstance(entry, dict):
            value = _safe_float(entry.get("n_decoded"))
            if value is not None and value >= 0:
                return int(value)
    return None


def _normalize_slots_payload(slots_raw: Any) -> list[dict[str, Any]]:
    """Support both plain list [...] and modern {'active': [...], 'idle': [...]} /slots shapes."""
    if isinstance(slots_raw, list):
        return [s for s in slots_raw if isinstance(s, dict)]
    if isinstance(slots_raw, dict):
        combined: list[dict[str, Any]] = []
        for s in slots_raw.get("active") or []:
            if isinstance(s, dict):
                copy = dict(s)
                copy.setdefault("is_processing", True)
                combined.append(copy)
        for s in slots_raw.get("idle") or []:
            if isinstance(s, dict):
                copy = dict(s)
                copy.setdefault("is_processing", False)
                combined.append(copy)
        return combined
    return []





def _ollama_manifest_name(digest: str) -> str | None:
    """Find the Ollama manifest whose model layer matches this blob digest; return 'name tag'."""
    root = Path.home() / ".ollama" / "models" / "manifests"
    if not root.is_dir():
        return None
    import json as _json
    try:
        for mf in root.rglob("*"):
            if not mf.is_file():
                continue
            try:
                data = _json.loads(mf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for layer in data.get("layers") or []:
                if str(layer.get("digest", "")).replace("sha256:", "") == digest and layer.get("mediaType", "").endswith("model"):
                    rel = mf.relative_to(root).parts
                    if len(rel) >= 2:
                        return f"{rel[-2]} {rel[-1]}".strip()
    except OSError:
        return None
    return None


def llama_model_path(props: dict[str, Any]) -> str:
    return str(props.get("model_path") or props.get("model_alias") or "").replace("\\", "/")


def friendly_model_name(model_path: str, props: dict[str, Any] | None = None) -> str:
    """Human-friendly model display name; never returns a raw sha256-<digest> blob name."""
    import os
    name = PurePath(model_path.replace(chr(92), "/")).name or "llama-server model"
    if not name.lower().startswith("sha256-") and not name.lower().startswith("sha256:"):
        return name
    digest = name.split("-", 1)[1] if "-" in name else name.split(":", 1)[1]
    digest = digest.lower()
    alias = os.environ.get("LLAMA_MODEL_ALIAS", "").strip()
    base = alias or _ollama_manifest_name(digest) or "Local model"
    props = props or {}
    draft = str(props.get("model_draft") or props.get("draft_model") or "")
    speculative = props.get("speculative") or props.get("has_draft")
    if draft or speculative:
        return base + " + draft model"
    return base


class LocalAITelemetryService:
    """Fetches live llama.cpp with speculative decoding telemetry or generates clearly labeled Demo telemetry."""

    def __init__(
        self,
        base_url: str,
        history_size: int = 40,
        token_store: TokenUsageStore | None = None,
        cloud_input_usd_per_1m: float = 3.0,
        cloud_output_usd_per_1m: float = 15.0,
        host_readings: HostReadings | None = None,
        job_stall_seconds: int = 600,
    ) -> None:
        self.host_readings = host_readings
        self.endpoint = llm_endpoint(base_url)
        self.base_url = base_url.partition("?")[0].partition("#")[0].rstrip("/")
        # Identify this backend across restarts without persisting its private URL path.
        self._counter_source = hashlib.sha256(self.base_url.encode()).hexdigest()
        self.token_store = token_store
        # Query-string demo requests can share this service with a live host.
        self._progress = InferenceProgress(job_stall_seconds)
        self._latest_live_snapshot = None
        self._demo_store = TokenUsageStore(":memory:")
        self.cloud_input_usd_per_1m = cloud_input_usd_per_1m
        self.cloud_output_usd_per_1m = cloud_output_usd_per_1m
        self._live_history: deque[tuple[int, dict[str, Any]]] = deque(maxlen=history_size)
        self._demo_history: deque[dict[str, Any]] = deque(maxlen=history_size)
        self._demo_model_id = None
        self._last_demo_usage: float | None = None
        self._readings: dict[str, _Measurement] = {}
        self._measured_model: ModelId | None = None
        self._model_order = 0
        self._model_boundary = 0
        self._latest_run_start = 0
        self._latest_benchmark = 0
        self._counter_orders: dict[str, int] = {}

    def _ensure_demo_history(self, now: float, model: dict[str, Any]) -> None:
        if self._demo_model_id == model["id"]:
            return
        self._demo_history.clear()
        for i in range(28, 0, -1):
            ts = now - i * 1.5
            point = self._simulate_point(ts, model, demo_hardware(ts))
            self._demo_history.append(point)
        self._demo_model_id = model["id"]

    def _simulate_point(
        self, ts: float, model: dict[str, Any], hardware: dict[str, Any],
    ) -> dict[str, Any]:
        gen_tps = round(model["est_tps"] + 1.8 * math.sin(ts / 3.2) + 0.7 * math.cos(ts / 1.7), 1)
        prompt_tps = round(482.0 + 26.0 * math.sin(ts / 5.1) + 11.0 * math.cos(ts / 2.3), 1)
        ctx_used = int(11840 + 1850 * (0.5 + 0.5 * math.sin(ts / 9.0)))
        draft_accept_pct = round(79.4 + 2.6 * math.sin(ts / 4.3), 1) if "Draft" in model["quant"] else None
        return {
            "ts": round(ts, 2),
            "gen_tps": gen_tps,
            "prompt_tps": prompt_tps,
            "ctx_used": ctx_used,
            "gpu_pct": hardware["gpu_load_pct"],
            "mem_used_gb": hardware["unified_mem_used_gb"],
            "draft_accept_pct": draft_accept_pct,
        }

    def token_summary(
        self, mode: str, now: float, *, demo_delta: tuple[int, int] | None = None,
    ) -> dict[str, Any]:
        store = self._demo_store if mode == "demo" else self.token_store
        if store is None:
            return {
                "mode": mode,
                "telemetry_label": "Live",
                "window_hours": 24,
                "prompt_tokens_24h": 0,
                "gen_tokens_24h": 0,
                "total_tokens_24h": 0,
                "cloud_saved_usd_24h": 0.0,
                "input_usd_per_1m": self.cloud_input_usd_per_1m,
                "output_usd_per_1m": self.cloud_output_usd_per_1m,
                "samples_24h": 0,
            }
        return store.get_24h_summary(
            mode=mode,
            simulate=mode == "demo",
            demo_delta=demo_delta,
            input_usd_per_1m=3.0 if mode == "demo" else self.cloud_input_usd_per_1m,
            output_usd_per_1m=15.0 if mode == "demo" else self.cloud_output_usd_per_1m,
            now=now,
        )

    def get_demo_snapshot(self, now: float | None = None, model: dict[str, Any] | None = None,
                          *, record_usage: bool = True) -> dict[str, Any]:
        t = now if now is not None else time.time()
        model = model or DEMO_MODELS[0]
        self._ensure_demo_history(t, model)
        hardware = demo_hardware(t)
        point = self._simulate_point(t, model, hardware)
        delta = None
        if not self._demo_history or (t - self._demo_history[-1]["ts"]) >= 0.8:
            self._demo_history.append(point)
        # Viewer chart refreshes must not advance the writer's sampling clock.
        if record_usage and (self._last_demo_usage is None or t - self._last_demo_usage >= 0.8):
            delta = (180, round(point["gen_tps"] * 1.5))
            self._last_demo_usage = t

        ctx_total = model["ctx_total"]
        ctx_used = point["ctx_used"]
        ctx_pct = round((ctx_used / ctx_total) * 100.0, 1)

        draft_total = 1600 if point["draft_accept_pct"] is not None else None
        draft_accepted = round(draft_total * point["draft_accept_pct"] / 100) if draft_total else None

        slots = [
            {
                "id": 0,
                "state": "generating",
                "task": "PR delta review · streaming (Demo)",
                "n_ctx": ctx_total,
                "tokens_used": ctx_used,
                "gen_tps": point["gen_tps"],
                "draft_accept_pct": point["draft_accept_pct"],
            },
            {
                "id": 1,
                "state": "idle",
                "task": "Warm KV cache ready",
                "n_ctx": ctx_total,
                "tokens_used": 2048,
                "gen_tps": 0.0,
                "draft_accept_pct": None,
            },
        ]

        activity = progress(t, t, self._progress.threshold)
        slots[0].update(activity)
        return {
            **activity,
            "mode": "demo",
            "telemetry_label": "Demo",
            "reachable": True,
            "status": "ok",
            "server_url": "demo.invalid:8080",
            "updated_at": round(t, 2),
            "model": {
                "name": model["name"],
                "accelerator": "Demo inference engine",
                "quant": model["quant"],
                "ctx_total": ctx_total,
                "ctx_used": ctx_used,
                "ctx_pct": ctx_pct,
            },
            "performance": {
                "gen_tps": point["gen_tps"],
                "prompt_tps": point["prompt_tps"],
                "baseline_tps": 20.0,
                "speedup_x": round(point["gen_tps"] / 20.0, 2),
                "ttft_ms": round(118.0 + 14.0 * abs(math.cos(t / 3.7)), 1),
                "draft_accept_pct": point["draft_accept_pct"],
                "draft_accepted": draft_accepted,
                "draft_total": draft_total,
            },
            "token_usage_24h": self.token_summary("demo", t, demo_delta=delta) if record_usage else {},
            "slots": {
                "active": 1,
                "total": 2,
                "queued": 0,
                "items": slots,
            },
            "hardware": hardware,
            "history": list(self._demo_history),
        }

    def _hardware(self) -> dict[str, Any]:
        return self.host_readings.snapshot(wait=True) if self.host_readings else collect_host_telemetry()

    def build_live_snapshot(
        self,
        health: dict[str, Any] | None,
        props: dict[str, Any] | None,
        slots_raw: Any,
        metrics_text: str | None,
        host_telemetry: dict[str, Any] | None = None,
        now: float | None = None,
        *,
        metrics_started_at: float | None = None,
        record_usage: bool = True,
        poll_order: int | None = None,
        model_order: int | None = None,
        slot_order: int | None = None,
        slots_started_at: float | None = None,
    ) -> dict[str, Any]:
        if poll_order is None:
            poll_order = measurement_order()
        t = now if now is not None else time.time()
        metrics = parse_prometheus_metrics(metrics_text or "")
        hw = host_telemetry if host_telemetry is not None else self._hardware()

        def metric(name: str) -> float | None:
            return metrics.get(f"llamacpp:{name}", metrics.get(f"llamacpp_{name}"))

        def throughput(kind: str) -> tuple[float | None, bool]:
            """Return the rate and whether it came from a gauge."""
            gauge = metric(f"{kind}_tokens_seconds")
            if gauge is not None:
                return round(gauge, 1), True
            return _counter_rate(
                metrics,
                (f"llamacpp:{kind}_tokens_total", f"llamacpp_{kind}_tokens_total"),
                (f"llamacpp:{kind}_tokens_seconds_total", f"llamacpp_{kind}_tokens_seconds_total"),
            ), False

        gen_tps, has_gen_gauge = throughput("predicted")
        prompt_tps, has_prompt_gauge = throughput("prompt")

        def counter(name: str) -> int | None:
            value = metric(name)
            return int(value) if value is not None and value >= 0 else None

        props = props or {}
        default_gen = props.get("default_generation_settings") or {}
        ctx_total = default_gen.get("n_ctx") or props.get("n_ctx")
        model_path = llama_model_path(props) or "llama-server model"
        model_name = friendly_model_name(model_path, props)
        model_id = None if model_name.strip() in _PLACEHOLDER_MODEL_NAMES else ModelId("llama.cpp", model_path)
        slots_list = _normalize_slots_payload(slots_raw)
        # Only /metrics totals are cumulative. Slot timings describe a request.
        metrics_pct, metrics_accepted, metrics_total = extract_draft_acceptance(metrics, [])
        aggregates = set()
        if gen_tps is not None and not has_gen_gauge:
            aggregates.add("gen_tps")
        if prompt_tps is not None and not has_prompt_gauge:
            aggregates.add("prompt_tps")
        if metrics_total is not None:
            aggregates.add("draft_accept_pct")
        slot_pct, slot_accepted, slot_total = (None, None, None)
        if metrics_pct is None:
            slot_pct, slot_accepted, slot_total = _slot_draft_acceptance(slots_list)
        draft_accept_pct = metrics_pct if metrics_pct is not None else slot_pct

        normalized_slots: list[dict[str, Any]] = []
        slot_states_measured = True
        active_slots = 0
        ctx_used = None
        for idx, slot in enumerate(slots_list):
            is_processing = slot.get("is_processing")
            if not isinstance(is_processing, bool):
                is_processing = slot["state"] == 1 if slot.get("state") in (0, 1) else None
            if is_processing is None:
                slot_states_measured = False
                state, description = "unknown", "Slot state unavailable"
            elif is_processing:
                active_slots += 1
                state, description = "generating", "Active inference"
            else:
                state, description = "idle", "Idle slot"
            n_ctx_slot = slot.get("n_ctx") or ctx_total
            past = _safe_float(slot.get("n_past"))
            n_past = int(past) if past is not None and past >= 0 else None
            decoded = _decoded_tokens(slot)
            processed = _safe_float(slot.get("n_prompt_tokens_processed"))
            used = n_past if n_past is not None else decoded
            if used is not None:
                ctx_used = max(ctx_used or 0, used)
            task_id = slot.get("id_task")

            timings = slot.get("timings") if isinstance(slot.get("timings"), dict) else {}
            s_acc, s_tot = draft_counts(slot)
            slot_draft_pct = round((s_acc / s_tot) * 100.0, 1) if s_tot > 0 else draft_accept_pct

            normalized_slots.append(
                {
                    "id": int(slot.get("id", idx)),
                    "id_task": task_id if type(task_id) is int and task_id >= 0 else None,
                    "state": state,
                    "task": description,
                    "n_ctx": n_ctx_slot,
                    "tokens_used": used,
                    "n_past": n_past,
                    "n_decoded": decoded,
                    "n_prompt_tokens_processed": int(processed) if processed is not None and processed >= 0 else None,
                    "gen_tps": _safe_float(timings.get("predicted_per_second")) if is_processing else None,
                    "draft_accept_pct": slot_draft_pct if is_processing else None,
                }
            )

        slots_measured = isinstance(slots_raw, list) or (
            isinstance(slots_raw, dict) and any(isinstance(slots_raw.get(k), list) for k in ("active", "idle"))
        )
        total_slots = len(normalized_slots) if slots_measured else props.get("total_slots")
        if not slots_measured or not slot_states_measured:
            active_slots = metric("requests_processing")
        ctx_pct = round(ctx_used / ctx_total * 100.0, 1) if ctx_used is not None and ctx_total else None
        queued = metric("requests_deferred")
        status_str = str((health or {}).get("status", "ok"))
        generating = (active_slots is not None and active_slots > 0) or any(
            s.get("state") == "generating" for s in normalized_slots
        )
        measurements = []
        if slot_pct is not None:
            measurements.append(_Measurement(
                model_id, "/slots", slot_order or poll_order, slots_started_at if slots_started_at is not None else t,
                generating=generating, draft_accept_pct=slot_pct, draft_accepted=slot_accepted, draft_total=slot_total,
            ))
        metrics_sample = _Measurement(
            model_id, "/metrics", poll_order, metrics_started_at if metrics_started_at is not None else t,
            received_at=t, generating=generating, aggregates=frozenset(aggregates),
            gen_tps=gen_tps, prompt_tps=prompt_tps, peak_tps=gen_tps if generating and has_gen_gauge else None,
            draft_accept_pct=metrics_pct, draft_accepted=metrics_accepted, draft_total=metrics_total,
            prompt_tokens=counter("prompt_tokens_total"), gen_tokens=counter("tokens_predicted_total") if metric("tokens_predicted_total") is not None else counter("predicted_tokens_total"),
        )
        measurements.append(metrics_sample)
        snapshot = {
            "mode": "live",
            "telemetry_label": "Live",
            "reachable": True,
            "status": status_str,
            "server_url": self.endpoint,
            "updated_at": round(t, 2),
            "model": {
                "name": model_name,
                "accelerator": "llama.cpp with speculative decoding" if draft_accept_pct is not None else "llama.cpp server",
                "quant": "Live endpoint",
                "ctx_total": ctx_total,
                "ctx_used": ctx_used,
                "ctx_pct": ctx_pct,
            },
            "performance": {
                "baseline_tps": None,
                "speedup_x": None,
                "ttft_ms": None,
            },
            "slots": {
                "active": active_slots,
                "total": total_slots,
                "queued": queued,
                "items": normalized_slots,
            },
            "hardware": hw,
        }
        # Activity needs monotonic observations. Measurements are ordered
        # independently per endpoint and can still fill missing fields.
        activity = self._progress.observe(
            normalized_slots, generating if active_slots is not None or generating else None,
            model_path if model_id else None,
            (metrics_sample.prompt_tokens, metrics_sample.gen_tokens), t,
            started_at=slots_started_at if slots_started_at is not None else metrics_started_at,
        )
        if (activity is None and self._latest_live_snapshot is not None
                and model_id is None and not any(s.fields() for s in measurements)):
            # No attributable measurements. Do not regress active slot counts
            # or publish an older context point after a stalled response.
            return deepcopy(self._latest_live_snapshot)
        if record_usage:
            self._record_tokens(metrics_sample)
        snapshot.update(activity or {})
        snapshot["token_usage_24h"] = self.token_summary("live", t)
        result = self._finish_live_snapshot(snapshot, measurements, model_order or poll_order)
        if activity is not None:
            self._latest_live_snapshot = deepcopy(result)
        return result

    async def _poll(self, http: httpx.AsyncClient, path: str, deadline: float | None) -> httpx.Response:
        if deadline is not None and asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError
        async with asyncio.timeout_at(deadline):
            return await http.get(self.base_url + path)

    async def _ollama_snapshot(self, http: httpx.AsyncClient, deadline: float | None = None) -> dict[str, Any] | None:
        """Fallback for Ollama endpoints, which have no llama.cpp /health or /metrics."""
        try:
            r = await self._poll(http, "/api/tags", deadline)
            if r.status_code != 200:
                return None
            if not isinstance(r.json().get("models"), list):
                return None
        except Exception:
            return None
        poll_order = measurement_order()
        started_at = time.time()
        running: list[dict[str, Any]] | None = None
        try:
            r = await self._poll(http, "/api/ps", deadline)
            if r.status_code == 200:
                models = r.json().get("models")
                if isinstance(models, list):
                    running = [m for m in models if isinstance(m, dict)]
        except Exception:
            pass
        current = running[0] if running else {}
        details = current.get("details") if isinstance(current.get("details"), dict) else {}
        name = str(current.get("name") or current.get("model") or ("No model loaded" if running == [] else "Unknown model"))
        t = time.time()
        hw = await asyncio.to_thread(self._hardware)
        items = [
            {
                "id": i,
                "state": "loaded",
                "task": str(m.get("name") or "Loaded model"),
                "n_ctx": m.get("context_length"),
                "tokens_used": None,
                "gen_tps": None,
                "draft_accept_pct": None,
            }
            for i, m in enumerate(running or [])
        ]
        snapshot = {
            "mode": "live",
            "telemetry_label": "Live",
            "reachable": True,
            "status": "ok",
            "backend": "ollama",
            "server_url": self.endpoint,
            "updated_at": round(t, 2),
            "model": {
                "name": name,
                "accelerator": "Ollama",
                "quant": str(details.get("quantization_level") or "Live endpoint"),
                "ctx_total": current.get("context_length"),
                "ctx_used": None,
                "ctx_pct": None,
            },
            "performance": {
                "baseline_tps": None,
                "speedup_x": None,
                "ttft_ms": None,
                "note": "Ollama reports speed per request; run the throughput test to measure tok/s.",
            },
            "token_usage_24h": self.token_summary("live", t),
            "slots": {"active": None, "total": len(running) if running is not None else None, "queued": None, "items": items},
            "hardware": hw,
        }
        model_id = None if name.strip() in _PLACEHOLDER_MODEL_NAMES else ModelId(
            "ollama", name, str(current.get("digest") or ""),
        )
        return self._finish_live_snapshot(snapshot, [_Measurement(model_id, "/api/ps", poll_order, started_at)], poll_order)

    def not_configured_snapshot(self) -> dict[str, Any]:
        t = time.time()
        return {
            "mode": "live",
            "telemetry_label": "Live",
            "configured": False,
            "reachable": False,
            "status": "not_configured",
            "server_url": "",
            "updated_at": round(t, 2),
            "error": "No local AI endpoint configured. Set LOCAL_LLM_URL in .env to enable this panel.",
            "model": {"name": "Not configured", "accelerator": "", "quant": "", "ctx_total": None, "ctx_used": None, "ctx_pct": None},
            "performance": {"gen_tps": None, "prompt_tps": None, "baseline_tps": None, "speedup_x": None, "ttft_ms": None, "draft_accept_pct": None, "draft_accepted": None, "draft_total": None},
            "token_usage_24h": self.token_summary("live", t),
            "slots": {"active": None, "total": None, "queued": None, "items": []},
            "hardware": {},
            "history": [],
        }

    async def get_snapshot(
        self, demo: bool = False, client: httpx.AsyncClient | None = None, *, demo_model: dict[str, Any] | None = None,
        record_usage: bool = True,
    ) -> dict[str, Any]:
        if demo:
            return self.get_demo_snapshot(model=demo_model, record_usage=record_usage)
        if not self.base_url:
            return await asyncio.to_thread(self.not_configured_snapshot)

        deadline = asyncio.get_running_loop().time() + _POLL_BUDGET
        close_client = client is None
        http = client or httpx.AsyncClient(timeout=1.5)
        try:
            health_res = await self._poll(http, "/health", deadline)
            health_res.raise_for_status()
            health_data = health_res.json()

            async def read_props() -> dict[str, Any]:
                try:
                    response = await self._poll(http, "/props", deadline)
                    props = response.json() if response.status_code == 200 else None
                    if isinstance(props, dict):
                        return props
                except (httpx.HTTPError, OSError, ValueError):
                    pass
                return {}

            slots_data = None
            metrics_text = None
            model_order = measurement_order()
            props_data = await read_props()
            slot_order = measurement_order()
            slots_started_at = time.time()
            try:
                r = await self._poll(http, "/slots", deadline)
                if r.status_code == 200:
                    slots_data = r.json()
            except Exception:
                pass

            # Order the scrapes themselves, after preliminary probes and before
            # either the metrics response or the host lookup can be delayed.
            poll_order = measurement_order()
            metrics_started_at = time.time()
            try:
                r = await self._poll(http, "/metrics", deadline)
                if r.status_code == 200:
                    metrics_text = r.text
            except Exception:
                pass

            metrics_finished_at = time.time()
            # Neither measurement endpoint identifies the loaded model. Discard
            # a mixed scrape if the server changed while the requests ran.
            if props_data and (metrics_text or slots_data):
                confirmed = await read_props()
                if llama_model_path(confirmed) != llama_model_path(props_data):
                    props_data, slots_data, metrics_text = {}, None, None
            return self.build_live_snapshot(health_data, props_data, slots_data, metrics_text,
                                            host_telemetry=await asyncio.to_thread(self._hardware),
                                            now=metrics_finished_at, metrics_started_at=metrics_started_at,
                                            record_usage=record_usage,
                                            poll_order=poll_order, model_order=model_order,
                                            slot_order=slot_order, slots_started_at=slots_started_at)
        except Exception as exc:
            ollama = await self._ollama_snapshot(http, deadline)
            if ollama is not None:
                return ollama
            hw = await asyncio.to_thread(self._hardware)
            t = time.time()
            return {
                "mode": "live",
                "telemetry_label": "Live",
                "reachable": False,
                "status": "unreachable",
                "server_url": self.endpoint,
                "updated_at": round(t, 2),
                "error": f"Waiting for the AI endpoint at {self.endpoint} ({type(exc).__name__})",
                "model": {
                    "name": "Not connected",
                    "accelerator": "",
                    "quant": "Offline",
                    "ctx_total": None,
                    "ctx_used": None,
                    "ctx_pct": None,
                },
                "performance": {
                    "gen_tps": None,
                    "prompt_tps": None,
                    "baseline_tps": None,
                    "speedup_x": None,
                    "ttft_ms": None,
                    "draft_accept_pct": None,
                    "draft_accepted": None,
                    "draft_total": None,
                },
                "token_usage_24h": self.token_summary("live", t),
                "slots": {"active": None, "total": None, "queued": None, "items": []},
                "hardware": hw,
                "history": self._history(),
            }
        finally:
            if close_client:
                await http.aclose()

    def _select_model(self, model_id: ModelId | None, order: int) -> bool:
        # An older observation may fill gaps for the current model, but never
        # cross an intervening switch (including A -> B -> A or an unload).
        if order <= self._model_order:
            return order > self._model_boundary and model_id == self._measured_model
        if model_id != self._measured_model:
            self._model_boundary = self._model_order
            self._readings.clear()
            self._latest_run_start = self._latest_benchmark = 0
            if model_id is not None:
                self._live_history.clear()
            self._measured_model = model_id
        self._model_order = order
        return True

    def _history(self) -> list[dict[str, Any]]:
        return [point for _, point in self._live_history]

    def _add_history(self, sample: _Measurement, ctx_used: int | None, mem_used_gb: float | None, gpu: float | None) -> None:
        # Worker delivery can lag behind several polls. Keep the bounded chart
        # in measurement order even when every wall-clock timestamp is equal.
        entry = (sample.order, {**sample.point(ctx_used, mem_used_gb), "gpu_pct": gpu})
        if not self._live_history or self._live_history[-1][0] <= sample.order:
            self._live_history.append(entry)
        else:
            self._live_history = deque(sorted([*self._live_history, entry], key=lambda item: item[0]),
                                       maxlen=self._live_history.maxlen)

    def _record_tokens(self, sample: _Measurement) -> None:
        if self.token_store is None:
            return
        if sample.endpoint == "/api/generate":
            self.token_store.record_benchmark(
                "live", sample.prompt_tokens or 0, sample.gen_tokens or 0,
                ts=sample.measured_at, cumulative_source=None,
            )
        # llama.cpp already includes completion tokens in the server totals.
        if sample.endpoint != "/metrics":
            return

        # Use the exact request order where available. SQLite compares the
        # request intervals across workers that do not share this sequence.
        def ordered(key: str, value: int | None) -> int | None:
            if value is None or sample.order <= self._counter_orders.get(key, 0):
                return None
            self._counter_orders[key] = sample.order
            return value

        self.token_store.record_cumulative(
            "live", ordered("prompt", sample.prompt_tokens), ordered("gen", sample.gen_tokens),
            ts=sample.received_at, source=self._counter_source, started_at=sample.measured_at,
        )

    def _record_measurements(
        self, measurements: list[_Measurement], model_order: int, *,
        ctx_used: int | None = None, mem_used_gb: float | None = None, gpu: float | None = None,
    ) -> bool:
        model = measurements[0].model
        if not self._select_model(model, model_order):
            return False

        # A run starts at its first actual reading. Another poll can start a
        # newer run between /slots and /metrics. Never promote its predecessor's
        # slot to the later request, or let an empty poll age the last run.
        observed = [s for s in measurements if s.fields() or s.sample_tps is not None]
        if observed and model is not None:
            benchmark = observed[0].benchmark_order
            self._latest_run_start = max(self._latest_run_start, benchmark or observed[0].order)
            if benchmark is not None:
                self._latest_benchmark = max(self._latest_benchmark, benchmark)

        # Preserve a raw blank chart point for an idle poll, never its fallback.
        for sample in observed or measurements[-1:]:
            changed = False
            if model is not None:
                for key in sample.fields():
                    old = self._readings.get(key)
                    if old is None or sample.supersedes(key, old):
                        self._readings[key] = sample
                        changed = True
            newer = not self._live_history or sample.order > self._live_history[-1][0]
            if changed or sample.benchmark_order is not None or newer:
                self._add_history(sample, ctx_used, mem_used_gb, gpu)
        return True

    def _source(self, key: str, sample: _Measurement) -> str:
        if sample.benchmark_order is not None:
            return "speedtest" if sample.benchmark_order == self._latest_benchmark else "cached"
        if not sample.generating or key in sample.aggregates or sample.order < self._latest_run_start:
            return "cached"
        if key == "peak_tps" and sample is not self._readings.get("gen_tps"):
            return "cached"
        return "last_run"

    def _finish_live_snapshot(
        self, snap: dict[str, Any], measurements: list[_Measurement], model_order: int,
    ) -> dict[str, Any]:
        current = self._record_measurements(
            measurements, model_order, ctx_used=snap["model"]["ctx_used"],
            mem_used_gb=snap["hardware"].get("unified_mem_used_gb"), gpu=snap["hardware"].get("gpu_load_pct"),
        )
        snap["history"] = self._history() if current else []
        # Busy responses show exactly what their requests measured. Only an
        # identified idle response can fill gaps or use a newer cached field.
        raw = {key: sample for sample in measurements for key in sample.fields() if key != "peak_tps"}
        last = measurements[-1]
        idle = current and last.model is not None and not last.generating
        displayed = self._readings if idle else raw
        perf = snap["performance"]
        perf.update(gen_tps=None, prompt_tps=None, draft_accept_pct=None, draft_accepted=None, draft_total=None)
        filled = []
        sources = {}
        times = {}
        for key, sample in displayed.items():
            perf[key] = getattr(sample, key)
            if sample is raw.get(key):
                if key == "draft_accept_pct":
                    perf.update(draft_accepted=sample.draft_accepted, draft_total=sample.draft_total)
                if key not in sample.aggregates:
                    continue
                sources[key] = "aggregate"
            else:
                if key != "peak_tps":
                    filled.append(key)
                sources[key] = self._source(key, sample)
            times[key] = round(sample.measured_at, 2)
        if filled:
            perf["metrics_filled"] = filled
        if sources:
            perf["metrics_sources"] = sources
            perf["metrics_measured_at"] = times
            labels = set(sources.values())
            perf["metrics_source"] = labels.pop() if len(labels) == 1 else "mixed"
            if idle and len({round(item.measured_at, 2) for item in displayed.values()}) == 1:
                perf["measured_at"] = next(iter(times.values()))
        return snap

    async def active_model_name(self) -> str | None:
        """Probe the current model without changing the measurement cache."""
        if not self.base_url:
            return None
        try:
            async with httpx.AsyncClient(timeout=1.5) as http:
                try:
                    r = await self._poll(http, "/props", None)
                    if r.status_code == 200 and isinstance(r.json(), dict):
                        props = r.json()
                        path = llama_model_path(props)
                        if path:
                            return friendly_model_name(path, props)
                except Exception:
                    pass
                try:
                    r = await http.get(f"{self.base_url}/api/ps")
                    if r.status_code == 200:
                        running = [m for m in (r.json().get("models") or []) if isinstance(m, dict)]
                        if running:
                            name = str(running[0].get("name") or running[0].get("model") or "")
                            if name:
                                return name
                except Exception:
                    pass
        except Exception:
            return None
        return None

    def record_speedtest(self, result: dict[str, Any], now: float | None = None) -> None:
        """Push real measured live speed-test samples into live history and the 24h token store."""
        t = now if now is not None else result.get("completed_at")
        if t is None:
            t = time.time()
        if isinstance(result, SpeedtestResult):
            model_id, order = result.model_id, result.order
            stamps = result.sample_stamps
        else:
            # Direct callers supply the actual model identifier.
            identifier = str(result.get("model") or "").replace("\\", "/")
            model_id = ModelId(result.get("backend", "llama.cpp"), identifier, str(result.get("digest") or ""))
            order = measurement_order()
            stamps = {}
        identified = model_id.identifier.strip() not in _PLACEHOLDER_MODEL_NAMES
        samples = result.get("samples") or []
        summary = _Measurement(
            model_id if identified else None,
            "/api/generate" if model_id.backend == "ollama" else "/completion", order, t,
            benchmark_order=order, sample_tps=None if samples else result.get("avg_tps"),
            gen_tps=result.get("avg_tps"), prompt_tps=result.get("prompt_tps"),
            draft_accept_pct=result.get("draft_accept_pct"), peak_tps=None if stamps else result.get("peak_tps"),
            prompt_tokens=result.get("prompt_tokens"), gen_tokens=result.get("tokens_generated"),
        )
        self._record_tokens(summary)
        if not identified and isinstance(result, SpeedtestResult):
            # An ambiguous stream cannot identify a switch or contribute to a model's history.
            return
        # The average and final timings belong to the completion. Plot each
        # reported speed at its own event, even when the clock is tied.
        measurements = []
        for point in samples:
            seq, ts = stamps.get(point.get("sec"), (order, t))
            speed = point.get("tps")
            if seq == order:
                measurements.append(replace(summary, sample_tps=speed, peak_tps=speed if stamps else summary.peak_tps))
            else:
                measurements.append(_Measurement(summary.model, summary.endpoint, seq, ts,
                                                 benchmark_order=order, sample_tps=speed, peak_tps=speed))
        if not measurements or measurements[-1].order != order:
            measurements.append(summary)
        self._record_measurements(measurements, order)
