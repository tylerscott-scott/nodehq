"""Progress metadata shared by the job strip and its detail views."""

import threading
from datetime import datetime, timezone
from typing import Any


def progress(last: float, now: float, threshold: float) -> dict[str, Any]:
    # Remote filesystems and tmux can have a slightly different clock.
    last = min(now, max(0, last))
    elapsed = now - last
    return {
        "progress_state": "stalled" if elapsed >= threshold else "working",
        "last_progress_at": datetime.fromtimestamp(last, timezone.utc).isoformat(),
        "idle_seconds": int(elapsed),
    }


class InferenceProgress:
    """One previous sample per active slot, scoped to a live telemetry service."""

    def __init__(self, threshold: int) -> None:
        self.threshold = threshold
        self._lock = threading.Lock()
        self._observed_at = float("-inf")
        self._model: str | None = None
        self._last: float | None = None
        self._counters: tuple[float | None, ...] = (None, None)
        self._slots: dict[int, tuple[float | None, float]] = {}

    def observe(self, slots: list[dict[str, Any]], generating: bool | None, model: str,
                counters: tuple[float | None, float | None], now: float,
                *, started_at: float | None = None) -> dict[str, Any]:
        with self._lock:
            # An older request can finish after a newer one (including an idle
            # observation). It must not change baselines or restart a job.
            if now < self._observed_at or (started_at is not None and started_at < self._observed_at):
                return {}
            self._observed_at = now
            if generating is None:
                # A missing /slots and /metrics sample is not evidence of idle.
                return {}
            if not generating or model != self._model:
                self._model = model
                self._last = None
                self._counters = (None, None)
                self._slots.clear()
            if not generating:
                return {}

            # Global metrics are evidence for the aggregate only. A missing
            # reading is not zero, and a restored baseline is not growth.
            if self._last is None or any(
                old is not None and new is not None and new > old
                for old, new in zip(self._counters, counters)
            ):
                self._last = now
            self._counters = tuple(
                new if new is not None and new >= 0 else old
                for old, new in zip(self._counters, counters)
            )

            current = {}
            for slot in slots:
                if slot["state"] != "generating":
                    continue
                key = slot["id"]
                previous, last = self._slots.get(key, (None, now))
                tokens = slot["tokens_used"]
                if tokens is None or tokens < 0:
                    tokens = previous
                elif previous is not None and tokens > previous:
                    self._last = last = now
                current[key] = (tokens, last)
                slot.update(progress(last, now, self.threshold))
            # A metrics-only poll has no information about individual slots.
            if slots:
                self._slots = current
            return progress(self._last, now, self.threshold)
