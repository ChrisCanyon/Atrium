"""Read image service health from the central model registry."""

import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gateway import manager, registry


def _node_id(row):
    from cluster_observer import registry as node_registry

    remote = row["node"] == "secondary"
    matches = [node["id"] for node in node_registry().get("nodes", []) if ("ssh" in node) == remote]
    return matches[0] if len(matches) == 1 else None


def _profile_details(row):
    """Read the model file and node identity from the active service profile."""
    try:
        profile = json.loads((registry.ROOT / row["profile"]).read_text(encoding="utf-8-sig"))
        arguments = profile.get("arguments", [])
        for flag in ("--model", "-m"):
            if flag in arguments:
                model_file = arguments[arguments.index(flag) + 1]
                return profile.get("node_id") or _node_id(row), Path(model_file).name
        return profile.get("node_id") or _node_id(row), row["model"]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return _node_id(row), row["model"]


def _health(item, row):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        path = "/v1/models" if row.get("adapter") == "sdcpp" else "/health"
        with opener.open(row["base_url"] + path, timeout=2) as response:
            health = json.load(response)
        if isinstance(health, dict):
            if row.get("adapter") == "sdcpp":
                models = health.get("data")
                if isinstance(models, list):
                    item.update(reachable=True, loaded=bool(models), status="responding")
            else:
                item.update(reachable=True, status=health.get("status"),
                            loaded=health.get("model_loaded") is True, busy=health.get("busy"),
                            generations_completed=health.get("generations_completed"),
                            last_generation_seconds=health.get("last_generation_seconds"))
    except (OSError, ValueError):
        pass
    return item


def snapshot():
    routes = registry.load()
    owned = manager.owned_deployments()
    aliases_by_deployment = {}
    for alias, mapping in routes["aliases"].items():
        for deployment in registry.candidates(mapping):
            aliases_by_deployment.setdefault(deployment, []).append(alias)
    targets = []
    for name, row in routes["deployments"].items():
        if registry.kind(row) != "image-generation":
            continue
        aliases = aliases_by_deployment.get(name, [])
        if not aliases and name not in owned:
            continue
        node_id, model = _profile_details(row)
        item = {"deployment": name, "node": row["node"], "node_id": node_id, "model": model,
                "aliases": aliases, "reachable": False, "loaded": False}
        targets.append((item, row))
    if not targets:
        return []
    with ThreadPoolExecutor(max_workers=min(len(targets), 8)) as pool:
        results = list(pool.map(lambda target: _health(*target), targets))
    return [item for item in results if item["aliases"] or item["loaded"]]
