"""Content canaries for the inference boundary and private native launch."""
import contextlib
import http.client
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from gateway import runtime_adapters, server

CANARY = "synthetic-private-content-7ce40d"


class PrivacyContracts(unittest.TestCase):
    def test_private_mode_requires_boolean_and_is_llama_only(self):
        settings = dict(model_path="model.gguf", node_id="test", host="127.0.0.1",
                        port=8456, context_size=4096)
        for value in (True, False):
            runtime_adapters.validate_profile(dict(settings, no_content_logging=value), Path.cwd())
        for value in ("false", 1, None):
            with self.assertRaisesRegex(ValueError, "no_content_logging"):
                runtime_adapters.validate_profile(dict(settings, no_content_logging=value), Path.cwd())
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            runtime_adapters.validate_profile(dict(settings, runtime_kind="questwend", no_content_logging=True), Path.cwd())

    def test_native_launcher_discards_both_streams_and_inherited_log_file(self):
        # Execute the exact launcher code against a child that bypasses native
        # logging and writes directly to OS stdout/stderr.
        source = (Path(__file__).resolve().parents[1] / "scripts/start-model.ps1").read_text()
        code = source.split("$launchCode = @'\n", 1)[1].split("\n'@", 1)[0]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            done = root / "done.json"
            script = ("import json,os,sys;from pathlib import Path;"
                      f"print({CANARY!r});print({CANARY!r},file=sys.stderr);"
                      f"Path({str(done)!r}).write_text(json.dumps([k for k in os.environ "
                      "if k.startswith(('LLAMA_LOG_','LLAMA_ARG_LOG_'))]))")
            environment = dict(os.environ, LLAMA_ARG_LOG_FILE=str(root / "leak.log"), LLAMA_LOG_FILE="leak2.log")
            run = subprocess.run([sys.executable, "-c", code],
                                 input=json.dumps(dict(exe=sys.executable, root=str(root), args=["-c", script])),
                                 text=True, capture_output=True, env=environment, timeout=15)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertTrue(run.stdout.strip().isdigit())
            import psutil
            try:
                # The completion file can precede process teardown. Windows
                # retains the child's cwd until exit, so wait before cleanup.
                child = psutil.Process(int(run.stdout.strip()))
                child.wait(timeout=10)
            except psutil.NoSuchProcess:
                pass
            self.assertNotIn(CANARY, run.stdout + run.stderr)
            import time
            limit = time.monotonic() + 10
            while not done.exists() and time.monotonic() < limit:
                time.sleep(.05)
            self.assertEqual(json.loads(done.read_text()), [])
            self.assertEqual([path.name for path in root.iterdir()], ["done.json"])

    def test_unhandled_gateway_errors_do_not_log_exception_content(self):
        gateway = server.GatewayHTTPServer(("127.0.0.1", 0), server.Handler)
        self.addCleanup(gateway.server_close)
        with self.assertLogs(level="ERROR") as logs:
            try:
                raise AssertionError(CANARY)
            except AssertionError:
                gateway.handle_error(None, (CANARY, 1))
        self.assertEqual(logs.output, ["ERROR:root:Unhandled gateway connection failure"])

    def test_plain_streaming_tool_and_error_bodies_are_not_logged(self):
        class Backend(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.server.received.append(value)
                content = {"model": "physical", "choices": [{"message": {
                    "role": "assistant", "content": CANARY,
                    "tool_calls": [{"id": "test", "type": "function", "function": {
                        "name": "local_tool", "arguments": json.dumps({"value": CANARY})}}]}}]}
                body = json.dumps(content).encode()
                if value.get("stream"):
                    body = b"data: " + body + b"\n\ndata: [DONE]\n\n"
                status = 400 if value.get("test_error") else 200
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream" if value.get("stream") else "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        backend = ThreadingHTTPServer(("127.0.0.1", 0), Backend)
        backend.received = []
        gateway = server.GatewayHTTPServer(("127.0.0.1", 0), server.Handler)
        workers = [threading.Thread(target=s.serve_forever, daemon=True) for s in (backend, gateway)]
        for worker in workers:
            worker.start()
        routes = {"aliases": {"m16": {"deployment": "test"}}, "deployments": {"test": {
            "model": "physical", "base_url": f"http://127.0.0.1:{backend.server_port}"}}}
        capture = io.StringIO()
        try:
            with contextlib.redirect_stdout(capture), contextlib.redirect_stderr(capture), \
                    patch.object(server.manager, "key", return_value="synthetic-key"), \
                    patch.object(server.registry, "load", return_value=routes), \
                    patch.object(server.manager, "select_alias", return_value="test"), \
                    patch.object(server.manager, "end"):
                for extra in ({}, {"stream": True}, {"test_error": True}):
                    connection = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=5)
                    body = dict(model="m16", messages=[{"role": "user", "content": CANARY}], **extra)
                    connection.request("POST", "/v1/chat/completions", json.dumps(body),
                                       {"Authorization": "Bearer synthetic-key", "Content-Type": "application/json"})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 400 if extra.get("test_error") else 200)
                    self.assertIn(CANARY, response.read().decode())
                    connection.close()
            self.assertEqual(capture.getvalue(), "")
            self.assertEqual(len(backend.received), 3)
            self.assertTrue(all(row["messages"][0]["content"] == CANARY for row in backend.received))
        finally:
            for service in (gateway, backend):
                service.shutdown()
                service.server_close()
            for worker in workers:
                worker.join(timeout=2)
