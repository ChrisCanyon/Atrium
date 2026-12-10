"""Recent generation throughput for loaded chat models."""

import math
import threading
import time


WINDOW_MS = 5 * 60 * 1000
_LOCK = threading.Lock()
_HISTORY = {}


def generation_rate(model):
    """Return total generated tokens per second, or None when telemetry is missing."""
    state = model.get("state")
    if state == "idle":
        return 0.0
    if state != "generating":
        return None

    busy_slots = [slot for slot in model.get("slots") or [] if slot.get("busy") is True]
    if busy_slots and all(_rate(slot.get("tps")) is not None for slot in busy_slots):
        return sum(slot["tps"] for slot in busy_slots)
    if len(busy_slots) <= 1:
        return _rate(model.get("dps"))
    return None


def _rate(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
        return value
    return None


def observe(models, now_ms=None):
    """Record rates from the background node poll, even without an open browser."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    cutoff = now_ms - WINDOW_MS
    with _LOCK:
        for model in models:
            identity = _identity(model)
            samples = _HISTORY.setdefault(identity, [])
            samples[:] = [sample for sample in samples if sample[0] >= cutoff]
            sampled_at = model.get("rate_sample_ms", now_ms)
            if not samples or samples[-1][0] < sampled_at:
                samples.append([sampled_at, generation_rate(model)])
        for identity in list(_HISTORY):
            if _HISTORY[identity][-1][0] < cutoff:
                del _HISTORY[identity]


def attach(models, now_ms=None):
    """Add recent samples to the dashboard projection without changing history."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    cutoff = now_ms - WINDOW_MS
    with _LOCK:
        for model in models:
            samples = [sample[:] for sample in _HISTORY.get(_identity(model), []) if sample[0] >= cutoff]
            if model.get("state") == "stale" or (samples and now_ms - samples[-1][0] > 15000):
                samples.append([now_ms, None])
            model["token_rate_history"] = samples


def _identity(model):
    return model.get("instance_id") or ":".join(str(model.get(field) or "") for field in ("node_id", "deployment_id", "alias"))
