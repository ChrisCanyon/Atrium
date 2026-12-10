"""Loopback OpenAI-compatible gateway with stable capability aliases."""

from . import nodes

import hmac
import copy
import http.client
import json
import socket
import logging
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

from . import manager, registry, request_metrics, request_lifecycle, service_ports

HOST, PORT = service_ports.HOST, service_ports.load()["gateway"]
LOCAL_HOSTS = service_ports.loopback_hosts(PORT)
LOCAL_ORIGINS = {"http://" + host for host in LOCAL_HOSTS}
MAX_REQUEST = 16 * 1024 * 1024
MAX_IMAGE_RESPONSE = 128 * 1024 * 1024


class GatewayHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # Exception messages/tracebacks can echo malformed request values.
        # Operational failures are counted without retaining those values.
        logging.error("Unhandled gateway connection failure")


class Handler(BaseHTTPRequestHandler):
    server_version = "AtriumGateway/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        # Never log prompts, query strings, or Authorization headers.
        pass

    def _json(self, code, value, *, extra_headers=None):
        body = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code, message):
        self._json(code, {"error": {"message": message, "type": "gateway_error"}})

    def _resource_error(self, alias, error, streaming=False):
        request_lifecycle.record_error(alias, error)
        body = {"error": {"message": str(error), "type": "resource_error",
                          "code": error.code, "retry_after_seconds": 10}}
        if streaming:
            self.wfile.write(b'data: ' + json.dumps(body).encode() + b'\n\ndata: [DONE]\n\n')
            self.wfile.flush()
        else:
            self._json(error.status, body, extra_headers={'Retry-After': '10'})

    def _auth(self, admin=False):
        expected = manager.key(manager.ADMIN_KEY if admin else manager.CLIENT_KEY)
        supplied = self.headers.get("Authorization", "")
        if hmac.compare_digest(supplied.encode('utf-8'), ("Bearer " + expected).encode('utf-8')):
            self.client_name = 'gateway-internal'
            request_lifecycle.identify_client(self.client_name)
            return True
        self.client_name = None
        if not admin and supplied.startswith('Bearer '):
            from . import client_keys
            self.client_name = client_keys.authenticate(manager.ROOT, supplied[7:])
        if self.client_name is not None:
            request_lifecycle.identify_client(self.client_name)
        return self.client_name is not None

    def _local_control(self):
        host = self.headers.get("Host", "").lower()
        origin = self.headers.get("Origin")
        return (self.client_address[0] == "127.0.0.1" and
                host in LOCAL_HOSTS and (origin is None or origin in LOCAL_ORIGINS))

    def _input(self):
        try:
            count = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Invalid request length")
        if not 0 < count <= MAX_REQUEST:
            raise ValueError("Request must be 1 byte to 16 MiB")
        value = json.loads(self.rfile.read(count))
        if not isinstance(value, dict):
            raise ValueError("Expected a JSON object")
        return value

    def do_GET(self):
        raw_path = self.path.split("?", 1)[0]
        internal = raw_path.startswith("/internal/control/")
        path = raw_path.removeprefix("/internal") if internal else raw_path
        if path == "/health":
            return self._json(200, {"status": "ok", "service": "atrium-gateway"})
        if path.startswith("/control/") and not internal:
            return self._error(404, "Unknown endpoint")
        if not self._auth(admin=internal):
            return self._error(401, "Authentication required")
        if internal and not self._local_control():
            return self._error(403, "Local control only")
        if path == '/v1/client':
            return self._json(200, {'name': self.client_name, 'queue_policy': 'round-robin', 'queue_timeout_seconds': None})
        if path == '/control/clients':
            from . import client_keys
            return self._json(200, {'clients': client_keys.listing(manager.ROOT)})
        if path in ("/v1/models", "/v1/inventory"):
            data = registry.load()
            observed = manager.status()["deployments"]
            from . import load_times
            measured_loads = load_times.summaries(data["deployments"])
            def alias_meta(name, alias):
                rows = [(deployment, data["deployments"][deployment])
                        for deployment in registry.candidates(alias)]
                loaded = [deployment for deployment, _ in rows if observed[deployment]["ready"]]
                return {"id": name, "label": registry.label(name, alias),
                        **{field: alias[field] for field in ("intelligence_index", "intelligence_estimated",
                            "intelligence_source", "speed_start_tps", "speed_end_tps", "speed_basis",
                            "speed_source") if field in alias},
                        "sprite": alias.get("sprite"),
                        "description": alias.get("description", ""),
                        "supports_edit": alias.get("supports_edit", False),
                        "supports_prompt_enhancement": alias.get("supports_prompt_enhancement", False),
                        "kind": registry.kind(rows[0][1]), "minimum_context": alias.get("minimum_context"),
                        "configured_context": rows[0][1].get("context"), "default_for": alias.get("default_for", []),
                        "thinking_budget_tokens": alias.get("thinking_budget_tokens"),
                        "reasoning_effort_aliases": rows[0][1].get("reasoning_effort_aliases", {}),
                        "reasoning_budget_by_effort": rows[0][1].get("reasoning_budget_by_effort", {}),
                        "eligible_nodes": [row["node"] for _, row in rows],
                        "load_time_by_deployment": {deployment: measured_loads[deployment]
                                                    for deployment, _ in rows},
                        **measured_loads[rows[0][0]],
                        "active_deployments": loaded, "ready": bool(loaded)}
            if path == "/v1/inventory":
                return self._json(200, {"aliases": [
                    alias_meta(name, alias)
                    for name, alias in data["aliases"].items()]})
            return self._json(200, {"object": "list", "data": [
                {"id": name, "object": "model", "owned_by": "atrium",
                 "meta": {"alias": name, **{key: value for key, value in alias_meta(name, alias).items() if key != "id"}}}
                for name, alias in data["aliases"].items()]})
        if path == "/control/status" and self._local_control():
            return self._json(200, manager.status())
        if path == "/control/request-metrics" and self._local_control():
            return self._json(200, request_metrics.snapshot())
        if path == "/control/request-status" and self._local_control():
            return self._json(200, request_lifecycle.snapshot())
        if path == "/control/aliases" and self._local_control():
            data = registry.load()
            return self._json(200, {"aliases": data["aliases"],
                                    "kinds": {name: registry.kind(data["deployments"][row["deployment"]])
                                              for name, row in data["aliases"].items()}})
        if path == "/control/profile-template" and self._local_control():
            name = parse_qs(urlsplit(self.path).query).get("deployment", [""])[0]
            try:
                return self._json(200, manager.current_profile(name))
            except (KeyError, ValueError, OSError, RuntimeError):
                return self._error(404, "Profile template unavailable")
        if path == "/control/service-profile" and self._local_control():
            name = parse_qs(urlsplit(self.path).query).get("deployment", [""])[0]
            try:
                from . import image_process
                row = registry.load()["deployments"][name]
                if row["manager"] not in ("image-process", "service-process"):
                    raise ValueError("Not a managed service")
                return self._json(200, image_process.profile(row))
            except (KeyError, ValueError, OSError):
                return self._error(404, "Image service profile unavailable")
        return self._error(404, "Unknown endpoint")

    def do_POST(self):
        raw_path = self.path.split("?", 1)[0]
        control = raw_path.startswith("/internal/control/")
        path = raw_path.removeprefix("/internal") if control else raw_path
        if path.startswith("/control/") and not control:
            return self._error(404, "Unknown endpoint")
        if not self._auth(admin=control):
            return self._error(401, "Authentication required")
        if control and not self._local_control():
            return self._error(403, "Local control only")
        try:
            if path == "/v1/audio/transcriptions":
                return self._transcribe()
            value = self._input()
            if path == "/v1/chat/completions":
                return self._chat(value)
            if path == "/v1/images/generations":
                return self._image(value)
            if path == "/v1/images/edits":
                return self._image(value, edit=True)
            if path == "/v1/audio/speech":
                return self._speech(value)
            if path == '/control/client-key':
                from . import client_keys
                return self._json(200, client_keys.issue(manager.ROOT, value.get('name')))
            if path == '/control/client-key-revoke':
                from . import client_keys
                return self._json(200, client_keys.revoke(manager.ROOT, value.get('name')))
            if path == "/control/load":
                data = registry.load()
                name = manager.select_alias(value.get("alias"), data, node=value.get("node"))
                return self._json(200, {"ready": True, "deployment": name, "node": data["deployments"][name]["node"]})
            if path == "/control/unload":
                return self._json(200, manager.unload_alias(value.get("alias"), node=value.get("node")))
            if path == "/control/lab-acquire":
                return self._json(200, manager.lab_acquire(value.get("node")))
            if path == "/control/lab-release":
                return self._json(200, manager.lab_release(value.get("node")))
            if path == "/control/alias":
                return self._alias(value)
            if path == "/control/delete-alias":
                return self._delete_alias(value)
            if path == "/control/delete-deployment":
                return self._delete_deployment(value)
            if path == "/control/profile":
                return self._profile(value)
            if path == "/control/deployment":
                return self._deployment_register(value)
            if path == "/control/external-service":
                return self._external_service(value)
            if path == "/control/service":
                return self._service(value)
            if path == "/control/resources":
                return self._resources(value)
            if path == "/control/reasoning-efforts":
                return self._reasoning_efforts(value)
            if path == "/control/deployment-port":
                return self._deployment_port(value)
            if path == "/control/test-profile":
                from .profile_test import run
                return self._json(200, run(value.get("deployment"), value.get("profile"), value.get("max_tokens", 256)))
            if path == "/control/lease":
                return self._json(200, manager.lease_secondary(value["alias"], value["owner"]))
            if path == "/control/activate":
                result = manager.activate_profile(value["deployment"], value["profile"])
                from . import openchamber_config, openchamber_reload
                openchamber_config.refresh_installed()
                openchamber_reload.schedule()
                return self._json(200, result)
            return self._error(404, "Unknown endpoint")
        except (ValueError, KeyError, TypeError) as error:
            return self._error(400, str(error))
        except request_lifecycle.ResourceWaitTimeout as error:
            candidate = value.get('alias') or value.get('model')
            alias = candidate if isinstance(candidate, str) and registry.NAME.fullmatch(candidate) else 'operator'
            return self._resource_error(alias, error)
        except (RuntimeError, FileExistsError) as error:
            return self._error(409, str(error))
        except (OSError, socket.timeout, http.client.HTTPException):
            return self._error(502, "Backend unavailable")

    def _deployment(self, value):
        name = value.get("alias")
        data = registry.load()
        if name not in data["aliases"]:
            raise ValueError("Unknown alias")
        return data["aliases"][name]["deployment"]

    def _external_service(self, value):
        name, node, kind = value.get("name"), value.get("node"), value.get("kind")
        url, model, group = value.get("base_url"), value.get("model"), value.get("resource_group")
        if (not isinstance(name, str) or not registry.NAME.fullmatch(name) or
                node not in ("primary", "secondary") or kind not in registry.KINDS or
                not isinstance(url, str) or not isinstance(model, str) or
                not isinstance(group, str) or not registry.GROUP.fullmatch(group)):
            raise ValueError("Invalid external service configuration")
        data = registry.load()
        existing = data["deployments"].get(name)
        if existing and existing["manager"] != "external":
            raise ValueError("A managed deployment already uses this name")
        if manager.ACTIVE.get(name, 0):
            raise RuntimeError("Service has active gateway requests")
        if any(other_name != name and row["base_url"] == url for other_name, row in data["deployments"].items()):
            raise ValueError("Endpoint already registered")
        row = {"node": node, "manager": "external", "kind": kind, "model": model,
               "base_url": url, "resource_group": group}
        if kind != "chat":
            adapter = value.get("adapter", "sprite" if kind == "image-generation" else registry.SERVICE_ADAPTERS[kind])
            if adapter not in (("sprite", "sdcpp", "comfy") if kind == "image-generation" else (registry.SERVICE_ADAPTERS[kind],)):
                raise ValueError("Service adapter does not match capability")
            row["adapter"] = adapter
        if kind == "chat":
            row["context"] = value.get("context")
        required = value.get("ram_required_mb")
        if required is not None:
            row["ram_required_mb"] = required
        elif existing and "ram_required_mb" in existing:
            row["ram_required_mb"] = existing["ram_required_mb"]
        row["exclusive_node"] = value.get("exclusive_node", existing.get("exclusive_node", False) if existing else False)
        data["deployments"][name] = row
        registry.save(data)
        return self._json(200 if existing else 201, {"saved": True, "deployment": name})

    def _service(self, value):
        import re
        name, node = value.get("name"), value.get("node")
        kind = value.get("kind")
        adapter = value.get("adapter", registry.SERVICE_ADAPTERS.get(kind))
        settings = value.get("profile")
        if (not isinstance(name, str) or not registry.NAME.fullmatch(name) or node not in ("primary", "secondary") or
                kind not in registry.KINDS or kind == "chat" or
                adapter not in (("sdcpp", "sprite", "comfy") if kind == "image-generation" else (registry.SERVICE_ADAPTERS[kind],)) or
                not isinstance(settings, dict) or not isinstance(value.get("model"), str) or not value["model"] or
                not isinstance(value.get("resource_group"), str) or not registry.GROUP.fullmatch(value["resource_group"]) or
                not isinstance(value.get("base_url"), str) or
                not re.fullmatch(r"http://127\.0\.0\.1:\d{4,5}", value["base_url"])):
            raise ValueError("Invalid managed service configuration")
        from . import image_process
        expected_node = nodes.identity(node, registry.ROOT)
        settings = dict(settings, node_id=expected_node)
        if (not isinstance(settings.get("working_directory"), str) or not settings["working_directory"] or
                not isinstance(settings.get("executable"), str) or not settings["executable"] or
                not isinstance(settings.get("arguments"), list) or not settings["arguments"] or
                any(not isinstance(arg, str) or not arg for arg in settings["arguments"]) or
                type(settings.get("port")) is not int or not 1024 <= settings["port"] <= 65535):
            raise ValueError("Invalid service launch profile")
        if node == "primary" and value["base_url"] != f"http://127.0.0.1:{settings['port']}":
            raise ValueError("Local endpoint must match the service port")
        data = registry.load()
        existing = data["deployments"].get(name)
        if existing and existing["manager"] not in ("external", "image-process", "service-process"):
            raise ValueError("A chat deployment already uses this name")
        if existing and (manager.ready(existing) or manager.ACTIVE.get(name, 0)):
            raise RuntimeError("Unload the existing service before changing its launch settings")
        if existing and existing["manager"] in ("image-process", "service-process") and image_process.action("status", name, existing)["instance"]:
            raise RuntimeError("Unload the existing service process before changing its launch settings")
        if any(other_name != name and row["base_url"] == value["base_url"] for other_name, row in data["deployments"].items()):
            raise ValueError("Endpoint already registered")
        row = {"node": node, "kind": kind, "model": value["model"], "adapter": adapter,
               "base_url": value["base_url"], "manager": "service-process",
               "resource_group": value["resource_group"],
               "profile": f"state/service-profiles/{name}.json"}
        if value.get("ram_required_mb") is not None:
            row["ram_required_mb"] = value["ram_required_mb"]
        for field in ("vram_required_mb", "latency_ms"):
            if value.get(field) is not None:
                row[field] = value[field]
        row["exclusive_node"] = value.get("exclusive_node", False)
        path = registry.ROOT / row["profile"]
        path.parent.mkdir(parents=True, exist_ok=True)
        previous = path.read_text(encoding="utf-8") if path.exists() else None
        path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
        data["deployments"][name] = row
        try:
            registry.save(data)
        except Exception:
            if previous is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(previous, encoding="utf-8")
            raise
        return self._json(200 if existing else 201, {"saved": True, "deployment": name})

    def _alias(self, value):
        allowed = {"alias", "previous_alias", "deployment", "description", "minimum_context",
                   "output_limit", "thinking_budget_tokens", "openchamber_tools", "default",
                   "alternates", "default_for", "sprite", "intelligence_index",
                   "intelligence_estimated", "intelligence_source", "speed_start_tps",
                   "speed_end_tps", "speed_basis", "speed_source", "supports_edit",
                   "supports_prompt_enhancement"}
        unknown = set(value) - allowed
        if unknown:
            raise ValueError("Unknown alias fields: " + ", ".join(sorted(unknown)))
        name = value.get("alias")
        previous = value.get("previous_alias", name)
        data = registry.load()
        original = copy.deepcopy(data)
        prior = data["aliases"].get(previous, {})
        deployment = value.get("deployment", prior.get("deployment"))
        if (not isinstance(name, str) or not registry.NAME.fullmatch(name) or
                not isinstance(previous, str) or not registry.NAME.fullmatch(previous) or
                deployment not in data["deployments"]):
            raise ValueError("Invalid alias or deployment")
        if previous != name and (previous not in data["aliases"] or name in data["aliases"]):
            raise ValueError("Alias rename source is missing or destination already exists")
        kind = registry.kind(data["deployments"][deployment])
        if prior and registry.kind(data["deployments"][prior["deployment"]]) != kind:
            prior = {"description": prior.get("description")}
        minimum = value.get("minimum_context", prior.get("minimum_context", 8192)) if kind == "chat" else None
        if kind == "chat" and (not isinstance(minimum, int) or minimum < 1024 or minimum > data["deployments"][deployment]["context"]):
            raise ValueError("Deployment cannot satisfy alias context")
        description = value.get("description", prior.get("description"))
        if not isinstance(description, str) or not 1 <= len(description) <= 500:
            raise ValueError("Description must be 1 to 500 characters")
        output = value.get("output_limit", prior.get("output_limit", min(4096, data["deployments"][deployment].get("context", 4096))))
        if kind == "chat" and (type(output) is not int or output < 1 or output > data["deployments"][deployment]["context"]):
            raise ValueError("Invalid output limit")
        budget = value.get("thinking_budget_tokens", prior.get("thinking_budget_tokens"))
        if budget is not None and (kind != "chat" or type(budget) is not int or
                                   not (budget == -1 or 0 <= budget <= data["deployments"][deployment]["context"])):
            raise ValueError("Invalid thinking budget")
        openchamber_tools = value.get("openchamber_tools", prior.get("openchamber_tools", True))
        if kind == "chat" and type(openchamber_tools) is not bool:
            raise ValueError("Invalid OpenChamber tool setting")
        default = value.get("default", prior.get("default", False))
        if type(default) is not bool:
            raise ValueError("Invalid default alias flag")
        if default:
            for row in data["aliases"].values():
                row.pop("default", None)
        if previous != name:
            del data["aliases"][previous]
        data["aliases"][name] = {"description": description, "deployment": deployment}
        alternates = value.get("alternates", prior.get("alternates", []))
        defaults = value.get("default_for", prior.get("default_for", []))
        if alternates:
            data["aliases"][name]["alternates"] = alternates
        if defaults:
            data["aliases"][name]["default_for"] = defaults
        if minimum is not None:
            data["aliases"][name]["minimum_context"] = minimum
            data["aliases"][name]["output_limit"] = output
        if budget is not None:
            data["aliases"][name]["thinking_budget_tokens"] = budget
        if kind == "chat":
            data["aliases"][name]["openchamber_tools"] = openchamber_tools
        if kind == "image-generation" and value.get("supports_edit", prior.get("supports_edit", False)):
            data["aliases"][name]["supports_edit"] = True
        if kind == "image-generation" and value.get("supports_prompt_enhancement", prior.get("supports_prompt_enhancement", False)):
            data["aliases"][name]["supports_prompt_enhancement"] = True
        if default:
            data["aliases"][name]["default"] = True
        for field in ("sprite", "intelligence_index", "intelligence_estimated", "intelligence_source",
                      "speed_start_tps", "speed_end_tps", "speed_basis", "speed_source"):
            entry = value.get(field, prior.get(field))
            if entry is not None and entry != "":
                data["aliases"][name][field] = entry
        registry.save(data)
        try:
            from . import openchamber_config, openchamber_reload
            openchamber_config.refresh_installed()
            openchamber_reload.schedule()
        except Exception:
            registry.save(original)
            openchamber_config.refresh_installed()
            raise
        return self._json(200, {"saved": True, "alias": name, "openchamber_refresh": "automatic"})

    def _delete_alias(self, value):
        name = value.get("alias")
        if not isinstance(name, str) or not registry.NAME.fullmatch(name):
            raise ValueError("Invalid alias")
        with registry.LOCK:
            data = registry.load()
            original = copy.deepcopy(data)
            if name not in data["aliases"]:
                raise ValueError("Unknown alias")
            del data["aliases"][name]
            registry.save(data)
            try:
                from . import openchamber_config, openchamber_reload
                openchamber_config.refresh_installed()
                openchamber_reload.schedule()
            except Exception:
                registry.save(original)
                openchamber_config.refresh_installed()
                raise
        return self._json(200, {"deleted": True, "alias": name, "openchamber_refresh": "automatic"})

    def _delete_deployment(self, value):
        name = value.get("deployment")
        if not isinstance(name, str) or not registry.NAME.fullmatch(name):
            raise ValueError("Invalid deployment")
        with registry.LOCK:
            data = registry.load()
            if name not in data["deployments"]:
                raise ValueError("Unknown deployment")
            for alias, row in data["aliases"].items():
                if name in registry.candidates(row):
                    raise RuntimeError("Deployment is still used by alias " + alias)
            row = data["deployments"][name]
            if manager.ACTIVE.get(name, 0) or manager.ready(row):
                raise RuntimeError("Unload the deployment before deleting it")
            if row["manager"] in ("image-process", "service-process"):
                from . import image_process
                if image_process.action("status", name, row)["instance"]:
                    raise RuntimeError("Stop the service process before deleting it")
            del data["deployments"][name]
            registry.save(data)
            profile = row.get("profile", "")
            if profile.startswith("state/service-profiles/") or profile.startswith("state/image-services/"):
                (registry.ROOT / profile).unlink(missing_ok=True)
        return self._json(200, {"deleted": True, "deployment": name})

    def _profile(self, value):
        # Save a named, validated preset. Activation is a separate guarded step.
        name, source = value.get("name"), value.get("settings")
        if not isinstance(name, str) or not registry.NAME.fullmatch(name) or not isinstance(source, dict):
            raise ValueError("Invalid profile")
        from . import runtime_adapters
        runtime_adapters.validate_profile(source, registry.ROOT)
        source["model"] = Path(source["model_path"]).stem
        from control import store
        from . import nodes
        node = nodes.role_for_id(source["node_id"], registry.ROOT)
        store.save_named_profile(registry.DATABASE, name, source, node)
        path = store.materialize_profile(registry.DATABASE, name, registry.ROOT)
        return self._json(201, {"saved": True, "profile": path.relative_to(registry.ROOT).as_posix()})

    def _deployment_register(self, value):
        name, preset, group = value.get("name"), value.get("profile"), value.get("resource_group")
        node = value.get("node", "primary")
        if not isinstance(name, str) or not registry.NAME.fullmatch(name):
            raise ValueError("Deployment name must be 2-64 lowercase letters, digits or hyphens, starting with a letter")
        if not isinstance(preset, str) or not registry.NAME.fullmatch(preset):
            raise ValueError("Profile must be the name of a profile saved with save-profile, not a file path")
        if not isinstance(group, str) or not registry.GROUP.fullmatch(group):
            raise ValueError("Resource group must be 2-64 lowercase letters, digits or hyphens")
        profile = registry.ROOT / "profiles/custom" / (preset + ".json")
        if not profile.is_file():
            raise ValueError("Saved profile not found")
        settings = json.loads(profile.read_text(encoding="utf-8-sig"))
        settings["model"] = Path(settings["model_path"]).stem
        if node not in ("primary", "secondary") or settings.get("host") != "127.0.0.1":
            raise ValueError("A primary or secondary loopback profile is required")
        expected_node = nodes.identity(node, registry.ROOT)
        if settings.get("node_id") != expected_node:
            raise ValueError("Profile node identity mismatch")
        if node == "secondary" and settings.get("backend", "gpu") not in ("cpu", "gpu"):
            raise ValueError("Unsupported secondary backend")
        port = settings.get("port")
        if type(port) is not int or not 1024 <= port <= 65535 or (node == "secondary" and port == 8011):
            raise ValueError("Invalid profile port")
        local_port = port if node == "primary" else value.get("local_port")
        if type(local_port) is not int or not 1024 <= local_port <= 65535:
            raise ValueError("Secondary deployment needs a unique local tunnel port")
        required = value.get("ram_required_mb")
        if "ram_required_mb" in value and required is not None and (type(required) is not int or required < 256):
            raise ValueError("Measured RAM requirement must be at least 256 MiB")
        exclusive = value.get("exclusive_node", False)
        if type(exclusive) is not bool:
            raise ValueError("Invalid exclusive-node setting")
        slots, total = settings.get("parallel", 1), settings.get("context_size")
        if not isinstance(slots, int) or slots < 1 or not isinstance(total, int) or total < 1024 * slots:
            raise ValueError("Invalid parallel context")
        data = registry.load()
        if name in data["deployments"] or any(row["base_url"].endswith(":" + str(local_port)) for row in data["deployments"].values()):
            raise ValueError("Deployment or port already registered")
        if node == "secondary":
            for row in data["deployments"].values():
                if row["manager"] == "secondary-local":
                    other = json.loads((registry.ROOT / row["profile"]).read_text(encoding="utf-8-sig"))
                    if other["port"] == port:
                        raise ValueError("Secondary loopback port already registered")
        data["deployments"][name] = {
            "node": node, "model": settings["model"], "base_url": "http://127.0.0.1:" + str(local_port),
            "key_file": "state/model-api-key.txt" if node == "primary" else "state/remote-starter-api-key.txt",
            "manager": "local" if node == "primary" else "secondary-local",
            "profile": profile.relative_to(registry.ROOT).as_posix(),
            "context": total // slots, "resource_group": group, "exclusive_node": exclusive}
        if required is not None:
            data["deployments"][name]["ram_required_mb"] = required
        registry.save(data)
        return self._json(201, {"registered": True, "deployment": name})

    def _resources(self, value):
        name = value.get("deployment")
        data = registry.load()
        if name not in data["deployments"]:
            raise ValueError("Unknown deployment")
        required = value.get("ram_required_mb")
        if required is not None and (type(required) is not int or required < 256):
            raise ValueError("Measured RAM requirement must be at least 256 MiB")
        exclusive = value.get("exclusive_node")
        if type(exclusive) is not bool:
            raise ValueError("Invalid exclusive-node setting")
        row = data["deployments"][name]
        if "ram_required_mb" in value:
            if required is None:
                row.pop("ram_required_mb", None)
            else:
                row["ram_required_mb"] = required
        row["exclusive_node"] = exclusive
        registry.save(data)
        return self._json(200, {"saved": True, "deployment": name})

    def _reasoning_efforts(self, value):
        """Save per-deployment effort mappings in the registry's live source of truth."""
        name, changes = value.get("deployment"), value.get("changes")
        if (not isinstance(changes, dict) or not changes or
                set(changes) - {"reasoning_effort_aliases", "reasoning_budget_by_effort"}):
            raise ValueError("Provide reasoning effort mappings or budget defaults")
        with registry.LOCK:
            data = registry.load()
            if name not in data["deployments"] or registry.kind(data["deployments"][name]) != "chat":
                raise ValueError("Choose a chat deployment")
            row = data["deployments"][name]
            for field, setting in changes.items():
                if setting is None:
                    row.pop(field, None)
                else:
                    row[field] = setting
            registry.save(data)
        return self._json(200, {"saved": True, "deployment": name,
                                "reasoning_effort_aliases": row.get("reasoning_effort_aliases", {}),
                                "reasoning_budget_by_effort": row.get("reasoning_budget_by_effort", {})})

    def _deployment_port(self, value):
        name, port = value.get("deployment"), value.get("local_port")
        data = registry.load()
        if name not in data["deployments"] or data["deployments"][name]["manager"] != "secondary-local":
            raise ValueError("Unknown secondary CPU deployment")
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("Invalid local tunnel port")
        row = data["deployments"][name]
        if manager.ready(row) or manager._is_owned(name, row):
            raise RuntimeError("Unload the deployment before changing its tunnel port")
        from . import remote
        if remote._tunnel_record(name).exists():
            remote.stop_tunnel(name, row)
        if any(other["base_url"] == f"http://127.0.0.1:{port}" for other in data["deployments"].values()):
            raise ValueError("Local tunnel port already registered")
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                raise ValueError("Local tunnel port is already in use") from None
        row["base_url"] = f"http://127.0.0.1:{port}"
        registry.save(data)
        return self._json(200, {"saved": True, "deployment": name, "local_port": port})

    def _chat(self, value):
        alias = value.get("model")
        data = registry.load()
        if alias not in data["aliases"] or not isinstance(value.get("messages"), list):
            raise ValueError("Unknown model or missing messages")
        first = data["deployments"][data["aliases"][alias]["deployment"]]
        if registry.kind(first) not in ("chat", "vision"):
            raise ValueError("Alias does not support chat")
        if registry.kind(first) == "vision" and not any(
                isinstance(message.get("content"), list) and any(
                    part.get("type") == "image_url" for part in message["content"] if isinstance(part, dict))
                for message in value["messages"] if isinstance(message, dict)):
            raise ValueError("Vision request needs an image_url message part")
        name = None
        connection = None
        headers_sent = False
        guard = request_lifecycle.ClientConnection(self.connection, self.client_name)
        guard.start()
        try:
            guard.monitor(alias, request_lifecycle.limits(manager.ROOT))
            name = manager.select_alias(alias, data, reserve=True)
            request_lifecycle.check_cancelled()
            row = data["deployments"][name]
            progress_row = dict(row, deployment_id=name)
            adapter = manager.runtime_adapters.for_row(row, manager.ROOT)
            probe = getattr(adapter, 'progress', None)
            guard.watch_progress((lambda: probe(progress_row, manager._backend_io())) if probe else None)
            forwarded = dict(value, model=row["model"])
            if (data["aliases"][alias].get("openchamber_tools") is False and
                    self.headers.get("X-Atrium-Tool-Mode") == "none"):
                for field in ("tools", "tool_choice", "parallel_tool_calls", "functions", "function_call"):
                    forwarded.pop(field, None)
            budget = data["aliases"][alias].get("thinking_budget_tokens")
            if budget is not None:
                forwarded.setdefault("thinking_budget_tokens", budget)
            effort = forwarded.get("reasoning_effort")
            if isinstance(effort, str) and effort in row.get("reasoning_effort_aliases", {}):
                forwarded["reasoning_effort"] = row["reasoning_effort_aliases"][effort]
            if (isinstance(effort, str) and "thinking_budget_tokens" not in value and
                    effort in row.get("reasoning_budget_by_effort", {})):
                forwarded["thinking_budget_tokens"] = row["reasoning_budget_by_effort"][effort]
            body = json.dumps(forwarded, ensure_ascii=False).encode("utf-8")
            target = urlsplit(row["base_url"])
            connection = http.client.HTTPConnection(target.hostname, target.port, timeout=1800)
            connection.connect()
            guard.bind(connection.sock)
            headers = {"Content-Type": "application/json"}
            if row.get("key_file"):
                headers["Authorization"] = "Bearer " + manager._backend_key(row)
            connection.request("POST", "/v1/chat/completions", body, headers)
            response = connection.getresponse()
            self.close_connection = True
            measured = None
            def send_headers():
                self.send_response(response.status)
                self.send_header("Content-Type", response.getheader("Content-Type", "application/json"))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
            if value.get("stream"):
                send_headers()
                headers_sent = True
                while line := response.readline():
                    if line.startswith(b"data: ") and line.strip() != b"data: [DONE]":
                        try:
                            event = json.loads(line[6:])
                            if isinstance(event, dict) and isinstance(event.get("timings"), dict):
                                measured = event
                            if isinstance(event, dict) and any(
                                    any((choice.get('delta') or {}).get(key) for key in ('content', 'reasoning_content', 'tool_calls'))
                                    for choice in event.get('choices', []) if isinstance(choice, dict)):
                                guard.progress()
                            if isinstance(event, dict) and "model" in event:
                                event["model"] = alias
                                line = b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\n"
                        except (ValueError, UnicodeDecodeError):
                            pass
                    self.wfile.write(line)
                    self.wfile.flush()
            else:
                content = response.read(16 * 1024 * 1024 + 1)
                request_lifecycle.check_cancelled()
                guard.progress()
                if len(content) > 16 * 1024 * 1024:
                    return
                try:
                    result = json.loads(content)
                    measured = result
                    if isinstance(result, dict) and "model" in result:
                        result["model"] = alias
                        content = json.dumps(result, ensure_ascii=False).encode()
                except ValueError:
                    pass
                send_headers()
                headers_sent = True
                self.wfile.write(content)
            if value.get('stream'):
                request_lifecycle.check_cancelled()
            if 200 <= response.status < 300:
                request_metrics.record(name, measured)
        except (request_lifecycle.ResourceWaitTimeout, OSError, http.client.HTTPException) as error:
            failure = guard.failure or (error if isinstance(error, request_lifecycle.ResourceWaitTimeout) else None)
            if failure:
                try:
                    self._resource_error(alias, failure, streaming=headers_sent)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            elif not headers_sent and not guard.cancelled.is_set():
                try:
                    self._resource_error(alias, request_lifecycle.BackendUnavailable(
                        'Worker connection failed before a response. Check worker availability and system resources.'))
                except (BrokenPipeError, ConnectionResetError):
                    pass
        finally:
            guard.close()
            if connection:
                connection.close()
            if name:
                manager.end(name)

    def _image(self, value, edit=False):
        alias = value.get("model")
        data = registry.load()
        if alias not in data["aliases"]:
            raise ValueError("Unknown image alias")
        first = data["deployments"][data["aliases"][alias]["deployment"]]
        if registry.kind(first) != "image-generation":
            raise ValueError("Alias does not support image generation")
        if not isinstance(value.get("prompt"), str) or not value["prompt"]:
            raise ValueError("Image prompt is required")
        if "enhance_prompt" in value:
            if type(value["enhance_prompt"]) is not bool:
                raise ValueError("enhance_prompt must be true or false")
        if edit:
            if not data["aliases"][alias].get("supports_edit"):
                raise ValueError("Alias does not support image editing")
            if not isinstance(value.get("image_b64"), str) or not value["image_b64"]:
                raise ValueError("Image input is required")
        name = None
        connection = None
        try:
            name = manager.select_alias(alias, data, reserve=True)
            row = data["deployments"][name]
            forwarded = dict(value, model=row["model"])
            if not data["aliases"][alias].get("supports_prompt_enhancement"):
                forwarded.pop("enhance_prompt", None)
            body = json.dumps(forwarded, ensure_ascii=False).encode("utf-8")
            target = urlsplit(row["base_url"])
            connection = http.client.HTTPConnection(target.hostname, target.port, timeout=360)
            headers = {"Content-Type": "application/json"}
            if row.get("key_file"):
                headers["Authorization"] = "Bearer " + manager._backend_key(row)
            connection.request("POST", "/v1/images/edits" if edit else "/v1/images/generations", body, headers)
            response = connection.getresponse()
            content = response.read(MAX_IMAGE_RESPONSE + 1)
            if len(content) > MAX_IMAGE_RESPONSE:
                raise RuntimeError("Image response exceeds 128 MiB")
            self.send_response(response.status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)
        finally:
            if connection:
                connection.close()
            if name:
                manager.end(name)

    def _speech(self, value):
        alias, text = value.get("model"), value.get("input")
        data = registry.load()
        if (alias not in data["aliases"] or
                registry.kind(data["deployments"][data["aliases"][alias]["deployment"]]) != "text-to-speech"):
            raise ValueError("Unknown speech synthesis alias")
        if not isinstance(text, str) or not 0 < len(text) <= 8000:
            raise ValueError("Speech input must be 1 to 8,000 characters")
        name = None
        connection = None
        try:
            name = manager.select_alias(alias, data, reserve=True)
            row = data["deployments"][name]
            target = urlsplit(row["base_url"])
            connection = http.client.HTTPConnection(target.hostname, target.port, timeout=180)
            connection.request("POST", "/synthesize", json.dumps({"text": text}).encode("utf-8"),
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            content = response.read(32 * 1024 * 1024 + 1)
            if len(content) > 32 * 1024 * 1024:
                raise RuntimeError("Speech response exceeds 32 MiB")
            self.send_response(response.status)
            self.send_header("Content-Type", "audio/wav" if response.status == 200 else "text/plain")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)
        finally:
            if connection:
                connection.close()
            if name:
                manager.end(name)

    def _transcribe(self):
        from . import media
        try:
            count = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("Invalid audio request size") from error
        if not 0 < count <= media.MAX_AUDIO_BYTES:
            raise ValueError("Audio request must be at most 25 MiB")
        fields = media.form_parts(self.headers.get("Content-Type", ""), self.rfile.read(count))
        alias = fields["model"]
        data = registry.load()
        if (alias not in data["aliases"] or
                registry.kind(data["deployments"][data["aliases"][alias]["deployment"]]) != "speech-to-text"):
            raise ValueError("Unknown transcription alias")
        wav = media.normalize_audio(fields["file"])
        name = None
        connection = None
        try:
            name = manager.select_alias(alias, data, reserve=True)
            row = data["deployments"][name]
            target = urlsplit(row["base_url"])
            content_type, body = media.whisper_form(wav)
            connection = http.client.HTTPConnection(target.hostname, target.port, timeout=900)
            connection.request("POST", "/inference", body, {"Content-Type": content_type})
            response = connection.getresponse()
            content = response.read(2 * 1024 * 1024 + 1)
            if len(content) > 2 * 1024 * 1024:
                raise RuntimeError("Transcription response exceeds 2 MiB")
            if response.status == 200:
                result = json.loads(content)
                content = json.dumps({"text": result.get("text", "")}, ensure_ascii=False).encode("utf-8")
            self.send_response(response.status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)
        finally:
            if connection:
                connection.close()
            if name:
                manager.end(name)


def serve():
    manager.key(manager.CLIENT_KEY)
    manager.key(manager.ADMIN_KEY)
    from . import openchamber_reload
    openchamber_reload.resume_pending()
    GatewayHTTPServer((HOST, PORT), Handler).serve_forever()
