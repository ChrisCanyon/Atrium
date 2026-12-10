"""Bounded, in-memory numeric response timings; never retain message content."""

from collections import deque
import math
import threading
import time


WINDOW_MS = 300000
MAX_SAMPLES = 1024
_LOCK = threading.Lock()
_SAMPLES = deque(maxlen=MAX_SAMPLES)


def _positive(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0)


def record(deployment, response, now_ms=None):
    """Extract only native generation count/duration, for stream and JSON replies."""
    timing = response.get("timings") if isinstance(response, dict) else None
    if not isinstance(timing, dict):
        return
    count, duration = timing.get("predicted_n"), timing.get("predicted_ms")
    if type(count) is not int or count <= 0 or not _positive(duration):
        return
    # llama.cpp excludes the first generated token from its decode interval.
    # Prefer its reported rate, rather than overestimating short replies by N/(N-1).
    rate = timing.get("predicted_per_second")
    if not _positive(rate):
        rate = (count - 1) * 1000 / duration
    if not _positive(rate):
        return
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    sample = {"deployment_id": deployment, "completed_ms": now_ms,
              "generation_ms": duration, "tokens": count, "tps": rate}
    with _LOCK:
        _SAMPLES.append(sample)


def snapshot(now_ms=None):
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    with _LOCK:
        while _SAMPLES and _SAMPLES[0]["completed_ms"] < now_ms - WINDOW_MS:
            _SAMPLES.popleft()
        return {"completed": [dict(sample) for sample in _SAMPLES]}
