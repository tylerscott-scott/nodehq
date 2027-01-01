"""Explicit response fields for viewer reads. Never edit shared admin snapshots."""

from typing import Any


def _fields(data: dict[str, Any], *keys: str) -> dict[str, Any]:
    """Only carry scalar leaves. Nested structures need their own projection."""
    return {key: data[key] for key in keys if key in data and
            (data[key] is None or isinstance(data[key], (str, int, float)))}


def _hardware(data: dict[str, Any]) -> dict[str, Any]:
    hardware = _fields(
        data, "source", "host", "chip", "instance_id", "generation", "observed_at", "fresh_ms",
        "pending", "unavailable", "unified_mem_used_gb", "unified_mem_total_gb", "unified_mem_pct",
        "memory_pressure_level", "memory_pressure_free_pct", "swap_used_gb", "swap_total_gb",
        "swap_percent", "thermal_state", "cpu_temp_c", "system_temp_c", "gpu_temp_c", "cpu_load_pct",
        "gpu_load_pct", "gpu_status", "gpu_memory_type", "vram_used_mb", "vram_total_mb",
        "ane_status", "metal_active", "smart_status",
    )
    if "smart_warnings" in data:
        hardware["smart_warnings"] = [w for w in data["smart_warnings"] if isinstance(w, str)]
    return hardware


def ai_snapshot(snap: dict[str, Any]) -> dict[str, Any]:
    """Build a separate monitoring response without mutating cached admin readings."""
    slots = snap["slots"]
    perf = snap["performance"]
    rates = ("gen_tps", "prompt_tps", "draft_accept_pct", "peak_tps")
    performance = _fields(perf, *rates, "baseline_tps", "speedup_x", "ttft_ms",
                          "metrics_source", "measured_at", "note")
    for key in ("metrics_sources", "metrics_measured_at"):
        if key in perf:
            performance[key] = _fields(perf[key], *rates)
    if "metrics_filled" in perf:
        performance["metrics_filled"] = [key for key in perf["metrics_filled"] if key in rates]
    return {
        **_fields(snap, "mode", "telemetry_label", "reachable", "status", "backend", "server_url",
                  "updated_at", "error", "progress_state", "last_progress_at", "idle_seconds"),
        "hardware": _hardware(snap.get("hardware", {})),
        "model": _fields(snap["model"], "name", "accelerator", "quant", "ctx_pct"),
        "performance": performance,
        "slots": {
            **_fields(slots, "active", "total", "queued"),
            "items": [_fields(slot, "id", "state", "task", "gen_tps", "draft_accept_pct")
                      for slot in slots["items"]],
        },
        "history": [_fields(point, "ts", "gen_tps", "prompt_tps", "draft_accept_pct", "gpu_pct",
                            "mem_used_gb", "source") for point in snap["history"]],
    }


def models(block: dict[str, Any]) -> dict[str, Any]:
    return {
        **_fields(block, "active_model_id"),
        "switch_supported": False,
        "models": [_fields(model, "id", "name", "label", "quant", "est_tps")
                   for model in block["models"]],
    }


def _helper(sample: dict[str, Any]) -> dict[str, Any]:
    result = _hardware(sample)
    result.update(_fields(sample, "series", "state", "timestamp", "cpu_pct", "gpu_pct", "net_rx_bps", "net_tx_bps"))
    for key in ("disk", "ram"):
        if key in sample:
            result[key] = _fields(sample[key], "used", "total") if sample[key] else None
    return result


def helpers(samples: dict[str, Any]) -> dict[str, Any]:
    return {device: _helper(sample) for device, sample in samples.items()}


def _numbers(series: list[Any]) -> list[float | None]:
    return [v if type(v) in (int, float) else None for v in series]


def _device(device: dict[str, Any]) -> dict[str, Any]:
    result = _fields(
        device, "id", "name", "hostname", "ip", "tailscale_ip", "role", "os", "image", "tier", "group",
        "status", "status_label", "is_self", "footer", "last_seen", "key_expiry", "key_expiry_warning",
        "key_expires_in_days", "key_expired", "latency_ms", "latency_updated_at", "mac_address",
        "wifi_rssi_dbm", "cpu_pct", "ram_used_gb", "ram_total_gb", "gpu_pct", "disk_percent",
        "net_rx_mbps", "net_tx_mbps", "lan_ip", "lan_id", "lan_device", "history_identity",
        "history_available", "sparklines_fresh_ms",
    )
    result.update(actions=[], wol_eligible=False, wol_id=None)
    if device.get("helper"):
        result["helper"] = _helper(device["helper"])
    if "services" in device:
        result["services"] = [name for name in device["services"] if isinstance(name, str)]
    if "sparklines" in device:
        result["sparklines"] = {
            key: _numbers(values) for key, values in device["sparklines"].items()
            if key in {"ts", "cpu_percent", "memory_percent", "net_rx_bps", "net_tx_bps"}
        }
    return result


def fleet(data: dict[str, Any]) -> dict[str, Any]:
    result = _fields(data, "mode", "tailnet", "updated_at", "notice", "fleet_unavailable",
                     "helpers_pending", "helpers_unavailable", "discovery_pending")
    result["devices"] = [_device(d) for d in data["devices"]]
    result["summary"] = _fields(data["summary"], "total", "online", "offline", "idle", "not_joined")
    if "retained_helpers" in data:
        result["retained_helpers"] = helpers(data["retained_helpers"])
    if "hardware" in data:
        result["hardware"] = _hardware(data["hardware"])
    return result


def topology(data: dict[str, Any]) -> dict[str, Any]:
    return {
        **_fields(data, "mode", "telemetry_label", "updated_at", "notice"),
        "nodes": [_fields(n, "id", "label", "image", "sub", "x", "y", "status", "is_hub", "hostname",
                          "ip", "mac_address", "wifi_rssi_dbm", "latency_ms", "latency_updated_at")
                  for n in data["nodes"]],
        "links": [{**_fields(link, "from", "to", "transport", "relay", "latency_ms", "latency_updated_at",
                             "ping_status", "ping_updated_at"), "sparkline": _numbers(link.get("sparkline", []))}
                  for link in data["links"]],
    }


def windows(data: dict[str, Any]) -> dict[str, Any]:
    return {
        **_fields(data, "schema_version", "mode", "hostname", "os_version", "status", "uptime_seconds",
                  "cpu_percent", "cpu_count", "memory_used_gb", "memory_total_gb", "memory_percent",
                  "disk_free_gb", "disk_total_gb", "disk_percent", "collected_at_iso", "platform",
                  "source_host", "telemetry_label"),
        "top_processes": [], "warnings": [],
    }


def services(data: dict[str, Any]) -> dict[str, Any]:
    progress = ("progress_state", "last_progress_at", "idle_seconds")
    return {
        **_fields(data, "mode"),
        "blender": _fields(data["blender"], "mode", "telemetry_label", "project", "status", "frames_done",
                           "frames_total", "percent", "last_frame_sec", "eta_seconds", "eta_human", *progress),
        "services": [{**_fields(s, "id", "name", "status", "metric", *progress), "actions": []}
                     for s in data["services"]],
    }
