"""Background node observations for the OpenChamber dashboard."""

import copy
import re
from pathlib import Path
import threading
import time


_LOCK = threading.Lock()
_CACHE = {}
_STARTED = False
ROOT = Path(__file__).resolve().parents[1]


def runtime_deployments():
    """Last fresh identities on either node, for cheap scalar runtime reads."""
    with _LOCK:
        return copy.deepcopy([
            row for entry in _CACHE.values()
            if not entry.get("error") and time.time() - entry.get("received", 0) <= 15
            for row in entry.get("data", {}).get("deployments", [])
        ])


def local_deployments():
    """Return last local model identities without starting another node probe."""
    from cluster_observer import registry as node_registry

    local_ids = {node["id"] for node in node_registry().get("nodes", []) if "ssh" not in node}
    with _LOCK:
        return copy.deepcopy([
            deployment
            for node_id in local_ids
            for deployment in _CACHE.get(node_id, {}).get("data", {}).get("deployments", [])
        ])


def _reserved(node_id):
    safe = re.sub(r'[^a-zA-Z0-9_-]', '_', node_id)
    return (ROOT / 'state/local-agent-sessions' / ('node-' + safe + '.lease')).is_file()


def _poll(spec):
    from cluster_observer import collect

    while True:
        try:
            if "ssh" in spec and (ROOT / "state/remote-observer.paused").is_file():
                raise RuntimeError("Remote SSH telemetry is paused")
            value = collect(spec)
            from .token_history import observe
            observe(value.get("deployments", []))
            with _LOCK:
                _CACHE[spec["id"]] = {"data": value, "received": time.time(), "error": False}
        except Exception:
            with _LOCK:
                old = _CACHE.get(spec["id"], {})
                old["error"] = True
                _CACHE[spec["id"]] = old
        time.sleep(5)


def snapshot():
    global _STARTED
    from cluster_observer import registry as node_registry
    from gateway import registry as routes_registry

    specs = node_registry().get("nodes", [])
    routes = routes_registry.load()
    by_deployment = {}
    for alias, route in routes["aliases"].items():
        for deployment in routes_registry.candidates(route):
            if deployment not in by_deployment or route.get("default"):
                by_deployment[deployment] = (alias, route.get("sprite"))
    with _LOCK:
        if not _STARTED:
            _STARTED = True
            for spec in specs:
                threading.Thread(target=_poll, args=(spec,), daemon=True).start()
        cache = copy.deepcopy(_CACHE)
    nodes, models = [], []
    for spec in specs:
        entry = cache.get(spec["id"], {})
        data = entry.get("data", {})
        age = time.time() - entry["received"] if "received" in entry else None
        state = "unknown" if age is None else "stale" if age > 15 else "degraded" if entry.get("error") else "online"
        if "ssh" in spec and (ROOT / "state/remote-observer.paused").is_file():
            state = "paused"
        nodes.append({"id": spec["id"], "label": spec.get("label"), "status": state,
                      "observed_at": data.get("observed_at"), "age_seconds": age,
                      "remote": "ssh" in spec, "reserved": _reserved(spec["id"]),
                      "cpu": data.get("cpu"), "ram": data.get("ram"), "gpus": data.get("gpus", [])})
        for raw in data.get("deployments", []):
            model = {key: raw.get(key) for key in ("instance_id", "alias", "weight_file", "quantization", "state", "configured_context", "context_used", "dps", "prefill_tps", "prefill", "reasoning_budget", "slots_busy", "slots_total", "slots", "runtime_sample_age_seconds")}
            model["node_id"] = spec["id"]
            model["deployment_id"] = raw.get("deployment_id")
            model["route_alias"], model["sprite"] = by_deployment.get(raw.get("deployment_id"), (None, None))
            if state != "online":
                model["state"] = "stale"
                model["dps"] = None
                model["prefill_tps"] = None
                model["prefill"] = None
                for slot in model.get("slots") or []:
                    slot["prefill"] = None
                    slot["tps"] = None
                    slot["recent_average_tps"] = None
                    slot["recent_average_count"] = 0
            models.append(model)
    return nodes, models
