"""Progress metadata shared by the job strip and its detail views."""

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
        self._previous: dict[int | None, tuple[tuple, float]] = {}

    def observe(self, slots: list[dict[str, Any]], generating: bool, model: str,
                counters: tuple[float | None, float | None], now: float) -> dict[str, Any]:
        current: dict[int | None, tuple[tuple, float]] = {}

        def sample(key: int | None, marker: tuple) -> dict[str, Any]:
            old, last = self._previous.get(key, ((), now))
            if marker != old:
                last = now
            current[key] = (marker, last)
            return progress(last, now, self.threshold)

        for slot in slots:
            if slot["state"] == "generating":
                # Never use the poll timestamp or cached throughput as a heartbeat.
                tokens = slot["tokens_used"]
                marker = (model, tokens, counters if tokens is None else None)
                slot.update(sample(slot["id"], marker))
        summary = {}
        if generating:
            # Aggregate activity includes changes in any slot, regardless of order.
            marker = (model, counters, frozenset((key, last) for key, (_, last) in current.items()))
            summary = sample(None, marker)
        self._previous = current
        return summary
