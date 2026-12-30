from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

WINDOW_24H_SECONDS = 24 * 60 * 60


class TokenUsageStore:
    """SQLite-backed rolling 24h local token counter with counter-reset & live/demo isolation."""

    def __init__(self, db_path: Path | str) -> None:
        self._lock = threading.Lock()
        self._is_memory = str(db_path) == ":memory:"
        if self._is_memory:
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        else:
            path = Path(db_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
            os.close(fd)
            self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS token_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mode TEXT NOT NULL,
                    ts REAL NOT NULL,
                    prompt_delta INTEGER NOT NULL,
                    gen_delta INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_token_events_mode_ts
                    ON token_events(mode, ts);

                CREATE TABLE IF NOT EXISTS token_counter_readings (
                    mode TEXT NOT NULL,
                    source TEXT NOT NULL,
                    counter TEXT NOT NULL,
                    total INTEGER NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (mode, source, counter)
                );
                """
            )
            if self._is_memory:
                # Maintain the rolling demo totals in the same transaction as
                # inserts and pruning. Polling never scans a day of events.
                self._conn.executescript(
                    """
                    CREATE TABLE demo_totals (prompt INTEGER, gen INTEGER, samples INTEGER);
                    INSERT INTO demo_totals VALUES (0, 0, 0);
                    CREATE TRIGGER demo_insert AFTER INSERT ON token_events WHEN NEW.mode = 'demo'
                    BEGIN
                        UPDATE demo_totals SET prompt = prompt + NEW.prompt_delta,
                            gen = gen + NEW.gen_delta, samples = samples + 1;
                    END;
                    CREATE TRIGGER demo_delete AFTER DELETE ON token_events WHEN OLD.mode = 'demo'
                    BEGIN
                        UPDATE demo_totals SET prompt = prompt - OLD.prompt_delta,
                            gen = gen - OLD.gen_delta, samples = samples - 1;
                    END;
                    """
                )
            self._conn.commit()

    def _prune_demo(self, now: float) -> None:
        self._conn.execute(
            "DELETE FROM token_events WHERE mode = 'demo' AND ts < ?", (now - WINDOW_24H_SECONDS,),
        )

    def record_delta(self, mode: str, prompt_delta: int, gen_delta: int, ts: float | None = None) -> None:
        p = max(0, int(prompt_delta))
        g = max(0, int(gen_delta))
        if p == 0 and g == 0:
            return
        now = ts if ts is not None else time.time()
        with self._lock, self._conn:
            if mode == "demo":
                self._prune_demo(now)
            self._conn.execute(
                "INSERT INTO token_events (mode, ts, prompt_delta, gen_delta) VALUES (?, ?, ?, ?)",
                (mode, now, p, g),
            )

    def record_benchmark(
        self, mode: str, prompt: int, generated: int, ts: float, cumulative_source: str | None,
    ) -> None:
        """Only account for a benchmark if this backend has no cumulative readings."""
        if prompt <= 0 and generated <= 0:
            return
        with self._lock, self._conn:
            if mode == "demo":
                self._prune_demo(ts)
            self._conn.execute(
                """
                INSERT INTO token_events (mode, ts, prompt_delta, gen_delta)
                SELECT ?, ?, ?, ?
                WHERE NOT EXISTS (
                    SELECT 1 FROM token_counter_readings WHERE mode = ? AND source = ?
                )
                """,
                (mode, ts, max(0, prompt), max(0, generated), mode, cumulative_source),
            )

    def record_cumulative(
        self, mode: str, prompt_total: int | None, gen_total: int | None,
        ts: float | None = None, *, source: str = "llama.cpp", started_at: float | None = None,
    ) -> tuple[int, int]:
        """Keep a separate baseline for each measured counter at each backend."""
        if prompt_total is None and gen_total is None:
            return (0, 0)
        now = ts if ts is not None else time.time()
        deltas = {"prompt": 0, "gen": 0}
        with self._lock, self._conn:
            # Make the read/update/event atomic across workers as well as threads.
            self._conn.execute("BEGIN IMMEDIATE")
            if mode == "demo":
                self._prune_demo(now)
            for counter, value in (("prompt", prompt_total), ("gen", gen_total)):
                if value is None or value < 0:
                    continue
                previous = self._conn.execute(
                    "SELECT total, updated_at FROM token_counter_readings "
                    "WHERE mode = ? AND source = ? AND counter = ?",
                    (mode, source, counter),
                ).fetchone()
                if previous is not None:
                    total, last_seen = previous
                    # Overlapping reads can arrive out of order across workers.
                    # A tied clock proves growth but cannot prove a reset. Keep
                    # the baseline until a strictly later read confirms a drop.
                    start = started_at if started_at is not None else now
                    if start < last_seen or (start == last_seen and value < total):
                        continue
                    if now - last_seen <= WINDOW_24H_SECONDS:
                        deltas[counter] = value - total if value >= total else value
                self._conn.execute(
                    "INSERT OR REPLACE INTO token_counter_readings "
                    "(mode, source, counter, total, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (mode, source, counter, value, now),
                )
            if any(deltas.values()):
                self._conn.execute(
                    "INSERT INTO token_events (mode, ts, prompt_delta, gen_delta) VALUES (?, ?, ?, ?)",
                    (mode, now, deltas["prompt"], deltas["gen"]),
                )
        return deltas["prompt"], deltas["gen"]

    def ensure_demo_seed(self, now: float | None = None) -> None:
        self._demo_window(now if now is not None else time.time(), None)

    def _demo_window(self, t: float, delta: tuple[int, int] | None) -> tuple[int, int, int]:
        """Maintain the demo window and append a simulated event in one transaction."""
        if not self._is_memory:
            raise ValueError("Simulated usage requires an in-memory store")
        with self._lock, self._conn:
            # Avoid SQLite's trigger work on the common no-expiry path.
            if self._conn.execute(
                "SELECT 1 FROM token_events WHERE mode = 'demo' AND ts < ? LIMIT 1",
                (t - WINDOW_24H_SECONDS,),
            ).fetchone():
                self._prune_demo(t)
            if self._conn.execute("SELECT samples FROM demo_totals").fetchone()[0] == 0:
                self._seed_demo(t)
            if delta is not None:
                self._conn.execute(
                    "INSERT INTO token_events (mode, ts, prompt_delta, gen_delta) VALUES ('demo', ?, ?, ?)",
                    (t, *delta),
                )
            return self._conn.execute("SELECT prompt, gen, samples FROM demo_totals").fetchone()

    def _seed_demo(self, t: float) -> None:
        # 12 realistic coding/review sessions over the past 20 hours (~1.42M prompt, ~368k gen)
        samples = [
            (19.5, 118000, 29400),
            (17.2, 94000, 24100),
            (15.0, 142000, 38200),
            (12.8, 112000, 28900),
            (10.5, 126000, 31500),
            (8.4, 154000, 41200),
            (6.2, 138000, 35600),
            (4.5, 121000, 30800),
            (3.0, 115000, 29500),
            (1.8, 148000, 38400),
            (0.7, 92000, 23200),
            (0.15, 64000, 17400),
        ]
        for hours_ago, p_tok, g_tok in samples:
            self._conn.execute(
                "INSERT INTO token_events (mode, ts, prompt_delta, gen_delta) VALUES ('demo', ?, ?, ?)",
                (t - hours_ago * 3600.0, p_tok, g_tok),
            )

    def get_24h_summary(
        self,
        mode: str,
        input_usd_per_1m: float = 3.0,
        output_usd_per_1m: float = 15.0,
        now: float | None = None,
        *,
        simulate: bool = False,
        demo_delta: tuple[int, int] | None = None,
    ) -> dict[str, Any]:
        t = now if now is not None else time.time()
        cutoff = t - WINDOW_24H_SECONDS
        if simulate:
            if mode != "demo":
                raise ValueError("Simulation requires demo mode")
            row = self._demo_window(t, demo_delta)
        else:
            with self._lock:
                row = self._conn.execute(
                    """
                    SELECT
                        COALESCE(SUM(prompt_delta), 0),
                        COALESCE(SUM(gen_delta), 0),
                        COUNT(*)
                    FROM token_events
                    WHERE mode = ? AND ts >= ?
                    """,
                    (mode, cutoff),
                ).fetchone()

        prompt_24h = int(row[0] or 0)
        gen_24h = int(row[1] or 0)
        total_24h = prompt_24h + gen_24h
        samples_24h = int(row[2] or 0)

        saved_usd = (
            (prompt_24h / 1_000_000.0) * input_usd_per_1m
            + (gen_24h / 1_000_000.0) * output_usd_per_1m
        )
        return {
            "mode": mode,
            "telemetry_label": "Demo" if mode == "demo" else "Live",
            "window_hours": 24,
            "prompt_tokens_24h": prompt_24h,
            "gen_tokens_24h": gen_24h,
            "total_tokens_24h": total_24h,
            "cloud_saved_usd_24h": round(saved_usd, 2),
            "input_usd_per_1m": round(input_usd_per_1m, 2),
            "output_usd_per_1m": round(output_usd_per_1m, 2),
            "samples_24h": samples_24h,
        }
