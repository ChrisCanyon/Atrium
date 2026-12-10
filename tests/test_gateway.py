import http.client
import io
import json
import socket
import threading
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from gateway import admission, manager, profile_test, registry, remote, server, request_metrics
import node_inventory


class FakeBackend(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.last_body = body
        answer = ({"created": 1, "data": [{"b64_json": "UE5H"}]}
                  if self.path in ("/v1/images/generations", "/v1/images/edits") else
                  {"model": body["model"], "choices": [{"message": {"role": "assistant", "content": "hello"}}]})
        encoded = json.dumps(answer).encode()
        if self.server.__dict__.get("include_timing"):
            answer["timings"] = {"predicted_n": 8, "predicted_ms": 100, "predicted_per_second": 70}
            encoded = json.dumps(answer).encode()
            if body.get("stream"):
                encoded = b'data: ' + encoded + b'\n\ndata: [DONE]\n\n'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.database_folder = tempfile.TemporaryDirectory()
        self.database_patch = patch.object(registry, "DATABASE",
                                           Path(self.database_folder.name) / "control.sqlite3")
        self.database_patch.start()
        self.backend = ThreadingHTTPServer(("127.0.0.1", 0), FakeBackend)
        self.gateway = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.threads = [threading.Thread(target=item.serve_forever, daemon=True) for item in (self.backend, self.gateway)]
        for thread in self.threads:
            thread.start()
        self.routes = {"schema_version": 1,
                       "aliases": {"fast-chat": {"description": "Fast dialogue.", "deployment": "backend", "minimum_context": 8192}},
                       "deployments": {"backend": {"node": "primary", "manager": "local", "model": "physical-model",
                                                   "base_url": f"http://127.0.0.1:{self.backend.server_port}",
                                                   "key_file": "state/model-api-key.txt", "context": 8192,
                                                   "profile": "profiles/custom/test.json",
                                                   "resource_group": "test-gpu"}}}

    def tearDown(self):
        for item in (self.gateway, self.backend):
            item.shutdown()
            item.server_close()
        for thread in self.threads:
            thread.join(timeout=2)
        self.database_patch.stop()
        self.database_folder.cleanup()

    def request(self, path, body=None, token="Bearer client", extra_headers=None):
        if path.startswith("/control/"):
            path = "/internal" + path
        conn = http.client.HTTPConnection("127.0.0.1", self.gateway.server_port, timeout=5)
        headers = {"Authorization": token}
        if extra_headers:
            headers.update(extra_headers)
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request("POST" if body is not None else "GET", path,
                     json.dumps(body).encode() if body is not None else None, headers)
        response = conn.getresponse()
        payload = response.read()
        status = response.status
        conn.close()
        return status, json.loads(payload)

    def test_json_and_stream_short_reply_timings_are_captured_without_bodies(self):
        self.backend.include_timing = True
        request_metrics._SAMPLES.clear()
        self.addCleanup(request_metrics._SAMPLES.clear)
        with patch.object(server.manager, "key", return_value="client"), \
             patch.object(server.manager, "_backend_key", return_value="backend-secret"), \
             patch.object(server.manager, "ensure", return_value={"ready": True}), \
             patch.object(server.manager.admission, "check"), \
             patch.object(server.registry, "load", return_value=self.routes), \
             patch.object(server.Handler, "_local_control", return_value=True):
            for stream in (False, True):
                conn = http.client.HTTPConnection("127.0.0.1", self.gateway.server_port, timeout=5)
                conn.request("POST", "/v1/chat/completions", json.dumps({"model": "fast-chat",
                    "messages": [{"role": "user", "content": "PRIVATE CANARY"}], "stream": stream}),
                    {"Authorization": "Bearer client", "Content-Type": "application/json"})
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                self.assertIn(b'fast-chat', response.read())
                conn.close()
            code, data = self.request("/control/request-metrics")
            self.assertEqual(code, 200)
            self.assertEqual([row["tps"] for row in data["completed"]], [70, 70])
            self.assertNotIn("PRIVATE", json.dumps(data))
            self.assertNotIn("hello", json.dumps(data))
            self.assertEqual(self.request("/control/request-metrics", token="Bearer wrong")[0], 401)

    def test_node_targeted_lifecycle_controls_forward_the_selected_node(self):
        with patch.object(server.manager, 'key', return_value='client'), \
             patch.object(server.Handler, '_local_control', return_value=True), \
             patch.object(server.registry, 'load', return_value=self.routes), \
             patch.object(server.manager, 'select_alias', return_value='backend') as load, \
             patch.object(server.manager, 'unload_alias', return_value={'unloaded': True}) as unload:
            self.assertEqual(self.request('/control/load', {'alias': 'fast-chat', 'node': 'primary'})[0], 200)
            load.assert_called_once_with('fast-chat', self.routes, node='primary')
            self.assertEqual(self.request('/control/unload', {'alias': 'fast-chat', 'node': 'secondary'})[0], 200)
            unload.assert_called_once_with('fast-chat', node='secondary')

    def test_stable_alias_rewrites_backend_and_response(self):
        with patch.object(server.manager, "key", return_value="client"), \
             patch.object(server.manager, "_backend_key", return_value="backend-secret"), \
             patch.object(server.manager, "ensure", return_value={"ready": True}), \
             patch.object(server.manager.admission, "check"), \
             patch.object(server.registry, "load", return_value=self.routes):
            code, models = self.request("/v1/models")
            self.assertEqual((code, models["data"][0]["id"]), (200, "fast-chat"))
            self.assertEqual(models["data"][0]["meta"]["description"], "Fast dialogue.")
            code, inventory = self.request("/v1/inventory")
            self.assertEqual((code, inventory["aliases"][0]["id"], inventory["aliases"][0]["description"]),
                             (200, "fast-chat", "Fast dialogue."))
            code, answer = self.request("/v1/chat/completions", {"model": "fast-chat", "messages": [{"role": "user", "content": "hi"}]})
            self.assertEqual((code, answer["model"], answer["choices"][0]["message"]["content"]), (200, "fast-chat", "hello"))

    def test_deployment_maps_unsupported_reasoning_effort(self):
        routes = json.loads(json.dumps(self.routes))
        routes["deployments"]["backend"]["reasoning_effort_aliases"] = {"high": "xhigh", "low": "high"}
        routes["deployments"]["backend"]["reasoning_budget_by_effort"] = {"low": 512}
        with patch.object(server.manager, "key", return_value="client"), \
             patch.object(server.manager, "_backend_key", return_value="backend-secret"), \
             patch.object(server.manager, "ensure", return_value={"ready": True}), \
             patch.object(server.manager.admission, "check"), \
             patch.object(server.manager, "status", return_value={"deployments": {"backend": {"ready": False}}}), \
             patch.object(server.registry, "load", return_value=routes):
            code, inventory = self.request("/v1/inventory")
            self.assertEqual(code, 200)
            self.assertEqual(inventory["aliases"][0]["reasoning_budget_by_effort"], {"low": 512})
            code, _ = self.request("/v1/chat/completions", {
                "model": "fast-chat", "messages": [{"role": "user", "content": "hi"}],
                "reasoning_effort": "high"})
            self.assertEqual(code, 200)
            self.assertEqual(self.backend.last_body["reasoning_effort"], "xhigh")
            self.assertEqual(self.backend.last_body["model"], "physical-model")
            code, _ = self.request("/v1/chat/completions", {
                "model": "fast-chat", "messages": [{"role": "user", "content": "hi"}],
                "reasoning_effort": "low"})
            self.assertEqual(code, 200)
            self.assertEqual(self.backend.last_body["reasoning_effort"], "high")
            self.assertEqual(self.backend.last_body["thinking_budget_tokens"], 512)
            self.request("/v1/chat/completions", {
                "model": "fast-chat", "messages": [{"role": "user", "content": "hi"}],
                "reasoning_effort": "low", "thinking_budget_tokens": 0})
            self.assertEqual(self.backend.last_body["thinking_budget_tokens"], 0)

    def test_operator_updates_deployment_reasoning_settings(self):
        routes = json.loads(json.dumps(self.routes))
        with patch.object(server.manager, "key", return_value="admin"), \
             patch.object(server.Handler, "_local_control", return_value=True), \
             patch.object(server.registry, "load", return_value=routes), \
             patch.object(server.registry, "save", side_effect=registry.validate):
            body = {"deployment": "backend", "changes": {
                "reasoning_effort_aliases": {"low": "high"},
                "reasoning_budget_by_effort": {"low": 512}}}
            code, result = self.request("/control/reasoning-efforts", body, token="Bearer admin")
            self.assertEqual((code, result["saved"]), (200, True))
            self.assertEqual(routes["deployments"]["backend"]["reasoning_budget_by_effort"],
                             {"low": 512})
            body["changes"]["reasoning_budget_by_effort"] = {"low": 10000}
            self.assertEqual(self.request("/control/reasoning-efforts", body,
                                          token="Bearer admin")[0], 400)

    def test_alias_thinking_budget_defaults_and_request_override(self):
        routes = json.loads(json.dumps(self.routes))
        routes["aliases"]["fast-chat"]["thinking_budget_tokens"] = 2048
        with patch.object(server.manager, "key", return_value="client"), \
             patch.object(server.manager, "_backend_key", return_value="backend-secret"), \
             patch.object(server.manager, "ensure", return_value={"ready": True}), \
             patch.object(server.manager.admission, "check"), \
             patch.object(server.manager, "status", return_value={"deployments": {"backend": {"ready": False}}}), \
             patch.object(server.registry, "load", return_value=routes):
            code, inventory = self.request("/v1/inventory")
            self.assertEqual(code, 200)
            self.assertEqual(inventory["aliases"][0]["thinking_budget_tokens"], 2048)
            request = {"model": "fast-chat", "messages": [{"role": "user", "content": "hi"}]}
            self.assertEqual(self.request("/v1/chat/completions", request)[0], 200)
            self.assertEqual(self.backend.last_body["thinking_budget_tokens"], 2048)
            self.assertEqual(self.request("/v1/chat/completions", request | {"thinking_budget_tokens": 4096})[0], 200)
            self.assertEqual(self.backend.last_body["thinking_budget_tokens"], 4096)

    def test_remote_service_tunnel_uses_process_profile(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "service.json").write_text(json.dumps({"port": 8123}), encoding="utf-8")
            row = {"manager": "service-process", "profile": "service.json"}
            with patch.object(registry, "ROOT", root):
                self.assertEqual(remote.profile(row)["port"], 8123)

    def test_openchamber_tool_opt_out_preserves_direct_client_tools(self):
        routes = json.loads(json.dumps(self.routes))
        routes["aliases"]["fast-chat"]["openchamber_tools"] = False
        request = {"model": "fast-chat", "messages": [{"role": "user", "content": "hi"}],
                   "tools": [{"type": "function", "function": {"name": "ping", "parameters": {"type": "object"}}}],
                   "tool_choice": "auto"}
        with patch.object(server.manager, "key", return_value="client"), \
             patch.object(server.manager, "_backend_key", return_value="backend-secret"), \
             patch.object(server.manager, "ensure", return_value={"ready": True}), \
             patch.object(server.manager.admission, "check"), \
             patch.object(server.registry, "load", return_value=routes):
            self.assertEqual(self.request("/v1/chat/completions", request)[0], 200)
            self.assertEqual(self.backend.last_body["tools"], request["tools"])
            self.assertEqual(self.request("/v1/chat/completions", request,
                                          extra_headers={"X-Atrium-Tool-Mode": "none"})[0], 200)
            self.assertNotIn("tools", self.backend.last_body)
            self.assertNotIn("tool_choice", self.backend.last_body)

    def test_unlimited_alias_thinking_budget(self):
        routes = json.loads(json.dumps(self.routes))
        routes["aliases"]["fast-chat"]["thinking_budget_tokens"] = -1
        registry.validate(routes)
        with patch.object(server.manager, "key", return_value="client"), \
             patch.object(server.manager, "_backend_key", return_value="backend-secret"), \
             patch.object(server.manager, "ensure", return_value={"ready": True}), \
             patch.object(server.manager.admission, "check"), \
             patch.object(server.registry, "load", return_value=routes):
            code, _ = self.request("/v1/chat/completions", {
                "model": "fast-chat", "messages": [{"role": "user", "content": "hi"}]})
            self.assertEqual(code, 200)
            self.assertEqual(self.backend.last_body["thinking_budget_tokens"], -1)

    def test_auth_and_unknown_alias(self):
        with patch.object(server.manager, "key", return_value="client"), patch.object(server.registry, "load", return_value=self.routes):
            self.assertEqual(self.request("/v1/models", token="Bearer wrong")[0], 401)
            self.assertEqual(self.request("/v1/inventory", token="Bearer wrong")[0], 401)
            self.assertEqual(self.request("/v1/chat/completions", {"model": "other", "messages": []})[0], 400)

    def test_same_model_name_requires_matching_slot_shape(self):
        row = {"manager": "secondary-fast-chat", "model": "Qwen3.5-4B-Q4_K_M-starter",
               "context": 4096}
        with patch.object(manager, "_model_ids", return_value={row["model"]}), \
             patch.object(manager, "request", return_value=[{"n_ctx": 65536}] * 2) as slots:
            self.assertFalse(manager.ready(row))
            slots.return_value = [{"n_ctx": 4096}] * 16
            self.assertTrue(manager.ready(row))

    def test_image_service_ready_before_lazy_weight_load_and_busy_is_guarded(self):
        row = {"manager": "image-process", "kind": "image-generation", "base_url": "http://127.0.0.1:18013"}
        health = {"status": "ready", "model_loaded": False, "busy": False}
        opener = type("Opener", (), {"open": lambda self, url, timeout: io.BytesIO(json.dumps(health).encode())})()
        with patch.object(manager.urllib.request, "build_opener", return_value=opener), \
             patch.object(manager, "_local_endpoint_closed", return_value=False):
            self.assertTrue(manager.ready(row))
            self.assertFalse(manager._busy(row))
            health.pop("busy")
            with self.assertRaisesRegex(RuntimeError, "busy state unavailable"):
                manager._busy(row)

    def test_closed_local_endpoint_skips_model_probe(self):
        row = {"manager": "local", "model": "physical-model",
               "base_url": "http://127.0.0.1:18013", "key_file": "state/model-api-key.txt"}
        with patch("psutil.net_connections", return_value=[]), \
             patch.object(manager, "request") as request:
            self.assertFalse(manager.ready(row))
            request.assert_not_called()
        with patch.object(manager, "_local_endpoint_closed", return_value=False), \
             patch.object(manager, "request", return_value={"data": [{"id": "physical-model"}]}):
            self.assertTrue(manager.ready(row))

    def test_conflicting_remote_image_process_recovers_missing_tunnel(self):
        row = {"manager": "service-process", "node": "secondary"}
        instance = {"pid": 42, "started": 123.0}
        with patch.object(manager, "ready", side_effect=[False, True]), \
             patch.object(manager, "_owned", return_value={"sprite": instance}), \
             patch("gateway.image_process.action", return_value={"instance": instance}), \
             patch("gateway.remote.tunnel") as tunnel:
            self.assertTrue(manager._conflicting_worker_running("sprite", row))
        tunnel.assert_called_once_with("sprite", row)

    def test_saved_profile_derives_model_name_from_weight_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "config.json").write_text(json.dumps({"node_id": "node"}))
            with patch.object(server.manager, "key", return_value="admin"), \
                 patch.object(server.Handler, "_local_control", return_value=True), \
                 patch.object(server.registry, "ROOT", root):
                code, result = self.request("/control/profile", {"name": "real-name", "settings": {
                    "model": "old-nickname", "model_path": "models/Qwen3.5-4B-Q4_K_M.gguf",
                    "node_id": "node", "host": "127.0.0.1", "port": 8011,
                    "context_size": 8192}}, token="Bearer admin")
            self.assertEqual((code, result["saved"]), (201, True))
            saved = json.loads((root / "profiles/custom/real-name.json").read_text())
            self.assertEqual(saved["model"], "Qwen3.5-4B-Q4_K_M")

    def test_duplicate_profile_returns_conflict_without_overwriting(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "config.json").write_text(json.dumps({"node_id": "local-test"}))
            settings = {"model_path": "models/test.gguf", "runtime_path": "runtime/llama.exe",
                        "node_id": "local-test", "host": "127.0.0.1", "port": 8140, "context_size": 4096}
            with patch.object(server.manager, "key", return_value="admin"), \
                 patch.object(server.Handler, "_local_control", return_value=True), \
                 patch.object(server.registry, "ROOT", root):
                body = {"name": "unique-profile", "settings": settings}
                self.assertEqual(self.request("/control/profile", body, token="Bearer admin")[0], 201)
                body["settings"] = dict(settings, context_size=8192)
                code, error = self.request("/control/profile", body, token="Bearer admin")
                self.assertEqual(code, 409)
                self.assertIn("already exists", error["error"]["message"])
                self.assertEqual(json.loads((root / "profiles/custom/unique-profile.json").read_text())["context_size"], 4096)

    def test_image_alias_routes_without_chat_or_backend_key(self):
        routes = json.loads(json.dumps(self.routes))
        routes["deployments"]["sprite"] = {"node": "secondary", "manager": "external",
            "kind": "image-generation", "model": "physical-image",
            "base_url": f"http://127.0.0.1:{self.backend.server_port}", "resource_group": "cpu-image"}
        routes["aliases"]["npc-sprite"] = {"description": "NPC art",
                                            "deployment": "sprite"}
        registry.validate(routes)
        with patch.object(server.manager, "key", return_value="client"), \
             patch.object(server.manager, "ensure", return_value={"ready": True}), \
             patch.object(server.manager.admission, "check"), \
             patch.object(server.manager.admission, "available_mb", return_value=8192), \
             patch.object(server.registry, "load", return_value=routes):
            code, inventory = self.request("/v1/inventory")
            sprite = next(row for row in inventory["aliases"] if row["id"] == "npc-sprite")
            self.assertEqual(sprite["kind"], "image-generation")
            self.assertFalse(sprite["supports_prompt_enhancement"])
            code, result = self.request("/v1/images/generations", {"model": "npc-sprite", "prompt": "fast-chat", "size": "64x64", "n": 1,
                                                                    "enhance_prompt": False})
            self.assertEqual((code, result["data"][0]["b64_json"]), (200, "UE5H"))
            self.assertNotIn("enhance_prompt", self.backend.last_body)
            routes["aliases"]["npc-sprite"]["supports_prompt_enhancement"] = True
            code, inventory = self.request("/v1/inventory")
            self.assertTrue(next(row for row in inventory["aliases"] if row["id"] == "npc-sprite")["supports_prompt_enhancement"])
            code, result = self.request("/v1/images/generations", {"model": "npc-sprite", "prompt": "fast-chat",
                                                                    "enhance_prompt": True})
            self.assertEqual(code, 200)
            self.assertTrue(self.backend.last_body["enhance_prompt"])
            self.assertEqual(self.request("/v1/images/edits", {"model": "npc-sprite", "prompt": "change color",
                                                                  "image_b64": "UE5H"})[0], 400)
            routes["aliases"]["npc-sprite"]["supports_edit"] = True
            code, result = self.request("/v1/images/edits", {"model": "npc-sprite", "prompt": "change color",
                                                               "image_b64": "UE5H"})
            self.assertEqual((code, result["data"][0]["b64_json"]), (200, "UE5H"))
            self.assertEqual(self.request("/v1/chat/completions", {"model": "npc-sprite", "messages": []})[0], 400)

    def test_register_and_update_external_image_service(self):
        routes = json.loads(json.dumps(self.routes))
        with patch.object(server.manager, "key", return_value="admin"), \
             patch.object(server.Handler, "_local_control", return_value=True), \
             patch.object(server.registry, "load", return_value=routes), \
             patch.object(server.registry, "save", side_effect=registry.validate) as save:
            body = {"name": "sprite", "node": "secondary", "kind": "image-generation",
                    "model": "image-model", "base_url": "http://127.0.0.1:18013",
                    "resource_group": "cpu-image", "ram_required_mb": 5500}
            self.assertEqual(self.request("/control/external-service", body, token="Bearer admin")[0], 201)
            self.assertEqual(save.call_args.args[0]["deployments"]["sprite"]["kind"], "image-generation")
            body["base_url"] = "http://127.0.0.1:18014"
            self.assertEqual(self.request("/control/external-service", body, token="Bearer admin")[0], 200)

    def test_delete_alias_keeps_deployment_and_requires_admin(self):
        routes = json.loads(json.dumps(self.routes))
        with patch.object(server.manager, "key", side_effect=lambda path: "admin" if path == server.manager.ADMIN_KEY else "client"), \
             patch.object(server.Handler, "_local_control", return_value=True), \
             patch.object(server.registry, "load", return_value=routes), \
             patch.object(server.registry, "save", side_effect=registry.validate) as save, \
             patch("gateway.openchamber_config.refresh_installed"), \
             patch("gateway.openchamber_reload.schedule"):
            self.assertEqual(self.request("/control/delete-alias", {"alias": "fast-chat"})[0], 401)
            code, result = self.request("/control/delete-alias", {"alias": "fast-chat"}, token="Bearer admin")
            self.assertEqual((code, result), (200, {"deleted": True, "alias": "fast-chat", "openchamber_refresh": "automatic"}))
            self.assertEqual(save.call_args.args[0]["aliases"], {})
            self.assertIn("backend", save.call_args.args[0]["deployments"])
            self.assertEqual(self.request("/control/delete-alias", {"alias": "missing"}, token="Bearer admin")[0], 400)

    def test_operator_can_edit_and_remove_aliases_across_capabilities(self):
        routes = json.loads(json.dumps(self.routes))
        routes["deployments"]["art"] = {"node": "secondary", "manager": "external",
            "kind": "image-generation", "model": "image-model", "base_url": "http://127.0.0.1:18013",
            "resource_group": "cpu-image"}

        def save(updated):
            registry.validate(updated)
            routes.clear()
            routes.update(json.loads(json.dumps(updated)))

        with patch.object(server.manager, "key", return_value="admin"), \
             patch.object(server.Handler, "_local_control", return_value=True), \
             patch.object(server.registry, "load", side_effect=lambda: json.loads(json.dumps(routes))), \
             patch.object(server.registry, "save", side_effect=save), \
             patch("gateway.openchamber_config.refresh_installed"), \
             patch("gateway.openchamber_reload.schedule"):
            code, aliases = self.request("/control/aliases", token="Bearer admin")
            self.assertEqual((code, aliases["kinds"]["fast-chat"]), (200, "chat"))

            code, _ = self.request("/control/alias", {"alias": "art", "deployment": "art",
                                                    "description": "Quick pictures",
                                                    "default_for": ["image-quick"]}, token="Bearer admin")
            self.assertEqual(code, 200)
            self.assertEqual(routes["aliases"]["art"]["default_for"], ["image-quick"])

            code, _ = self.request("/control/alias", {"alias": "art", "description": "Updated art",
                                                    "default_for": []}, token="Bearer admin")
            self.assertEqual(code, 200)
            self.assertEqual(routes["aliases"]["art"]["description"], "Updated art")
            self.assertNotIn("default_for", routes["aliases"]["art"])

            code, _ = self.request("/control/alias", {"alias": "art", "deployment": "backend"},
                                   token="Bearer admin")
            self.assertEqual(code, 200)
            self.assertEqual(routes["aliases"]["art"]["minimum_context"], 8192)
            self.assertNotIn("default_for", routes["aliases"]["art"])
            self.assertEqual(self.request("/control/alias", {"alias": "art", "typo": 1},
                                          token="Bearer admin")[0], 400)
            self.assertEqual(self.request("/control/delete-alias", {"alias": "art"},
                                          token="Bearer admin")[0], 200)
            self.assertNotIn("art", routes["aliases"])

    def test_renaming_alias_updates_one_registry_and_keeps_model(self):
        routes = json.loads(json.dumps(self.routes))
        routes["aliases"]["fast-chat"].update(default=True, output_limit=2048)
        with patch.object(server.manager, "key", return_value="admin"), \
             patch.object(server.Handler, "_local_control", return_value=True), \
             patch.object(server.registry, "load", return_value=routes), \
             patch.object(server.registry, "save", side_effect=registry.validate) as save, \
             patch("gateway.openchamber_config.refresh_installed") as refresh, \
             patch("gateway.openchamber_reload.schedule") as schedule:
            code, result = self.request("/control/alias", {
                "previous_alias": "fast-chat", "alias": "banana",
                "deployment": "backend", "description": "Fast dialogue.",
                "minimum_context": 8192, "output_limit": 2048,
                "intelligence_index": 13, "intelligence_estimated": True,
                "intelligence_source": "https://artificialanalysis.ai/models/qwen3-5-4b",
                "speed_start_tps": 58.2, "speed_end_tps": 9.2,
                "speed_basis": "1 to 16 active slots",
                "speed_source": "benchmarks/results/parallel.json",
            }, token="Bearer admin")
        self.assertEqual((code, result["alias"]), (200, "banana"))
        updated = save.call_args.args[0]
        self.assertNotIn("fast-chat", updated["aliases"])
        self.assertEqual(updated["aliases"]["banana"]["deployment"], "backend")
        self.assertTrue(updated["aliases"]["banana"]["default"])
        self.assertEqual(registry.label("banana", updated["aliases"]["banana"]),
                         "Banana (13* int) (58.2-9.2 t/s)")
        self.assertEqual(updated["aliases"]["banana"]["speed_basis"], "1 to 16 active slots")
        self.assertEqual(updated["deployments"]["backend"]["model"], "physical-model")
        refresh.assert_called_once()
        schedule.assert_called_once()

    def test_status_probes_shared_endpoint_once(self):
        routes = json.loads(json.dumps(self.routes))
        routes["deployments"]["other-model"] = {**routes["deployments"]["backend"], "model": "other-model"}
        routes["deployments"]["separate"] = {**routes["deployments"]["backend"],
                                               "model": "separate-model", "base_url": "http://127.0.0.1:18012"}
        observed = []
        def probe(row):
            observed.append(row["base_url"])
            return {"physical-model"} if row["base_url"] == routes["deployments"]["backend"]["base_url"] else set()
        with patch.object(server.registry, "load", return_value=routes), \
             patch.object(server.manager, "_status_probe", side_effect=probe), \
             patch.object(server.manager, "_owner_name", return_value=None):
            result = server.manager.status()
        self.assertEqual(len(observed), 2)
        self.assertTrue(result["deployments"]["backend"]["ready"])
        self.assertFalse(result["deployments"]["other-model"]["ready"])
        self.assertFalse(result["deployments"]["separate"]["ready"])

    def test_status_reflects_alias_and_deployment_changes_without_restart(self):
        before = json.loads(json.dumps(self.routes))
        after = json.loads(json.dumps(before))
        after["deployments"]["new-backend"] = {
            **after["deployments"]["backend"],
            "model": "new-physical-model", "base_url": "http://127.0.0.1:18012",
        }
        after["aliases"]["fast-chat"]["deployment"] = "new-backend"
        after["aliases"]["other-chat"] = {
            "deployment": "backend", "minimum_context": 8192,
        }
        observed = []

        def probe(row):
            observed.append(row["base_url"])
            return {row["model"]}

        with patch.object(server.registry, "load", side_effect=[before, after]), \
             patch.object(server.manager, "_status_probe", side_effect=probe), \
             patch.object(server.manager, "_owner_name", return_value=None):
            initial = server.manager.status()
            changed = server.manager.status()

        self.assertEqual(initial["aliases"]["fast-chat"]["deployment"], "backend")
        self.assertNotIn("other-chat", initial["aliases"])
        self.assertEqual(changed["aliases"]["fast-chat"]["deployment"], "new-backend")
        self.assertEqual(changed["aliases"]["other-chat"]["deployment"], "backend")
        self.assertTrue(changed["deployments"]["new-backend"]["ready"])
        self.assertEqual(len(observed), 3)

    def test_registry_rejects_context_contract_violation(self):
        data = json.loads(json.dumps(self.routes))
        data["aliases"]["fast-chat"]["minimum_context"] = 16384
        with self.assertRaisesRegex(ValueError, "context contract"):
            registry.validate(data)

    def test_secondary_cpu_registration_shape_and_shared_ram_admission(self):
        data = json.loads(json.dumps(self.routes))
        data["deployments"]["backend"]["ram_required_mb"] = 5000
        data["deployments"]["cpu"] = {
            "node": "primary", "manager": "local", "model": "cpu-model",
            "base_url": "http://127.0.0.1:8012", "key_file": "state/model-api-key.txt",
            "context": 8192, "resource_group": "primary-cpu",
            "profile": "profiles/custom/cpu.json", "ram_required_mb": 4000}
        registry.validate(data)
        with patch.object(admission, "available_mb", return_value=7000):
            admission.check("cpu", data, lambda row: row["model"] == "physical-model")
        with patch.object(admission, "available_mb", return_value=5000):
            with self.assertRaisesRegex(RuntimeError, "Coexistence needs"):
                admission.check("cpu", data, lambda row: row["model"] == "physical-model")
        del data["deployments"]["backend"]["ram_required_mb"]
        with patch.object(admission, "available_mb", return_value=10000):
            with self.assertRaisesRegex(RuntimeError, "measured RAM"):
                admission.check("cpu", data, lambda row: row["model"] == "physical-model")
        data["deployments"]["backend"]["exclusive_node"] = True
        with patch.object(admission, "available_mb", return_value=10000):
            with self.assertRaisesRegex(RuntimeError, "exclusive"):
                admission.check("cpu", data, lambda row: row["model"] == "physical-model")

    def test_secondary_cpu_registry_requires_remote_key_and_profile(self):
        data = json.loads(json.dumps(self.routes))
        data["deployments"]["cpu"] = {
            "node": "secondary", "manager": "secondary-local", "model": "cpu-model",
            "base_url": "http://127.0.0.1:18012", "key_file": "state/remote-starter-api-key.txt",
            "context": 8192, "resource_group": "2060-cpu", "profile": "profiles/custom/cpu.json"}
        registry.validate(data)
        data["deployments"]["cpu"]["key_file"] = "state/model-api-key.txt"
        with self.assertRaisesRegex(ValueError, "shared remote llama key"):
            registry.validate(data)

    def test_register_deployment_names_the_invalid_field(self):
        cases = (({"name": "Bad Name", "profile": "cpu", "resource_group": "primary-cpu"}, "Deployment name"),
                 ({"name": "cpu", "profile": "profiles/custom/cpu.json", "resource_group": "primary-cpu"},
                  "not a file path"),
                 ({"name": "cpu", "profile": "cpu", "resource_group": "Primary CPU"}, "Resource group"))
        with patch.object(server.manager, "key", return_value="admin"), \
             patch.object(server.Handler, "_local_control", return_value=True):
            for body, message in cases:
                with self.subTest(message=message):
                    code, error = self.request("/control/deployment", body, token="Bearer admin")
                    self.assertEqual(code, 400)
                    self.assertIn(message, error["error"]["message"])

    def test_register_secondary_cpu_uses_independent_tunnel_and_group(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "state").mkdir()
            (root / "state/cluster-observer-config.json").write_text(json.dumps({"nodes": [
                {"id": "node-local"}, {"id": "node-2060", "ssh": {}}]}))
            profile = root / "profiles/custom/npc-cpu.json"
            profile.parent.mkdir(parents=True)
            profile.write_text(json.dumps({"node_id": "node-2060", "host": "127.0.0.1",
                                           "backend": "cpu", "gpu_layers": 0, "port": 8012, "parallel": 1,
                                           "context_size": 8192, "model": "npc-cpu", "model_path": "models/npc-cpu.gguf"}))
            with patch.object(server.manager, "key", return_value="admin"), \
                 patch.object(server.Handler, "_local_control", return_value=True), \
                 patch.object(server.manager, "_secondary_node_id", return_value="node-2060"), \
                 patch.object(server.registry, "ROOT", root), \
                 patch.object(server.registry, "load", return_value=json.loads(json.dumps(self.routes))), \
                 patch.object(server.registry, "save") as save:
                code, result = self.request("/control/deployment", {
                    "name": "npc-cpu", "profile": "npc-cpu", "resource_group": "2060-cpu",
                    "node": "secondary", "local_port": 18012}, token="Bearer admin")
                self.assertEqual((code, result["registered"]), (201, True))
                row = save.call_args.args[0]["deployments"]["npc-cpu"]
                self.assertEqual((row["manager"], row["base_url"], row["resource_group"]),
                                 ("secondary-local", "http://127.0.0.1:18012", "2060-cpu"))

    def test_change_secondary_cpu_tunnel_port_checks_ownership_and_port(self):
        routes = json.loads(json.dumps(self.routes))
        routes["deployments"]["cpu"] = {
            "node": "secondary", "manager": "secondary-local", "model": "cpu-model",
            "base_url": "http://127.0.0.1:18012", "key_file": "state/remote-starter-api-key.txt",
            "context": 8192, "resource_group": "2060-cpu", "profile": "profiles/custom/cpu.json"}
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with patch.object(server.manager, "key", return_value="admin"), \
             patch.object(server.Handler, "_local_control", return_value=True), \
             patch.object(server.registry, "load", return_value=routes), \
             patch.object(server.registry, "save") as save, \
             patch.object(server.manager, "ready", return_value=False), \
             patch.object(server.manager, "_is_owned", return_value=False):
            code, result = self.request("/control/deployment-port", {
                "deployment": "cpu", "local_port": port}, token="Bearer admin")
            self.assertEqual((code, result["local_port"]), (200, port))
            self.assertEqual(save.call_args.args[0]["deployments"]["cpu"]["base_url"],
                             f"http://127.0.0.1:{port}")

    def test_profile_trial_refuses_active_work_before_unloading(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "state").mkdir()
            (root / "state/cluster-observer-config.json").write_text(json.dumps({"nodes": [{"id": "node-3090"}]}))
            path = root / "profiles/custom/trial.json"
            path.parent.mkdir(parents=True)
            (root / "models").mkdir()
            (root / "runtime").mkdir()
            (root / "models/test.gguf").touch()
            (root / "runtime/llama.exe").touch()
            path.write_text(json.dumps({"node_id": "node-3090", "host": "127.0.0.1",
                                        "port": self.backend.server_port, "context_size": 8192,
                                        "model_path": "models/test.gguf", "runtime_path": "runtime/llama.exe"}))
            with patch.object(profile_test.registry, "ROOT", root), \
                 patch.object(profile_test.registry, "load", return_value=self.routes), \
                 patch.object(profile_test.manager, "ACTIVE", {"backend": 1}), \
                 patch.object(profile_test.manager, "_node_reserved", return_value=False), \
                 patch.object(profile_test.manager, "_unload") as unload:
                with self.assertRaisesRegex(RuntimeError, "active gateway requests"):
                    profile_test.run("backend", "trial")
                unload.assert_not_called()

    def test_profile_trial_restores_previous_loaded_model(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "state").mkdir()
            (root / "state/cluster-observer-config.json").write_text(json.dumps({"nodes": [{"id": "node-3090"}]}))
            path = root / "profiles/custom/trial.json"
            path.parent.mkdir(parents=True)
            (root / "models").mkdir()
            (root / "runtime").mkdir()
            (root / "models/test.gguf").touch()
            (root / "runtime/llama.exe").touch()
            path.write_text(json.dumps({"node_id": "node-3090", "host": "127.0.0.1",
                                        "port": self.backend.server_port, "context_size": 8192,
                                        "model_path": "models/test.gguf", "runtime_path": "runtime/llama.exe"}))
            (root / "config.json").write_text("original")
            routes = json.loads(json.dumps(self.routes))
            state = {"loaded": True, "unloads": 0, "restores": 0}
            def unload(*_):
                state["loaded"] = False
                state["unloads"] += 1
            def activate(*_):
                routes["deployments"]["backend"] = {**routes["deployments"]["backend"], "model": "trial-model"}
                state["loaded"] = True
            def restore(*_):
                state["loaded"] = True
                state["restores"] += 1
            with patch.object(profile_test.registry, "ROOT", root), \
                 patch.object(profile_test.registry, "load", return_value=routes), \
                 patch.object(profile_test.registry, "save"), \
                 patch.object(profile_test.manager, "ACTIVE", {}), \
                 patch.object(profile_test.manager, "ready", side_effect=lambda _: state["loaded"]), \
                 patch.object(profile_test.manager, "_node_reserved", return_value=False), \
                 patch.object(profile_test.manager, "_busy", return_value=False), \
                 patch.object(profile_test.manager, "_owner_name", return_value="backend"), \
                 patch.object(profile_test.manager, "_unload", side_effect=unload), \
                 patch.object(profile_test.manager, "activate_profile", side_effect=activate), \
                 patch.object(profile_test.manager, "ensure", side_effect=restore), \
                 patch.object(profile_test.manager, "request", return_value={"usage": {"completion_tokens": 10}}), \
                 patch.object(profile_test.admission, "available_mb", return_value=12000):
                result = profile_test.run("backend", "trial")
            self.assertTrue(result["restored"])
            self.assertEqual((state["unloads"], state["restores"], state["loaded"]), (2, 1, True))
            self.assertEqual((root / "config.json").read_text(), "original")
            self.assertTrue((root / result["record"]).is_file())

    def test_inventory_finds_registered_profile_with_windows_path(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "config.json").write_text(json.dumps({"node_id": "node-3090"}))
            (root / "state").mkdir()
            (root / "profiles/custom").mkdir(parents=True)
            (root / "profiles/custom/npc-cpu.json").write_text(json.dumps({"node_id": "node-3090", "model": "npc", "model_path": "models/npc.gguf"}))
            routes = {"deployments": {
                "npc-cpu": {"manager": "local", "profile": "profiles\\custom\\npc-cpu.json"}}}
            with patch.object(registry, "load", return_value=routes), \
                 patch.object(node_inventory, "_cpu", return_value={}), \
                 patch.object(node_inventory, "_ram", return_value={}), \
                 patch.object(node_inventory, "_gpus", return_value=[]), \
                 patch.object(node_inventory, "_models", return_value=[]), \
                 patch.object(node_inventory, "_process_status", return_value={"process_alive": False, "process_rss_bytes": None, "process_status": "stopped"}):
                rows = node_inventory.collect_inventory(root)["deployments"]
            self.assertIn("npc-cpu", [row["deployment_id"] for row in rows])


if __name__ == "__main__":
    unittest.main()
