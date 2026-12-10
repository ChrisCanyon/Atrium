"""Protocol checks for managed non-chat inference services."""

import json
import urllib.error
import urllib.request
from urllib.parse import urlsplit


def _get(row, path, timeout=3):
    request = urllib.request.Request(row["base_url"] + path)
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as response:
        return json.load(response)


def ready(row):
    adapter = row.get("adapter", "sprite")
    try:
        if adapter == "sprite":
            return _get(row, "/health").get("status") == "ready"
        if adapter == "sdcpp":
            return bool(_get(row, "/v1/models").get("data"))
        if adapter == "comfy":
            return _get(row, "/health").get("status") == "ready"
        if adapter == "piper":
            return isinstance(_get(row, "/info"), dict)
        if adapter == "llama-vision":
            return row["model"] in {item.get("id") for item in _get(row, "/v1/models").get("data", [])}
        if adapter == "whisper":
            request = urllib.request.Request(row["base_url"] + "/")
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=3) as response:
                return response.status == 200
    except (OSError, ValueError, KeyError, urllib.error.URLError):
        return False
    return False


def busy(row):
    adapter = row.get("adapter", "sprite")
    if adapter in ("sprite", "comfy"):
        health = _get(row, "/health")
        if type(health.get("busy")) is not bool:
            raise RuntimeError("Image service busy state unavailable; refusing unload")
        return health["busy"]
    if adapter == "llama-vision":
        return any(slot.get("is_processing") for slot in _get(row, "/slots"))
    # These servers do not expose a common busy endpoint. Refuse to stop one
    # while any local client has an established connection, including clients
    # that bypass the gateway. The gateway also tracks its own in-flight work.
    import psutil
    port = urlsplit(row["base_url"]).port
    try:
        return any(connection.status == psutil.CONN_ESTABLISHED and connection.laddr and
                   connection.laddr.port == port for connection in psutil.net_connections(kind="tcp"))
    except psutil.Error as error:
        raise RuntimeError("Service connection state unavailable; refusing unload") from error
