"""Read the loaded model's cheap, read-only expert placement snapshot.

The monitor never loads a model. Route metadata is cached briefly so a visible
browser polling twice a second does not read the registry database each time.
"""

import json
import threading
import time
import urllib.error
import urllib.request

from . import registry


_lock = threading.Lock()
_routes = None
_routes_at = 0.0


def routes():
    global _routes, _routes_at
    with _lock:
        now = time.monotonic()
        if _routes is None or now - _routes_at >= 5:
            _routes = registry.load()
            _routes_at = now
        return _routes


def targets():
    data = routes()
    result = []
    for alias, settings in data["aliases"].items():
        deployment = settings["deployment"]
        row = data["deployments"][deployment]
        if (registry.kind(row) == "chat" and row["node"] == "primary" and
                row["manager"] in ("local", "primary")):
            result.append({"alias": alias, "deployment": deployment,
                           "label": registry.label(alias, settings)})
    return result


def snapshot(alias, layer):
    if not isinstance(alias, str) or not registry.NAME.fullmatch(alias):
        raise ValueError("Invalid alias")
    if type(layer) is not int or not 0 <= layer <= 1024:
        raise ValueError("Layer must be between 0 and 1024")
    data = routes()
    if alias not in data["aliases"]:
        raise ValueError("Unknown alias")
    deployment = data["aliases"][alias]["deployment"]
    row = data["deployments"][deployment]
    if (registry.kind(row) != "chat" or row["node"] != "primary" or
            row["manager"] not in ("local", "primary")):
        return {"status": "unsupported", "alias": alias,
                "message": "This monitor currently supports local QuestWend chat models."}

    # Registry validation restricts base_url to loopback, so no browser input
    # can turn this server-side request into an arbitrary network fetch.
    address = row["base_url"] + "/expert-telemetry?layer=" + str(layer)
    request = urllib.request.Request(address, headers={"Accept": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                request, timeout=0.35) as response:
            body = response.read(256 * 1024 + 1)
        if len(body) > 256 * 1024:
            raise RuntimeError("Expert snapshot exceeds size limit")
        value = json.loads(body)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return {"status": "unsupported", "alias": alias,
                    "message": "The loaded runtime has no expert monitor."}
        if error.code == 400:
            return {"status": "invalid_layer", "alias": alias,
                    "message": "This layer has no expert cache."}
        return {"status": "unavailable", "alias": alias,
                "message": "The model runtime is unavailable."}
    except (OSError, ValueError, RuntimeError):
        return {"status": "unavailable", "alias": alias,
                "message": "Load this model to see its experts."}
    value["alias"] = alias
    value["deployment"] = deployment
    return value
