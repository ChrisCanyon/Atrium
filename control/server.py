"""Loopback operator API, separate from the inference gateway."""

import base64
import hmac
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from gateway import manager, nodes, registry, service_ports
from . import catalog, downloads, image_jobs, jobs, store

HOST, PORT = service_ports.HOST, service_ports.load()["control"]
GATEWAY = service_ports.url("gateway")
MAX_BODY = 3 * 1024 * 1024


def _profile(config):
    settings = dict(config["settings"])
    name = f"chatlab-{config['id']}"
    node = config["node"]
    settings["host"] = "127.0.0.1"
    settings["node_id"] = nodes.identity(node, registry.ROOT)
    ports = service_ports.load()
    settings["port"] = (ports["model_base"] if node == "primary" else 8300) + config["id"]
    if settings["port"] > 65000:
        raise ValueError("Configuration index exceeds available lab ports")
    if node == "primary" and settings["port"] in (ports["dashboard"], ports["gateway"], ports["control"]):
        raise ValueError("Model port collides with a service port; change service_ports.model_base")
    settings["model"] = Path(settings["model_path"]).stem
    if "runtime_path" not in settings:
        settings["runtime_path"] = nodes.deployment_defaults(node, registry.ROOT)["runtime_path"]
    settings.setdefault("gpu_layers", 99)
    settings.setdefault("parallel", 1)
    settings.setdefault("threads", 8)
    settings.setdefault("reasoning_budget", -1)
    settings.setdefault("load_mode", "auto")
    settings.setdefault("cache_ram_mb", 0)
    settings.setdefault("backend", "gpu")
    settings.setdefault("fit", "off")
    settings.setdefault("min_available_ram_mb", 1024)
    return name, settings


def publish(value):
    config = store.configuration(registry.DATABASE, int(value["configuration_id"]))
    alias = value["alias"]
    if not isinstance(alias, str) or not registry.NAME.fullmatch(alias):
        raise ValueError("Invalid alias")
    preset, settings = _profile(config)
    runtime_id = store.save_configuration(registry.DATABASE, settings, config["node"],
                                          config["model_sha256"])
    path = registry.ROOT / "profiles/custom" / (preset + ".json")
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8-sig")) != settings:
            raise RuntimeError("Saved profile differs from the selected configuration")
    else:
        jobs.gateway("profile", {"name": preset, "settings": settings})
    data = registry.load()
    deployment = f"chatlab-{config['id']}"
    if deployment not in data["deployments"]:
        body = {"name": deployment, "profile": preset, "node": config["node"],
                "resource_group": nodes.deployment_defaults(config["node"], registry.ROOT)["resource_groups"][settings["backend"]]}
        if config["node"] == "secondary":
            body["local_port"] = 9300 + config["id"]
        jobs.gateway("deployment", body)
    per_slot = settings["context_size"] // settings["parallel"]
    payload = {"alias": alias, "deployment": deployment,
               "description": value.get("description") or settings["model"],
               "minimum_context": int(value.get("minimum_context", per_slot)),
               "output_limit": int(value.get("output_limit", min(4096, per_slot))),
               "thinking_budget_tokens": int(value.get("thinking_budget_tokens",
                                                        settings["reasoning_budget"]))}
    if value.get("sprite"):
        payload["sprite"] = value["sprite"]
    if value.get("default"):
        payload["default"] = True
    jobs.gateway("alias", payload)
    store.set_deployment_configuration(registry.DATABASE, deployment, runtime_id)
    return {"alias": alias, "deployment": deployment, "configuration_id": runtime_id,
            "tested_configuration_id": config["id"]}


def save_draft(value):
    """Record the exact editor settings used for a run or published alias."""
    node, digest = value["node"], value["model_sha256"]
    settings = value["settings"]
    if not isinstance(settings, dict):
        raise ValueError("Configuration settings must be an object")
    matches = [row for row in store.list_models(registry.DATABASE)
               if row["node"] == node and row["sha256"] == digest and
               row["path"] == settings.get("model_path")]
    if not matches:
        raise ValueError("Import this GGUF on the selected machine first")
    if (type(settings.get("context_size")) is not int or settings["context_size"] < 1024 or
            type(settings.get("parallel", 1)) is not int or settings.get("parallel", 1) < 1 or
            settings["context_size"] < settings.get("parallel", 1) * 1024):
        raise ValueError("Invalid context or parallel slots")
    if "kv_unified_per_slot" in settings:
        per_slot = settings["kv_unified_per_slot"]
        if (settings.get("kv_use_unified") is not True or type(per_slot) is not int or per_slot < 1024 or
                per_slot * settings.get("parallel", 1) != settings["context_size"]):
            raise ValueError("Unified KV per-slot limit must match total context and parallel slots")
    if "kv_use_unified" in settings and type(settings["kv_use_unified"]) is not bool:
        raise ValueError("Unified KV setting must be a checkbox value")
    checkpoints = settings.get("ctx_checkpoints", 8)
    if type(checkpoints) is not int or not 0 <= checkpoints <= 128:
        raise ValueError("Context checkpoints must be 0 to 128 per slot")
    for field in ("runtime_path", "mmproj_path"):
        asset = settings.get(field)
        if asset and (not isinstance(asset, str) or
                      not (registry.ROOT / asset).resolve().is_relative_to(registry.ROOT.resolve())):
            raise ValueError(field + " must stay inside the repository")
    if (type(settings.get("gpu_layers", 99)) is not int or settings.get("gpu_layers", 99) < 0 or
            type(settings.get("threads", 8)) is not int or settings.get("threads", 8) < 1 or
            settings.get("kv_cache_type", "q8_0") not in ("f16", "q8_0", "q4_0")):
        raise ValueError("Invalid runtime settings")
    from cluster_observer import collect, registry as node_registry
    machine = next((spec for spec in node_registry()["nodes"]
                    if ("secondary" if "ssh" in spec else "primary") == node), None)
    if machine is None:
        raise ValueError("Unknown machine")
    logical_cpus = collect(machine)["cpu"]["logical"]
    if settings["threads"] > logical_cpus:
        raise ValueError(f"CPU threads cannot exceed {logical_cpus} on {machine['label']}")
    config_id = store.save_configuration(registry.DATABASE, settings, node, digest)
    return store.configuration(registry.DATABASE, config_id)


def revise_draft(config_id, changes):
    """Save changed chat settings as a new version, keeping prior results intact."""
    if not isinstance(changes, dict) or not changes:
        raise ValueError("Supply a nonempty JSON object of configuration changes")
    previous = store.configuration(registry.DATABASE, config_id)
    settings = dict(previous["settings"])
    for key, entry in changes.items():
        if entry is None:
            settings.pop(key, None)
        else:
            settings[key] = entry
    revised = save_draft({"node": previous["node"],
                          "model_sha256": previous["model_sha256"],
                          "settings": settings})
    return {"previous_configuration_id": previous["id"], "configuration": revised}


def alias_profiles(model_sha256):
    """Resolve live chat aliases for an imported GGUF without copying them into saved trials."""
    locations = {(row["node"], row["path"]) for row in store.list_models(registry.DATABASE)
                 if row["sha256"] == model_sha256}
    if not locations:
        return []
    routes = registry.load()
    profiles = []
    for name, alias in routes["aliases"].items():
        deployment = alias["deployment"]
        row = routes["deployments"][deployment]
        if registry.kind(row) != "chat":
            continue
        if not any(node == row["node"] and Path(path).stem == row["model"]
                   for node, path in locations):
            continue
        settings = manager.current_profile(deployment)
        if (row["node"], settings.get("model_path")) not in locations:
            continue
        profiles.append({"id": "alias:" + name, "alias": name, "node": row["node"],
                         "model_sha256": model_sha256, "settings": settings})
    return profiles


class Handler(BaseHTTPRequestHandler):
    server_version = "AtriumControl/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def _json(self, status, data):
        body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status, message):
        self._json(status, {"error": {"message": message, "type": "control_error"}})

    def _authorized(self):
        if self.client_address[0] != "127.0.0.1":
            return False
        if self.headers.get("Host", "").lower() not in service_ports.loopback_hosts(PORT):
            return False
        expected = "Bearer " + manager.key(manager.ADMIN_KEY)
        return hmac.compare_digest(self.headers.get("Authorization", ""), expected)

    def _input(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("Invalid request length") from error
        if size < 1 or size > MAX_BODY:
            raise ValueError("Request body must be between 1 byte and 3 MiB")
        value = json.loads(self.rfile.read(size))
        if not isinstance(value, dict):
            raise ValueError("Expected JSON object")
        return value

    def _gateway(self, method, path, body=None):
        request = urllib.request.Request(
            GATEWAY + "/internal" + path,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={"Authorization": "Bearer " + manager.key(manager.ADMIN_KEY),
                     "Content-Type": "application/json"})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=2400) as response:
                return self._json(response.status, json.load(response))
        except urllib.error.HTTPError as error:
            return self._json(error.code, json.load(error))

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/health":
            return self._json(200, {"status": "ok", "service": "atrium-control"})
        if not self._authorized():
            return self._error(401, "Operator access required")
        try:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if path.startswith("/control/"):
                return self._gateway("GET", self.path)
            if path == "/overview":
                from dashboard.sessions import snapshot
                return self._json(200, snapshot())
            if path == "/inventory":
                return self._json(200, manager.status())
            if path == "/expert-monitor/targets":
                from gateway import expert_monitor
                return self._json(200, {"targets": expert_monitor.targets()})
            if path == "/expert-monitor/snapshot":
                from gateway import expert_monitor
                alias = query.get("alias", [""])[0]
                layer = int(query.get("layer", ["0"])[0])
                return self._json(200, expert_monitor.snapshot(alias, layer))
            if path == "/expert-debug/snapshot":
                from gateway import expert_debug
                return self._json(200, expert_debug.snapshot(query.get("alias", [""])[0]))
            if path == "/expert-debug/events":
                from gateway import expert_debug
                return self._json(200, expert_debug.events(
                    query.get("alias", [""])[0], int(query.get("since", ["0"])[0])))
            if path == "/lab/files":
                return self._json(200, {"files": catalog.files(query.get("node", ["primary"])[0])})
            if path == "/lab/models":
                return self._json(200, {"models": store.list_models(registry.DATABASE)})
            if path == "/lab/image/deployments":
                return self._json(200, {"deployments": image_jobs.deployments()})
            if path == "/lab/image/baseline":
                return self._json(200, image_jobs.baseline())
            if path == "/lab/image/runs":
                return self._json(200, {"runs": store.image_runs(registry.DATABASE)})
            match = re.fullmatch(r"/lab/image/runs/(\d+)", path)
            if match:
                return self._json(200, store.image_run(registry.DATABASE, int(match[1])))
            match = re.fullmatch(r"/lab/downloads/([a-f0-9]{12})", path)
            if match:
                return self._json(200, downloads.get(match[1]))
            if path == "/lab/configurations":
                model = query.get("model", [None])[0]
                return self._json(200, {"configurations": store.configurations(registry.DATABASE, model),
                                        "aliases": alias_profiles(model) if model else []})
            match = re.fullmatch(r"/lab/configurations/(\d+)", path)
            if match:
                return self._json(200, store.configuration(registry.DATABASE, int(match[1])))
            if path == "/lab/runs":
                selected = query.get("configuration_id", [None])[0]
                return self._json(200, {"runs": store.runs(registry.DATABASE, int(selected) if selected else None)})
            match = re.fullmatch(r"/lab/runs/(\d+)", path)
            if match:
                return self._json(200, store.run(registry.DATABASE, int(match[1])))
            if path == "/lab/icons":
                folder = registry.ROOT / "web/sprites"
                return self._json(200, {"icons": sorted(x.name for x in folder.glob("*.png"))})
            return self._error(404, "Unknown endpoint")
        except (ValueError, KeyError, FileNotFoundError) as error:
            return self._error(400, str(error))
        except (OSError, RuntimeError) as error:
            return self._error(503, str(error))

    def do_POST(self):
        if not self._authorized():
            return self._error(401, "Operator access required")
        path = urllib.parse.urlsplit(self.path).path
        try:
            value = self._input()
            if path.startswith("/control/"):
                return self._gateway("POST", path, value)
            if path == "/expert-debug/mode":
                from gateway import expert_debug
                return self._json(200, expert_debug.set_mode(
                    value.get("alias"), value.get("viewer"), value.get("mode")))
            if path == "/expert-debug/suspend":
                from gateway import expert_debug
                return self._json(200, expert_debug.suspend(
                    value.get("alias"), value.get("suspended")))
            if path == "/lab/models/import":
                model = catalog.identify(value["node"], value["name"])
                if not model["metadata"].get("advertised_context"):
                    raise ValueError("This GGUF has no chat context; choose a chat model")
                store.add_model(registry.DATABASE, model["sha256"], model["size_bytes"],
                                model["metadata"], model["node"], model["path"])
                return self._json(200, model)
            if path == "/lab/models/download":
                return self._json(202, downloads.start(value["node"], value["url"], value["name"]))
            if path == "/lab/configurations":
                return self._json(201, save_draft(value))
            match = re.fullmatch(r"/lab/configurations/(\d+)/revise", path)
            if match:
                return self._json(201, revise_draft(int(match[1]), value.get("changes")))
            match = re.fullmatch(r"/lab/configurations/(\d+)/delete", path)
            if match:
                return self._json(200, store.delete_configuration(registry.DATABASE, int(match[1])))
            if path == "/lab/benchmarks":
                if "settings" in value and jobs.running_on(value["node"]):
                    raise RuntimeError("A test is already running on this machine")
                config = (save_draft(value) if "settings" in value else
                          store.configuration(registry.DATABASE, int(value["configuration_id"])))
                return self._json(202, jobs.start(config["id"], value["kind"],
                                                  value.get("options", {})))
            if path == "/lab/image/benchmarks":
                return self._json(202, image_jobs.start(value))
            match = re.fullmatch(r"/lab/image/runs/(\d+)/cancel", path)
            if match:
                return self._json(200, image_jobs.cancel(int(match[1])))
            match = re.fullmatch(r"/lab/runs/(\d+)/cancel", path)
            if match:
                return self._json(200, jobs.cancel(int(match[1])))
            if path == "/lab/publish":
                if "settings" in value:
                    value["configuration_id"] = save_draft(value)["id"]
                return self._json(200, publish(value))
            if path == "/lab/icons":
                name = value["name"]
                if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]*\.png", name):
                    raise ValueError("Invalid icon filename")
                image = base64.b64decode(value["png_base64"], validate=True)
                if not image.startswith(b"\x89PNG\r\n\x1a\n") or len(image) > 2 * 1024 * 1024:
                    raise ValueError("Icon must be a PNG under 2 MiB")
                target = registry.ROOT / "web/sprites" / name
                with target.open("xb") as stream:
                    stream.write(image)
                return self._json(201, {"icon": name})
            return self._error(404, "Unknown endpoint")
        except (ValueError, KeyError, TypeError, FileNotFoundError) as error:
            return self._error(400, str(error))
        except FileExistsError as error:
            return self._error(409, str(error))
        except store.ConfigurationInUseError as error:
            return self._error(409, str(error))
        except (OSError, RuntimeError, urllib.error.URLError) as error:
            return self._error(503, str(error))


def serve():
    registry.load()
    store.interrupt_image_runs(registry.DATABASE)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    serve()
