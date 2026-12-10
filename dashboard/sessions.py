"""Read-only OpenChamber-first dashboard projection."""

import base64
from concurrent.futures import ThreadPoolExecutor
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PASSWORD = Path.home() / "Documents" / "ChatGPT" / "Atrium" / "harness-lab" / ".openchamber" / "opencode-password.txt"
BASE = "http://127.0.0.1:4097/api/session"
MAX_BYTES = 1024 * 1024
SESSION_ID = re.compile(r"ses_[A-Za-z0-9]+\Z")
_LOCK = threading.Lock()
_CACHE = {"until": 0.0, "value": None}


def _request(password, route, **query):
    url = BASE + route
    if query:
        url += "?" + urllib.parse.urlencode(query)
    credential = base64.b64encode(("opencode:" + password).encode()).decode("ascii")
    request = urllib.request.Request(url, headers={"Authorization": "Basic " + credential})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=4) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("OpenCode metadata exceeds limit")
    result = json.loads(body)
    if not isinstance(result, dict) or "data" not in result:
        raise ValueError("Invalid OpenCode metadata")
    return result["data"]


def _text(value, limit=160):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def _model(row):
    model = row.get("model") if isinstance(row.get("model"), dict) else {}
    provider, name = _text(model.get("providerID"), 60), _text(model.get("id"), 100)
    return {"provider": provider, "id": name, "label": (provider + "/" if provider else "") + name}


def _session(row, active):
    clock = row.get("time") if isinstance(row.get("time"), dict) else {}
    tokens = row.get("tokens") if isinstance(row.get("tokens"), dict) else {}
    session_id = row["id"]
    running = active.get(session_id)
    state = running.get("type") if isinstance(running, dict) else None
    if state not in ("busy", "retry"):
        state = "idle"
    outcome = row.get("outcome")
    location = row.get("location") if isinstance(row.get("location"), dict) else {}
    directory = location.get("directory")
    return {
        "id": session_id,
        "parent_id": row.get("parentID") if isinstance(row.get("parentID"), str) else None,
        "title": _text(row.get("title")) or "Untitled session",
        "project": _text(Path(directory).name, 80) if isinstance(directory, str) else "",
        "agent": _text(row.get("agent"), 40) or "unknown",
        "model": _model(row),
        "status": state,
        "outcome": outcome if outcome in ("succeeded", "failed", "interrupted") else None,
        "updated": _number(clock.get("updated")),
        "created": _number(clock.get("created")),
        "input_tokens": _number(tokens.get("input")),
        "output_tokens": _number(tokens.get("output")),
        "children": [],
    }


def sessions_snapshot():
    if not PASSWORD.is_file():
        return {"available": False, "message": "OpenChamber connection is not configured", "active": [], "recent": []}
    try:
        password = PASSWORD.read_text(encoding="utf-8").strip()
        if not password:
            raise ValueError("Empty OpenCode password")
        rows = _request(password, "", limit=80)
        active = _request(password, "/active")
        if not isinstance(rows, list) or not isinstance(active, dict):
            raise ValueError("Invalid OpenCode session data")
        by_id = {}
        for row in rows:
            if not isinstance(row, dict) or not SESSION_ID.fullmatch(str(row.get("id", ""))):
                continue
            by_id[row["id"]] = _session(row, active)
        # A long-running session can fall outside the recent page. Fetch its metadata by ID.
        for session_id in list(active)[:8]:
            if session_id in by_id or not SESSION_ID.fullmatch(str(session_id)):
                continue
            row = _request(password, "/" + session_id)
            if isinstance(row, dict) and row.get("id") == session_id:
                by_id[session_id] = _session(row, active)
        roots = []
        for item in by_id.values():
            parent = by_id.get(item["parent_id"])
            if parent:
                parent["children"].append(item)
            elif not item["parent_id"]:
                roots.append(item)
        roots.sort(key=lambda item: item["updated"] or 0, reverse=True)
        for root in roots:
            root["children"].sort(key=lambda item: item["updated"] or 0, reverse=True)
        running = [item for item in by_id.values() if item["status"] in ("busy", "retry")]
        running.sort(key=lambda item: item["updated"] or 0, reverse=True)
        return {"available": True, "active": running[:12], "recent": roots[:18], "observed_at": int(time.time() * 1000)}
    except (OSError, ValueError, json.JSONDecodeError):
        return {"available": False, "message": "OpenChamber session metadata unavailable", "active": [], "recent": []}


def _hardware():
    from .hardware import snapshot

    return snapshot()


def _build():
    sessions = sessions_snapshot()
    try:
        nodes, models = _hardware()
        hardware_available = True
    except (OSError, ValueError, RuntimeError):
        nodes, models, hardware_available = [], [], False
    from .image_service import snapshot as image_service_snapshot
    from .inventory import snapshot as inventory_snapshot
    with ThreadPoolExecutor(max_workers=2) as pool:
        images = pool.submit(image_service_snapshot)
        inventory = pool.submit(inventory_snapshot, nodes)
        image_services = images.result()
        try:
            services = inventory.result()
            inventory_available = True
        except (OSError, ValueError, KeyError, TypeError):
            services, inventory_available = [], False
    try:
        from gateway.registry import load as load_routes
        routes = load_routes()
        logical = {alias: routes["deployments"][entry["deployment"]]["model"]
                   for alias, entry in routes["aliases"].items()}
    except (OSError, ValueError, KeyError):
        logical = {}
    for model in models:
        matches = [item for item in sessions["active"]
                   if item["model"]["id"] == model["alias"] or
                   (item["model"].get("provider") == "atrium" and
                    item["model"]["id"] == model.get("route_alias")) or
                   (item["model"].get("provider") == "atrium" and
                    logical.get(item["model"]["id"]) == model["alias"])]
        model["session_ids"] = [item["id"] for item in matches]
        model["attribution"] = "matched" if len(matches) == 1 else "ambiguous" if len(matches) > 1 else "unmatched" if model["state"] in ("generating", "prefill", "processing") else "idle"
    from .token_history import attach
    attach(models)
    return {"schema_version": 1, "generated_at": int(time.time() * 1000), "openchamber": sessions,
            "hardware_available": hardware_available, "nodes": nodes, "models": models,
            "image_services": image_services, "services": services,
            "inventory_available": inventory_available}


def invalidate():
    """Refresh inventory after a successful lifecycle action."""
    with _LOCK:
        _CACHE["until"] = 0.0


def snapshot():
    with _LOCK:
        now = time.monotonic()
        if _CACHE["value"] is not None and now < _CACHE["until"]:
            return _CACHE["value"]
        result = _build()
        _CACHE.update(until=now + 5, value=result)
        return result
