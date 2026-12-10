"""Log-free llama.cpp slot counters and completed-request timing telemetry."""

import json
import threading
import time
import urllib.request

from gateway import manager, registry, service_ports
from gateway.runtime_adapters import profile_settings
from cluster_probe import slot_snapshot


_LOCK = threading.Lock()
_PREVIOUS = {}
_CACHE = {"until": 0, "models": {}}


def _get(url, key):
    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + key})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=1) as response:
        return json.load(response)


def project(row, raw_slots, now):
    """Use same-task decoded-token deltas, excluding prefill and idle time."""
    identity = row["instance_id"]
    previous = _PREVIOUS.get(identity, {})
    current = {}
    slots = slot_snapshot(raw_slots, "", None)
    for raw, slot in zip(raw_slots, slots):
        task = raw.get("id_task")
        token = raw.get("next_token") or []
        decoded = token[0].get("n_decoded") if token else None
        if slot["busy"] and type(decoded) is int and decoded > 0:
            slot["generated_tokens"] = decoded
            key = (slot["id"], task, "decode")
            old = previous.get(key)
            if old and decoded >= old[1] and 0 < now - old[0] <= 15:
                slot["tps"] = (decoded - old[1]) / (now - old[0])
            current[key] = (now, decoded)
        elif slot["prefill"]:
            slot["prefill"]["stale"] = False
            processed = slot["prefill"]["processed_tokens"]
            key = (slot["id"], task, "prefill")
            old = previous.get(key)
            if old and processed >= old[1] and 0 < now - old[0] <= 15:
                slot["prefill"]["tps"] = (processed - old[1]) / (now - old[0])
            current[key] = (now, processed)
    _PREVIOUS[identity] = current
    busy = [slot for slot in slots if slot["busy"]]
    generating = [slot for slot in busy if slot["generated_tokens"] is not None]
    state = "generating" if generating else "prefill" if busy else "idle"
    rates = [slot["tps"] for slot in generating]
    return {"instance_id": identity, "state": state,
            "dps": sum(rates) if rates and all(rate is not None for rate in rates) else None,
            "prefill_tps": sum(slot["prefill"]["tps"] for slot in busy
                               if slot["prefill"] and slot["prefill"]["tps"] is not None) or None,
            "prefill": next((slot["prefill"] for slot in busy if slot["prefill"]), None),
            "context_used": sum(slot.get("n_prompt_tokens", 0) for slot in raw_slots if slot.get("is_processing")) or None,
            "slots_busy": len(busy), "slots_total": len(slots), "slots": slots,
            "rate_sample_ms": int(time.time() * 1000)}


def snapshot(rows):
    """Coalesce browser polling to one cheap loopback/tunnel read per second."""
    with _LOCK:
        if not rows:
            _PREVIOUS.clear()
            _CACHE.update(until=0, models={})
            return {}
        now = time.monotonic()
        if now < _CACHE["until"]:
            return _CACHE["models"]
        models = {}
        deployments = registry.load()["deployments"]
        try:
            completed = _get(service_ports.url("gateway") + "/internal/control/request-metrics",
                             manager.key(manager.ADMIN_KEY))["completed"]
        except (OSError, ValueError, KeyError):
            completed = []
        live_ids = set()
        for row in rows:
            name = row.get("deployment_id")
            spec = deployments.get(name, {})
            if not row.get("instance_id") or not spec or registry.kind(spec) != "chat":
                continue
            # QuestWend exposes rates through its existing local log feed.
            try:
                profile = profile_settings(spec, registry.ROOT)
                if profile.get("runtime_kind") == "questwend":
                    continue
            except (OSError, ValueError, KeyError):
                continue
            live_ids.add(row["instance_id"])
            try:
                slots = _get(spec["base_url"] + "/slots", manager._backend_key(spec))
                model = project(row, slots, time.monotonic())
            except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                continue
            try:
                started_ms = int(row["instance_id"].rsplit(":", 1)[1]) * 1000
            except (ValueError, IndexError):
                started_ms = int(time.time() * 1000)
            model["completed_rates"] = [sample for sample in completed
                                         if sample.get("deployment_id") == name
                                         and sample["completed_ms"] >= started_ms]
            models[name] = model
        for identity in list(_PREVIOUS):
            if identity not in live_ids:
                del _PREVIOUS[identity]
        _CACHE.update(until=time.monotonic() + 1, models=models)
        return models
