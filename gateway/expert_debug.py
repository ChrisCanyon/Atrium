"""Opt-in expert visualization leases for the loaded local runtime.

The runtime expires capture independently. This module merges concurrent viewer
leases so closing one browser does not disable another viewer's recorder.
"""

import json
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import expert_monitor, registry


LEASE_SECONDS = 30
_lock = threading.Lock()
_leases = {}
_VIEWER = re.compile(r"[a-zA-Z0-9_-]{8,80}\Z")
_MODES = {"off": 0, "overview": 1, "detailed": 2}
_SUSPEND_DIR = Path(__file__).resolve().parents[1] / "state" / "expert-debug-suspended"


def _base(alias):
    if not isinstance(alias, str) or not registry.NAME.fullmatch(alias):
        raise ValueError("Invalid alias")
    data = expert_monitor.routes()
    if alias not in data["aliases"]:
        raise ValueError("Unknown alias")
    row = data["deployments"][data["aliases"][alias]["deployment"]]
    if (registry.kind(row) != "chat" or row["node"] != "primary" or
            row["manager"] not in ("local", "primary")):
        raise ValueError("This monitor requires a local QuestWend chat deployment")
    return row["base_url"]


def _native(alias, path, body=None):
    address = _base(alias) + path
    request = urllib.request.Request(
        address, data=json.dumps(body).encode() if body is not None else None,
        method="POST" if body is not None else "GET",
        headers={"Accept": "application/json", "Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                request, timeout=2) as response:
            payload = response.read(2 * 1024 * 1024 + 1)
        if len(payload) > 2 * 1024 * 1024:
            raise RuntimeError("Expert debug response exceeds 2 MiB")
        return json.loads(payload)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return {"status": "unsupported", "message": "The loaded runtime has no debug recorder"}
        raise RuntimeError("Expert debug runtime returned HTTP " + str(error.code)) from error
    except (OSError, ValueError) as error:
        raise RuntimeError("Load the model to use expert debug mode") from error


def _live_leases(alias):
    now = time.monotonic()
    viewers = _leases.setdefault(alias, {})
    for viewer, (_, expires) in list(viewers.items()):
        if expires <= now:
            del viewers[viewer]
    return viewers


def _capture_suspended(alias):
    return (_SUSPEND_DIR / alias).exists()


def suspend(alias, enabled):
    """Keep every browser viewer from re-enabling capture during a benchmark."""
    _base(alias)
    if type(enabled) is not bool:
        raise ValueError("suspended must be true or false")
    marker = _SUSPEND_DIR / alias
    with _lock:
        if enabled:
            _SUSPEND_DIR.mkdir(parents=True, exist_ok=True)
            marker.write_text("benchmark\n", encoding="ascii")
            _leases.pop(alias, None)
            try:
                _native(alias, "/expert-debug/mode", {"mode": "off", "ttl_ms": 0})
            except RuntimeError:
                # The marker also applies if the model is loaded later.
                pass
        else:
            marker.unlink(missing_ok=True)
    return {"alias": alias, "suspended": enabled}


def set_mode(alias, viewer, mode):
    if not isinstance(viewer, str) or not _VIEWER.fullmatch(viewer):
        raise ValueError("Invalid debug viewer ID")
    if mode not in _MODES:
        raise ValueError("Mode must be off, overview, or detailed")
    with _lock:
        if _capture_suspended(alias):
            _leases.pop(alias, None)
            try:
                _native(alias, "/expert-debug/mode", {"mode": "off", "ttl_ms": 0})
            except RuntimeError:
                pass
            return {"mode": "off", "viewer_mode": mode, "suspended": True,
                    "lease_seconds": 0, "viewers": 0}
        viewers = _live_leases(alias)
        previous = viewers.get(viewer)
        if mode == "off":
            viewers.pop(viewer, None)
        else:
            viewers[viewer] = (mode, time.monotonic() + LEASE_SECONDS)
        effective = max((value[0] for value in viewers.values()),
                        key=_MODES.__getitem__, default="off")
        try:
            result = _native(alias, "/expert-debug/mode",
                             {"mode": effective, "ttl_ms": LEASE_SECONDS * 1000})
        except Exception:
            if previous is None:
                viewers.pop(viewer, None)
            else:
                viewers[viewer] = previous
            raise
        if result.get("status") == "unsupported":
            if previous is None:
                viewers.pop(viewer, None)
            else:
                viewers[viewer] = previous
            return result
        return {"mode": effective, "viewer_mode": mode,
                "lease_seconds": LEASE_SECONDS, "viewers": len(viewers)}


def snapshot(alias):
    return _native(alias, "/expert-debug/snapshot")


def events(alias, since):
    if type(since) is not int or since < 0:
        raise ValueError("Event cursor must be a nonnegative integer")
    return _native(alias, "/expert-debug/events?since=" + str(since))
