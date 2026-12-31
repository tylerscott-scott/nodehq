"""Progress metadata shared by the job strip and its detail views."""

import threading
from dataclasses import dataclass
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


@dataclass
class _SlotProgress:
    task: int | None
    last: float
    past: int | None = None
    decoded: int | None = None
    prompt_processed: int | None = None


class InferenceProgress:
    """One previous sample per active slot, scoped to a live telemetry service."""

    def __init__(self, threshold: int) -> None:
        self.threshold = threshold
        self._lock = threading.Lock()
        self._observed_at = float("-inf")
        self._model: str | None = None
        self._last: float | None = None
        self._counters: tuple[float | None, ...] = (None, None)
        self._slots: dict[int, _SlotProgress] = {}

    def observe(self, slots: list[dict[str, Any]], generating: bool | None, model: str | None,
                counters: tuple[float | None, float | None], now: float,
                *, started_at: float | None = None) -> dict[str, Any] | None:
        with self._lock:
            # An older request can finish after a newer one (including an idle
            # observation). It must not change baselines or restart a job.
            if now < self._observed_at or (started_at is not None and started_at < self._observed_at):
                return None
            self._observed_at = now
            if generating is None:
                # A missing /slots and /metrics sample is not evidence of idle.
                return {}
            if not generating or (model is not None and self._model not in (None, model)):
                self._last = None
                self._counters = (None, None)
                self._slots.clear()
            if not generating:
                self._model = None
                return {}
            if model is not None:
                self._model = model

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
                task = slot.get("id_task")
                sample = self._slots.get(key)
                if sample is None or (task is not None and sample.task not in (None, task)):
                    sample = _SlotProgress(task, now)
                    self._last = now
                if task is not None:
                    sample.task = task
                # Context use can stay constant during prefill or decoding. Keep
                # independent baselines so a missing reading never becomes zero.
                past, decoded = slot["n_past"], slot["n_decoded"]
                processed = slot.get("n_prompt_tokens_processed")
                if ((past is not None and sample.past is not None and past > sample.past)
                        or (decoded is not None and sample.decoded is not None and decoded > sample.decoded)
                        or (processed is not None and sample.prompt_processed is not None
                            and processed > sample.prompt_processed)):
                    self._last = sample.last = now
                if past is not None:
                    sample.past = past
                if decoded is not None:
                    sample.decoded = decoded
                if processed is not None:
                    sample.prompt_processed = processed
                current[key] = sample
                slot.update(progress(sample.last, now, self.threshold))
            # A metrics-only poll has no information about individual slots.
            if slots:
                self._slots = current
            return progress(self._last, now, self.threshold)
