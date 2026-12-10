"""Project the public client inventory onto dashboard node IDs."""

import json
import threading
import time
import urllib.request

from gateway import manager, registry, service_ports

_STATUS_LOCK = threading.Lock()
_STATUS_CACHE = {'until': 0, 'value': None}


def request_status():
    """Coalesce the dashboard's bounded operational reads across viewers."""
    with _STATUS_LOCK:
        now = time.monotonic()
        if _STATUS_CACHE['value'] is not None and now < _STATUS_CACHE['until']:
            return _STATUS_CACHE['value']
        try:
            request = urllib.request.Request(service_ports.url('gateway') + '/internal/control/request-status',
                headers={'Authorization': 'Bearer ' + manager.key(manager.ADMIN_KEY)})
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=1) as response:
                value = json.load(response)
            result = {'available': True, 'active': value.get('active', []),
                      'queues': value.get('queues', []),
                      'recent_errors': value.get('recent_errors', [])}
        except (OSError, ValueError, TypeError):
            result = {'available': False, 'active': [], 'recent_errors': []}
        _STATUS_CACHE.update(until=now + 1, value=result)
        return result


def snapshot(nodes):
    request = urllib.request.Request(
        service_ports.url("gateway") + "/v1/inventory",
        headers={"Authorization": "Bearer " + manager.key(manager.CLIENT_KEY)})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5) as response:
        inventory = json.load(response)

    node_ids = {
        "primary": [node["id"] for node in nodes if not node.get("remote")],
        "secondary": [node["id"] for node in nodes if node.get("remote")],
    }
    routes = registry.load()["deployments"]
    entries = []
    for alias in inventory.get("aliases", []):
        active = alias.get("active_deployments", [])
        for role in dict.fromkeys(alias.get("eligible_nodes", [])):
            matches = node_ids.get(role, [])
            if len(matches) != 1:
                continue
            deployment = next((name for name in alias.get("load_time_by_deployment", {})
                               if routes.get(name, {}).get("node") == role), None)
            load = alias.get("load_time_by_deployment", {}).get(deployment, {})
            candidates = [name for name in alias.get("load_time_by_deployment", {})
                          if routes.get(name, {}).get("node") == role]
            entries.append({
                "id": alias["id"], "label": alias.get("label", alias["id"]),
                "kind": alias.get("kind"), "description": alias.get("description", ""),
                "sprite": alias.get("sprite"), "configured_context": alias.get("configured_context"),
                "estimated_load_seconds": load.get("estimated_load_seconds"),
                "load_time_samples": load.get("load_time_samples", 0),
                "node_id": matches[0],
                "node_role": role,
                "managed": any(routes[name].get("manager") not in (None, "external") for name in candidates),
                "loaded": any(routes.get(name, {}).get("node") == role for name in active),
            })
    return entries
