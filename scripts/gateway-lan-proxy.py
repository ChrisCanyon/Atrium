"""LAN-only, named-token bridge for the Atrium inference API.

The gateway stays bound to loopback. This bridge forwards only published /v1
inference routes and /health; it never forwards control or internal routes.
The gateway authenticates named client API keys; this bridge preserves them unchanged.
"""

import argparse
from http.client import HTTPException
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from pathlib import Path
import sys
import threading
import time
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gateway import service_ports
from gateway.request_lifecycle import ClientConnection

UPSTREAM_HOST, UPSTREAM_PORT = service_ports.HOST, service_ports.load()["gateway"]
MAX_REQUEST = 16 * 1024 * 1024
ROUTES = {
    "GET": {"/health", "/v1/models", "/v1/inventory", "/v1/client"},
    "POST": {"/v1/chat/completions", "/v1/images/generations", "/v1/images/edits",
             "/v1/audio/speech", "/v1/audio/transcriptions"},
}
RESPONSE_HEADERS = {"content-type", "content-length", "cache-control", "etag",
                    "content-disposition", "x-request-id", "retry-after"}


def read_config(path):
    config = json.loads(path.read_text(encoding="utf-8"))
    bind_ip = ipaddress.ip_address(config["bind_ip"])
    subnet = ipaddress.ip_network(config["allowed_subnet"], strict=True)
    if bind_ip not in subnet or bind_ip.is_loopback or not isinstance(bind_ip, ipaddress.IPv4Address):
        raise ValueError("Bind IP must be a non-loopback IPv4 address in the allowed LAN")
    port = int(config["port"])
    if not 1024 <= port <= 65535:
        raise ValueError("Invalid LAN port")
    return config, subnet


class GatewayLANHandler(BaseHTTPRequestHandler):
    # HTTP/1.0 framing closes the response after SSE or other streamed content.
    protocol_version = "HTTP/1.0"
    server_version = "AtriumGatewayLAN/1"

    def log_message(self, format, *args):
        pass  # Do not log prompts, queries, tokens, or Authorization headers.

    def _error(self, status, message):
        body = json.dumps({"error": {"message": message}}).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _audit(self, client, path, status, started):
        # Rejected URLs may contain private text. Log only fixed published paths.
        path = path if path in ROUTES.get(self.command, set()) else "unpublished"
        row = {"at": int(time.time()), "client": client, "method": self.command,
               "path": path, "status": status, "duration_ms": round((time.monotonic() - started) * 1000)}
        with self.server.audit_lock:
            print(json.dumps(row, separators=(",", ":")), flush=True)

    def do_GET(self):
        self._forward()

    def do_POST(self):
        self._forward()

    def do_OPTIONS(self):
        self._error(405, "Browser origins need an explicit allowlist")

    def _forward(self):
        started = time.monotonic()
        client = "unauthenticated"
        path = "invalid"
        status = 500
        upstream = None
        guard = None
        sent = False
        try:
            config, subnet = read_config(self.server.config_path)
            if ipaddress.ip_address(self.client_address[0]) not in subnet:
                status = 403
                return self._error(status, "Outside the allowed LAN")
            if self.headers.get("Host") != f"{config['bind_ip']}:{config['port']}":
                status = 403
                return self._error(status, "Unexpected Host")
            if self.headers.get("Origin") is not None:
                status = 403
                return self._error(status, "Browser origin not configured")
            parsed = urlsplit(self.path)
            if parsed.scheme or parsed.netloc or parsed.fragment or parsed.query:
                status = 400
                return self._error(status, "Invalid API path")
            path = parsed.path
            if path not in ROUTES.get(self.command, set()):
                status = 404
                return self._error(status, "Endpoint not published on LAN")
            header = self.headers.get('Authorization', '')
            if path != '/health' and not header.startswith('Bearer '):
                status = 401
                return self._error(status, 'Named client API key required')
            client = 'api-client' if path != '/health' else 'health'
            raw_length = self.headers.get("Content-Length", "0")
            try:
                length = int(raw_length)
            except ValueError:
                status = 400
                return self._error(status, "Invalid request length")
            if length < 0 or length > MAX_REQUEST or (self.command == "POST" and not length):
                status = 413
                return self._error(status, "Request length outside gateway limit")
            body = self.rfile.read(length) if length else None
            headers = {"Host": f"{UPSTREAM_HOST}:{UPSTREAM_PORT}",
                       "Authorization": header, "Connection": "close"}
            for name in ("Content-Type", "Accept"):
                if self.headers.get(name):
                    headers[name] = self.headers[name]
            guard = ClientConnection(self.connection)
            guard.start()
            upstream = HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=15)
            upstream.connect()
            upstream.sock.settimeout(None)  # Queue duration belongs to the client.
            guard.bind(upstream.sock)
            upstream.request(self.command, path, body=body, headers=headers)
            response = upstream.getresponse()
            status = response.status
            self.send_response(status)
            for name, value in response.getheaders():
                if name.lower() in RESPONSE_HEADERS:
                    self.send_header(name, value)
            self.send_header("Connection", "close")
            self.end_headers()
            sent = True
            self.close_connection = True
            while chunk := response.read1(64 * 1024):
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            status = 499
        except (OSError, ValueError, KeyError, HTTPException):
            if not sent and not self.wfile.closed:
                try:
                    status = 502
                    self._error(status, "Gateway LAN bridge unavailable")
                except (BrokenPipeError, ConnectionResetError):
                    pass
        finally:
            if guard is not None:
                guard.close()
            if upstream is not None:
                upstream.close()
            self._audit(client, path, status, started)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("serve",))
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    config, subnet = read_config(args.config)
    server = ThreadingHTTPServer((config["bind_ip"], int(config["port"])), GatewayLANHandler)
    server.config_path = args.config
    server.audit_lock = threading.Lock()
    server.daemon_threads = True
    print(f"Gateway LAN bridge: http://{config['bind_ip']}:{config['port']} ({subnet})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
