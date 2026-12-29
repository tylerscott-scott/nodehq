from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from nodehq.services.token_store import TokenUsageStore


def test_token_store_24h_math_counter_reset_and_cutoff() -> None:
    store = TokenUsageStore(":memory:")
    t0 = 1_700_000_000.0

    # Old event outside 24h window -> ignored
    store.record_delta("live", 500_000, 100_000, ts=t0 - 90_000)

    # Cumulative sequence with a llama-server restart (counter reset)
    assert store.record_cumulative("live", 100_000, 20_000, ts=t0 - 3600) == (0, 0)
    assert store.record_cumulative("live", 250_000, 50_000, ts=t0 - 1800) == (150_000, 30_000)
    # Restart: counters drop to 50_000 / 10_000 -> treated as fresh positive delta
    assert store.record_cumulative("live", 50_000, 10_000, ts=t0 - 60) == (50_000, 10_000)

    # Demo writes must NEVER pollute live totals
    store.ensure_demo_seed(now=t0)
    store.record_delta("demo", 999_999, 999_999, ts=t0)

    live = store.get_24h_summary("live", input_usd_per_1m=3.0, output_usd_per_1m=15.0, now=t0)
    assert live["prompt_tokens_24h"] == 200_000
    assert live["gen_tokens_24h"] == 40_000
    assert live["total_tokens_24h"] == 240_000
    # 0.2M prompt at $3/M and 0.04M generated at $15/M
    assert live["cloud_saved_usd_24h"] == pytest.approx(1.20)
    assert live["telemetry_label"] == "Live"

    demo = store.get_24h_summary("demo", input_usd_per_1m=3.0, output_usd_per_1m=15.0, now=t0)
    assert demo["total_tokens_24h"] > 2_000_000
    assert demo["telemetry_label"] == "Demo"


def test_tokens_24h_api_endpoint_and_local_ai_payload(client: TestClient) -> None:
    r = client.get("/api/local-ai/tokens-24h?demo=1")
    assert r.status_code == 200
    d = r.json()
    assert d["mode"] == "demo"
    assert d["total_tokens_24h"] > 1_000_000
    assert d["cloud_saved_usd_24h"] > 5.0

    # Live mode stays strictly isolated at 0 until live metrics arrive
    r_live = client.get("/api/local-ai/tokens-24h?demo=0")
    assert r_live.status_code == 200
    assert r_live.json()["total_tokens_24h"] == 0


def test_missing_readings_preserve_independent_watermarks():
    store = TokenUsageStore(":memory:")
    assert store.record_cumulative("live", 400, None) == (0, 0)
    assert store.record_cumulative("live", None, 900) == (0, 0)
    assert store.get_24h_summary("live")["total_tokens_24h"] == 0
    assert store.record_cumulative("live", 405, None) == (5, 0)
    assert store.record_cumulative("live", None, 910) == (0, 10)
    assert store.get_24h_summary("live")["total_tokens_24h"] == 15


def test_speedtest_counts_once_between_scrapes(tmp_path):
    from nodehq.services.local_ai import LocalAITelemetryService

    database = tmp_path / "usage.db"
    store = TokenUsageStore(database)
    endpoint = "http://localhost:8080"
    service = LocalAITelemetryService(endpoint, token_store=store)
    def scrape(count):
        return service.build_live_snapshot(
            {}, {}, None, f"llamacpp:predicted_tokens_total {count}", host_telemetry={},
        )

    assert scrape(100)["token_usage_24h"]["total_tokens_24h"] == 0
    # A server restart between the first scrape and benchmark preserves the baseline.
    service = LocalAITelemetryService(endpoint, token_store=TokenUsageStore(database))
    service.record_speedtest({"backend": "llama.cpp", "tokens_generated": 10, "samples": [{"tps": 5}]})
    result = scrape(110)
    assert result["token_usage_24h"]["total_tokens_24h"] == 10
    assert any(p.get("source") == "speedtest" for p in result["history"])
    service.record_speedtest({"backend": "ollama", "tokens_generated": 7})
    assert store.get_24h_summary("live")["total_tokens_24h"] == 17

def test_counters_reanchor_after_a_gap_longer_than_the_window():
    store = TokenUsageStore(":memory:")
    store.record_cumulative("live", 100, 20, ts=1)
    assert store.record_cumulative("live", 500, 90, ts=90_000) == (0, 0)
    assert store.record_cumulative("live", 510, 93, ts=90_010) == (10, 3)


def test_llama_speedtest_before_first_scrape_is_not_double_counted():
    from nodehq.services.local_ai import LocalAITelemetryService

    store = TokenUsageStore(":memory:")
    service = LocalAITelemetryService("http://localhost:8080", token_store=store)
    service.record_speedtest({"backend": "llama.cpp", "tokens_generated": 10, "samples": [{"tps": 5}]})
    assert store.get_24h_summary("live")["total_tokens_24h"] == 0

    def scrape(count):
        return service.build_live_snapshot(
            {}, {}, None, f"llamacpp:predicted_tokens_total {count}", host_telemetry={},
        )["token_usage_24h"]["total_tokens_24h"]

    assert scrape(100) == 0
    assert scrape(110) == 10


def test_demo_ingestion_prunes_expired_rows_and_reseeds_after_inactivity():
    store = TokenUsageStore(":memory:")
    store.record_delta("live", 1, 1, ts=0)
    store.record_delta("demo", 2, 2, ts=0)
    store.record_delta("demo", 3, 3, ts=1)
    store.record_delta("demo", 4, 4, ts=86401)
    assert store._conn.execute("SELECT mode, ts FROM token_events ORDER BY id").fetchall() == [
        ("live", 0), ("demo", 1), ("demo", 86401),
    ]
    store.ensure_demo_seed(now=86401)
    assert store.get_24h_summary("demo", now=86401)["samples_24h"] == 2
    store.ensure_demo_seed(now=200000)
    seeded = store.get_24h_summary("demo", now=200000)
    assert seeded["total_tokens_24h"] > 1_000_000
    assert store._conn.execute("SELECT COUNT(*) FROM token_events WHERE mode='demo'").fetchone() == (
        seeded["samples_24h"],
    )
