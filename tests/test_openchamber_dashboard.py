import http.client
import io
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from dashboard import server as dashboard_app
from dashboard import image_service
from dashboard import inventory as dashboard_inventory
from dashboard import sessions as board
from dashboard import token_history
from dashboard import hardware


class ProjectionTests(unittest.TestCase):
    def test_prefill_projection_is_preserved_online_and_hidden_for_stale_node(self):
        progress = {"processed_tokens": 2048, "total_tokens": 8192, "fraction": 0.25}
        raw = {"instance_id": "test:1", "deployment_id": "chat", "state": "prefill",
               "prefill": progress, "slots": [{"busy": True, "prefill": progress}]}
        entry = {"received": 100, "data": {"deployments": [raw]}}
        with patch('cluster_observer.registry', return_value={"nodes": [{"id": "test"}]}), \
             patch('gateway.registry.load', return_value={"aliases": {}}), \
             patch.object(hardware, '_STARTED', True), \
             patch.object(hardware, '_CACHE', {"test": entry}), \
             patch.object(hardware.time, 'time', return_value=105):
            model = hardware.snapshot()[1][0]
            self.assertEqual(model['prefill'], progress)
            with patch.object(hardware.time, 'time', return_value=120):
                stale = hardware.snapshot()[1][0]
        self.assertIsNone(stale['prefill'])
        self.assertIsNone(stale['slots'][0]['prefill'])
        self.assertEqual(entry['data']['deployments'][0]['prefill'], progress)

    def test_token_history_sums_parallel_slots_and_keeps_five_minutes(self):
        token_history._HISTORY.clear()
        model = {"instance_id": "node:123:1", "state": "generating",
                 "slots": [{"busy": True, "tps": 12.5}, {"busy": True, "tps": 7.5}]}
        token_history.observe([model], now_ms=1000000)
        token_history.attach([model], now_ms=1000000)
        self.assertEqual(model["token_rate_history"], [[1000000, 20.0]])
        model["state"] = "idle"
        token_history.observe([model], now_ms=1006000)
        token_history.attach([model], now_ms=1006000)
        self.assertEqual(model["token_rate_history"][-1], [1006000, 0.0])
        token_history.observe([model], now_ms=1306001)
        token_history.attach([model], now_ms=1306001)
        self.assertEqual(model["token_rate_history"], [[1306001, 0.0]])
        token_history._HISTORY.clear()

    def test_active_session_attribution_and_private_fields(self):
        row = {"id": "ses_abc123", "title": " Lore  summary\n", "agent": "build",
               "model": {"providerID": "atrium", "id": "dragon"},
               "tokens": {"input": 100, "output": 20}, "time": {"updated": 123},
               "messages": ["PRIVATE PROMPT"]}
        item = board._session(row, {"ses_abc123": {"type": "busy"}})
        with patch.object(board, "sessions_snapshot", return_value={"available": True, "active": [item], "recent": [item]}), \
             patch.object(dashboard_inventory, "snapshot", return_value=[]), \
             patch.object(image_service, "snapshot", return_value=[]), \
             patch.object(board, "_hardware", return_value=([{"id": "node-3090", "status": "online"}],
                                                             [{"node_id": "node-3090", "alias": "K2-Horizon-MoVA-36B-A4B-Q4_K_M", "route_alias": "dragon", "sprite": "dragon-blue.png", "state": "generating"}])):
            result = board._build()
        self.assertEqual(result["models"][0]["attribution"], "matched")
        self.assertEqual(result["models"][0]["session_ids"], ["ses_abc123"])
        self.assertEqual(result["models"][0]["sprite"], "dragon-blue.png")
        self.assertEqual(item["title"], "Lore summary")
        self.assertNotIn("PRIVATE PROMPT", json.dumps(result))

    def test_parallel_sessions_are_all_attributed_to_one_worker(self):
        rows = [board._session({"id": f"ses_{i}", "title": f"Task {i}",
                                "model": {"providerID": "atrium", "id": "goblin"}},
                               {f"ses_{i}": {"type": "busy"}}) for i in (1, 2)]
        with patch.object(board, "sessions_snapshot", return_value={"available": True, "active": rows, "recent": rows}), \
             patch.object(dashboard_inventory, "snapshot", return_value=[]), \
             patch.object(image_service, "snapshot", return_value=[]), \
             patch.object(board, "_hardware", return_value=([], [{"alias": "Qwen3.5-4B-Q4_K_M-starter", "route_alias": "goblin", "sprite": "goblin.png", "state": "generating"}])):
            result = board._build()
        self.assertEqual(result["models"][0]["attribution"], "ambiguous")
        self.assertEqual(result["models"][0]["session_ids"], ["ses_1", "ses_2"])

    def test_busy_model_without_session_stays_unmatched(self):
        with patch.object(board, "sessions_snapshot", return_value={"available": True, "active": [], "recent": []}), \
             patch.object(dashboard_inventory, "snapshot", return_value=[]), \
             patch.object(image_service, "snapshot", return_value=[]), \
             patch.object(board, "_hardware", return_value=([], [{"alias": "deep-reasoning", "state": "generating"}])):
            self.assertEqual(board._build()["models"][0]["attribution"], "unmatched")


    def test_image_service_projection_uses_registry(self):
        node = {"id": "secondary", "remote": True, "status": "online",
                "ram": {"available_bytes": 16 * 1024 ** 3}}
        health = {"deployment": "sprite", "node": "secondary", "model": "test-image",
                  "aliases": ["npc-sprite"], "reachable": True, "status": "ready", "model_loaded": True,
                  "busy": False, "generations_completed": 3,
                  "last_generation_seconds": 25.2}
        with patch.object(board, "sessions_snapshot", return_value={"available": True, "active": [], "recent": []}), \
             patch.object(dashboard_inventory, "snapshot", return_value=[]), \
             patch.object(board, "_hardware", return_value=([node], [])), \
             patch.object(image_service, "snapshot", return_value=[health]):
            result = board._build()
        service = result["image_services"][0]
        self.assertEqual(service["aliases"], ["npc-sprite"])
        self.assertNotIn("town", json.dumps(result).lower())
        self.assertNotIn("sprite_cache", json.dumps(result).lower())

    def test_client_inventory_places_alias_on_each_eligible_node(self):
        public = {"aliases": [{"id": "speech-output", "label": "Speech Output",
                               "kind": "text-to-speech", "description": "Read text aloud",
                               "eligible_nodes": ["primary", "secondary"],
                               "load_time_by_deployment": {"speech-2060": {
                                   "estimated_load_seconds": 12.5, "load_time_samples": 2}},
                               "active_deployments": ["speech-2060"]}]}
        nodes = [{"id": "node-3090", "remote": False}, {"id": "node-2060", "remote": True}]
        routes = {"deployments": {"speech-2060": {"node": "secondary", "manager": "service-process"}}}
        opener = type("Opener", (), {"open": lambda self, request, timeout: io.BytesIO(json.dumps(public).encode())})()
        with patch.object(dashboard_inventory.manager, "key", return_value="test-key"), \
             patch.object(dashboard_inventory.registry, "load", return_value=routes), \
             patch.object(dashboard_inventory.urllib.request, "build_opener", return_value=opener):
            entries = dashboard_inventory.snapshot(nodes)
        self.assertEqual([(entry["node_id"], entry["loaded"]) for entry in entries],
                         [("node-3090", False), ("node-2060", True)])
        self.assertTrue(all(entry["id"] == "speech-output" for entry in entries))
        self.assertIsNone(entries[0]["estimated_load_seconds"])
        self.assertEqual(entries[1]["estimated_load_seconds"], 12.5)
        self.assertEqual([(entry['node_role'], entry['managed']) for entry in entries],
                         [('primary', False), ('secondary', True)])

    def test_sprite_health_allows_only_status_fields(self):
        raw = {"service": "sd15-sprite-cpu", "device": "cpu", "status": "ready",
               "model_loaded": True, "busy": False, "generations_completed": 2,
               "last_generation_seconds": 26.4,
               "prompt": "PRIVATE COSTUME PROMPT", "town": {"wood": 4}}
        opener = type("Opener", (), {"open": lambda self, url, timeout: io.BytesIO(json.dumps(raw).encode())})()
        routes = {"deployments": {"sprite": {"kind": "image-generation", "node": "secondary",
                                             "model": "test-image", "base_url": "http://127.0.0.1:18013"}},
                  "aliases": {"npc-sprite": {"deployment": "sprite"}}}
        with patch.object(image_service.urllib.request, "build_opener", return_value=opener), \
             patch.object(image_service.registry, "load", return_value=routes), \
             patch.object(image_service.manager, "owned_deployments", return_value={"sprite"}):
            result = image_service.snapshot()[0]
        self.assertEqual(result["generations_completed"], 2)
        self.assertNotIn("PRIVATE COSTUME PROMPT", json.dumps(result))
        self.assertNotIn("town", result)

    def test_image_service_skips_unowned_deployments(self):
        routes = {"deployments": {"sprite": {"kind": "image-generation", "node": "secondary",
                                             "model": "test-image", "base_url": "http://127.0.0.1:18013"}},
                  "aliases": {}}
        with patch.object(image_service.registry, "load", return_value=routes), \
             patch.object(image_service.manager, "owned_deployments", return_value=set()), \
             patch.object(image_service.urllib.request, "build_opener") as opener:
            self.assertEqual(image_service.snapshot(), [])
        opener.assert_not_called()

    def test_image_service_shows_configured_alias_but_hides_stale_unaliased_owner(self):
        routes = {"deployments": {
            "old-quick": {"kind": "image-generation", "node": "primary",
                          "model": "LCM Dreamshaper", "adapter": "sdcpp",
                          "base_url": "http://127.0.0.1:18123"},
            "quality": {"kind": "image-generation", "node": "primary",
                        "model": "SDXL Turbo", "adapter": "sdcpp",
                        "base_url": "http://127.0.0.1:18124"}},
            "aliases": {"image-detailed": {"deployment": "quality"}}}
        opener = type("Opener", (), {"open": lambda self, url, timeout: (_ for _ in ()).throw(OSError("not loaded"))})()
        with patch.object(image_service.registry, "load", return_value=routes), \
             patch.object(image_service.manager, "owned_deployments", return_value={"old-quick"}), \
             patch.object(image_service.urllib.request, "build_opener", return_value=opener):
            result = image_service.snapshot()
        self.assertEqual([(item["deployment"], item["loaded"]) for item in result], [("quality", False)])
        self.assertEqual(result[0]["aliases"], ["image-detailed"])

    def test_image_card_model_follows_service_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory) / "image.json"
            routes = {"deployments": {"quality": {
                "kind": "image-generation", "node": "primary", "model": "stale registry label",
                "profile": "image.json", "adapter": "sdcpp", "base_url": "http://127.0.0.1:18124"}},
                "aliases": {"image-detailed": {"deployment": "quality"}}}
            opener = type("Opener", (), {"open": lambda self, url, timeout: (_ for _ in ()).throw(OSError("not loaded"))})()
            with patch.object(image_service.registry, "ROOT", Path(directory)), \
                 patch.object(image_service.registry, "load", return_value=routes), \
                 patch.object(image_service.manager, "owned_deployments", return_value=set()), \
                 patch.object(image_service.urllib.request, "build_opener", return_value=opener):
                for filename in ("first.gguf", "second.safetensors"):
                    profile.write_text(json.dumps({"node_id": "node-3090", "arguments": ["--model", "C:/models/" + filename]}))
                    item = image_service.snapshot()[0]
                    self.assertEqual(item["model"], filename)
                    self.assertEqual(item["node_id"], "node-3090")

    def test_sdcpp_uses_model_endpoint_without_claiming_generation_state(self):
        raw = {"data": [{"id": "sd-cpp-local"}]}
        opened = []
        def open_request(url, timeout):
            opened.append(url)
            return io.BytesIO(json.dumps(raw).encode())
        opener = type("Opener", (), {"open": lambda self, url, timeout: open_request(url, timeout)})()
        routes = {"deployments": {"sprite": {"kind": "image-generation", "node": "secondary",
                                             "model": "test-image", "adapter": "sdcpp",
                                             "base_url": "http://127.0.0.1:18013"}}, "aliases": {}}
        with patch.object(image_service.registry, "load", return_value=routes), \
             patch.object(image_service.manager, "owned_deployments", return_value={"sprite"}), \
             patch.object(image_service.urllib.request, "build_opener", return_value=opener):
            result = image_service.snapshot()[0]
        self.assertEqual(opened, ["http://127.0.0.1:18013/v1/models"])
        self.assertTrue(result["reachable"])
        self.assertEqual(result["status"], "responding")
        self.assertNotIn("busy", result)
        self.assertNotIn("model_loaded", result)


class HttpTests(unittest.TestCase):
    def test_detailed_experts_use_configured_private_dashboard_host(self):
        from gateway import expert_debug

        server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard_app.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        remote = "dashboard.example.ts.net"

        def request(method, path, host, origin=None):
            headers = {"Host": host}
            body = None
            if origin is not None:
                headers["Origin"] = origin
            if method == "POST":
                headers["Content-Type"] = "application/json"
                body = '{"alias":"treant","viewer":"remote-viewer","mode":"detailed"}'
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                connection.request(method, path, body=body, headers=headers)
                response = connection.getresponse()
                response.read()
                return response.status
            finally:
                connection.close()

        try:
            with patch.object(dashboard_app, "ALLOWED_HOSTS",
                              dashboard_app.ALLOWED_HOSTS | {remote, remote + ":443"}), \
                 patch.object(dashboard_app, "ALLOWED_ORIGINS",
                              dashboard_app.ALLOWED_ORIGINS | {"https://" + remote}), \
                 patch.object(expert_debug, "events", return_value={"events": []}), \
                 patch.object(expert_debug, "set_mode", return_value={"mode": "detailed"}):
                self.assertEqual(request("GET", "/expert-debug", remote), 200)
                self.assertEqual(request("GET", "/expert-debug.js", remote), 200)
                self.assertEqual(request("GET", "/api/expert-debug/events?alias=treant", remote), 200)
                self.assertEqual(request("POST", "/api/expert-debug/mode", remote,
                                         "https://" + remote), 200)
                self.assertEqual(request("POST", "/api/expert-debug/mode", remote,
                                         "http://127.0.0.1:8020"), 403)
                self.assertEqual(request("GET", "/expert-debug", "evil.example"), 403)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_local_controls_work_without_operator_key(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard_app.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            forwarded = []
            def fake_gateway(handler, method, path, body=None):
                forwarded.append((method, path, body))
                handler._send(200, b'{}', "application/json")
            with patch.object(dashboard_app.Handler, "_gateway", new=fake_gateway):
                for origin, expected in (("http://127.0.0.1:8020", True),
                                         ("http://evil.example", False), (None, False)):
                    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    headers = {"Host": "127.0.0.1:8020", "Content-Type": "application/json"}
                    if origin is not None:
                        headers["Origin"] = origin
                    connection.request("POST", "/api/control/load", body='{"alias":"fast-chat"}', headers=headers)
                    response = connection.getresponse()
                    response.read()
                    if expected:
                        self.assertEqual(response.status, 200)
                        self.assertEqual(forwarded, [("POST", "/control/load", b'{"alias":"fast-chat"}')])
                    else:
                        self.assertEqual(response.status, 403)
                    connection.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_private_https_controls_require_matching_origin(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard_app.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        remote = "dashboard.example.ts.net"
        try:
            forwarded = []
            def fake_gateway(handler, method, path, body=None):
                forwarded.append((method, path, body))
                handler._send(200, b'{}', "application/json")
            with patch.object(dashboard_app, "ALLOWED_HOSTS", dashboard_app.ALLOWED_HOSTS | {remote, remote + ":443"}), patch.object(dashboard_app.Handler, "_gateway", new=fake_gateway):
                for host, origin, allowed in ((remote, "https://" + remote, True),
                                               (remote + ":443", "https://" + remote, True),
                                               (remote, "http://127.0.0.1:8020", False),
                                               (remote, "http://" + remote, False),
                                               ("evil.example", "https://evil.example", False)):
                    for action in ("load", "unload"):
                        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                        connection.request("POST", "/api/control/" + action, body='{"alias":"fast-chat"}',
                                           headers={"Host": host, "Origin": origin, "Content-Type": "application/json"})
                        response = connection.getresponse()
                        response.read()
                        self.assertEqual(response.status, 200 if allowed else 403)
                        if allowed:
                            self.assertEqual(forwarded[-1], ("POST", "/control/" + action, b'{"alias":"fast-chat"}'))
                        connection.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_delete_alias_control_uses_same_origin_guard(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard_app.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            forwarded = []
            def fake_gateway(handler, method, path, body=None):
                forwarded.append((method, path, body))
                handler._send(200, b'{}', "application/json")
            with patch.object(dashboard_app.Handler, "_gateway", new=fake_gateway):
                for origin, expected in (("http://127.0.0.1:8020", 200), ("http://evil.example", 403)):
                    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    connection.request("POST", "/api/control/delete-alias", body='{"alias":"fast-chat"}',
                                       headers={"Host": "127.0.0.1:8020", "Origin": origin,
                                                "Content-Type": "application/json"})
                    response = connection.getresponse()
                    response.read()
                    self.assertEqual(response.status, expected)
                    connection.close()
            self.assertEqual(forwarded, [("POST", "/control/delete-alias", b'{"alias":"fast-chat"}')])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_read_only_routes_and_host_guard(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard_app.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(board, "snapshot", return_value={"schema_version": 1}):
                for route, expected in (("/health", 200), ("/api/overview", 200), ("/api/live", 200), ("/", 200), ("/models", 200), ("/dashboard.js", 200), ("/state/model-api-key.txt", 404)):
                    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    connection.request("GET", route, headers={"Host": "127.0.0.1:8020"})
                    response = connection.getresponse()
                    response.read()
                    self.assertEqual(response.status, expected, route)
                    connection.close()
                connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                connection.request("POST", "/api/overview", headers={"Host": "127.0.0.1:8020"})
                response = connection.getresponse()
                response.read()
                self.assertEqual(response.status, 405)
                connection.close()
                connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                connection.request("GET", "/", headers={"Host": "evil.example"})
                response = connection.getresponse()
                response.read()
                self.assertEqual(response.status, 403)
                connection.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
