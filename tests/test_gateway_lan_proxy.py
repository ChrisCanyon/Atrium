"""Focused local tests for the LAN inference boundary and named auth."""

import http.client
import contextlib
import io
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import importlib.util
spec = importlib.util.spec_from_file_location('gateway_lan_proxy', Path(__file__).resolve().parents[1] / 'scripts/gateway-lan-proxy.py')
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)


class FakeGateway(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.headers_received = dict(self.headers)
        if self.headers.get("Authorization") not in ("Bearer laptop-token", "") and self.path != "/health":
            self.send_error(401)
            return
        data = b'{"data":[]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.headers.get("Authorization") not in ("Bearer laptop-token", "") and self.path != "/health":
            self.send_error(401)
            return
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b'data: {"token":"a"}\n\n')
        self.wfile.flush()
        self.wfile.write(b'data: [DONE]\n\n')
        self.wfile.flush()


class GatewayLANProxyTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        key = Path(self.temp.name) / "gateway-key.txt"
        key.write_text("upstream-key\n", encoding="ascii")
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), FakeGateway)
        self.upstream_thread = threading.Thread(target=self.upstream.serve_forever, daemon=True)
        self.upstream_thread.start()
        self.upstream_patch = patch.object(proxy, "UPSTREAM_PORT", self.upstream.server_port)
        self.upstream_patch.start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), proxy.GatewayLANHandler)
        self.server.audit_lock = threading.Lock()
        self.server.config_path = key
        self.config = {
            "bind_ip": "127.0.0.1", "port": self.server.server_port,
        }
        self.config_patch = patch.object(
            proxy, "read_config",
            return_value=(self.config, ipaddress.ip_network("127.0.0.0/8")))
        self.config_patch.start()
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()
        self.config_patch.stop()
        self.upstream_patch.stop()
        self.temp.cleanup()

    def request(self, method, path, token="laptop-token", host=None, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Host": host or f"127.0.0.1:{self.server.server_port}"}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        result = response.status, response.read(), response.getheader("Content-Type")
        connection.close()
        return result

    def test_named_token_and_route_filter(self):
        self.assertEqual(self.request("GET", "/v1/models")[:2], (200, b'{"data":[]}'))
        self.assertEqual(self.upstream.headers_received['Authorization'], 'Bearer laptop-token')
        self.assertNotIn('X-Atrium-Client', self.upstream.headers_received)
        self.assertEqual(self.request("GET", "/v1/models", token="wrong")[0], 401)
        self.assertEqual(self.request("GET", "/internal/control/status")[0], 404)
        self.assertEqual(self.request("GET", "/control/status")[0], 404)
        self.assertEqual(self.request("GET", "/v1/models", host="evil.example")[0], 403)

    def test_stream_and_health(self):
        status, body, kind = self.request("POST", "/v1/chat/completions", body=b"{}")
        self.assertEqual((status, kind), (200, "text/event-stream"))
        self.assertIn(b'data: {"token":"a"}', body)
        self.assertIn(b"data: [DONE]", body)
        self.assertEqual(self.request("GET", "/health", token=None)[0], 200)

    def test_audit_never_contains_bodies_or_rejected_path_text(self):
        output = io.StringIO()
        audited = threading.Event()
        completed = []
        original = proxy.GatewayLANHandler._audit

        def audit(handler, *args):
            original(handler, *args)
            completed.append(True)
            if len(completed) == 2:
                audited.set()

        with contextlib.redirect_stdout(output), patch.object(proxy.GatewayLANHandler, '_audit', audit):
            self.assertEqual(self.request("POST", "/v1/chat/completions",
                                          body=b'{"private":"synthetic-content-canary"}')[0], 200)
            self.assertEqual(self.request("GET", "/synthetic-content-canary")[0], 404)
            # The response may arrive before the handler's finally-block audit.
            self.assertTrue(audited.wait(2), 'Both request audits must complete')
        self.assertNotIn("synthetic-content-canary", output.getvalue())
        self.assertIn('"path":"unpublished"', output.getvalue())


if __name__ == "__main__":
    unittest.main()
