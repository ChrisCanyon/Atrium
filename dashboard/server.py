"""Local dashboard for OpenChamber sessions and model controls."""

import json
import re
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from gateway import service_ports


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
HOST, PORT = service_ports.HOST, service_ports.load()["dashboard"]
CONTROL = service_ports.url("control")
LOOPBACK_HOSTS = service_ports.loopback_hosts(PORT)
ALLOWED_HOSTS = set(LOOPBACK_HOSTS)
ALLOWED_ORIGINS = {"http://" + host for host in LOOPBACK_HOSTS}

try:
    remote = json.loads((ROOT / "state/gallery-remote-access.json").read_text(encoding="utf-8"))
    for name in remote.get("https_hosts", []):
        if isinstance(name, str) and re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", name):
            ALLOWED_HOSTS.update((name, name + ":443"))
            ALLOWED_ORIGINS.add("https://" + name)
except (OSError, ValueError, AttributeError):
    pass

ASSETS = {
    "/": ("dashboard.html", "text/html; charset=utf-8"),
    "/models": ("models.html", "text/html; charset=utf-8"),
    "/chat-lab": ("chat-lab.html", "text/html; charset=utf-8"),
    "/image-lab": ("image-lab.html", "text/html; charset=utf-8"),
    "/image-lab/studio": ("image-studio.html", "text/html; charset=utf-8"),
    "/expert-monitor": ("expert-overview.html", "text/html; charset=utf-8"),
    "/expert-debug": ("expert-debug.html", "text/html; charset=utf-8"),
    "/brand.css": ("brand.css", "text/css; charset=utf-8"),
    "/atrium-mark.svg": ("atrium-mark.svg", "image/svg+xml"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
    "/image-lab.css": ("image-lab.css", "text/css; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
    "/model-actions.js": ("model-actions.js", "text/javascript; charset=utf-8"),
    "/workspace.js": ("workspace.js", "text/javascript; charset=utf-8"),
    "/workspace.css": ("workspace.css", "text/css; charset=utf-8"),
    "/gateway-controls.js": ("gateway-controls.js", "text/javascript; charset=utf-8"),
    "/chat-lab.js": ("chat-lab.js", "text/javascript; charset=utf-8"),
    "/image-lab.js": ("image-lab.js", "text/javascript; charset=utf-8"),
    "/image-studio.css": ("image-studio.css", "text/css; charset=utf-8"),
    "/image-studio.js": ("image-studio.js", "text/javascript; charset=utf-8"),
    "/expert-monitor.css": ("expert-monitor.css", "text/css; charset=utf-8"),
    "/expert-monitor.js": ("expert-monitor.js", "text/javascript; charset=utf-8"),
    "/expert-overview.css": ("expert-overview.css", "text/css; charset=utf-8"),
    "/expert-overview.js": ("expert-overview.js", "text/javascript; charset=utf-8"),
    "/expert-debug.css": ("expert-debug.css", "text/css; charset=utf-8"),
    "/expert-debug.js": ("expert-debug.js", "text/javascript; charset=utf-8"),
}


class Handler(BaseHTTPRequestHandler):
    server_version = "AtriumDashboard/3"
    protocol_version = "HTTP/1.1"

    def _send(self, code, body, content_type, cache_control="no-store", extra_headers=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code, message):
        self._send(code, message.encode("utf-8"), "text/plain; charset=utf-8")

    def _json(self, code, value):
        self._send(code, json.dumps(value, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self):
        origin = self.headers.get("Origin")
        if origin is not None and origin not in ALLOWED_ORIGINS:
            return self._error(403, "cross-origin request rejected")
        if (self.headers.get("Host") or "").strip().lower() not in ALLOWED_HOSTS:
            return self._error(403, "unexpected Host header")
        path = self.path.split("?", 1)[0]
        if path in ("/health", "/api/status"):
            body = {"status": "ok", "service": "openchamber-dashboard"}
            return self._send(200, json.dumps(body).encode("utf-8"), "application/json; charset=utf-8")
        if path == "/api/workspace":
            from . import workspace
            return self._json(200, workspace.status())
        if path == "/api/workspace/render":
            from . import workspace
            return self._send(200, workspace.render(), "text/html; charset=utf-8",
                              extra_headers={"Content-Security-Policy": workspace.CONTENT_POLICY,
                                             "X-Content-Type-Options": "nosniff",
                                             "Referrer-Policy": "no-referrer"})
        if path == "/api/overview":
            try:
                from .sessions import snapshot
                body = json.dumps(snapshot(), ensure_ascii=False, allow_nan=False).encode("utf-8")
            except Exception:
                return self._error(500, "dashboard snapshot unavailable")
            return self._send(200, body, "application/json; charset=utf-8")
        if path == "/api/live":
            from . import live
            return self._json(200, live.snapshot())
        if path == "/api/request-status":
            from .inventory import request_status
            return self._json(200, request_status())
        if path == "/api/gateway":
            try:
                from gateway.manager import status
                body = json.dumps(status(), allow_nan=False).encode("utf-8")
            except Exception:
                import traceback
                traceback.print_exc()
                return self._error(503, "gateway status unavailable")
            return self._send(200, body, "application/json; charset=utf-8")
        if path == "/api/expert-monitor/targets":
            if not self._control_allowed(require_origin=False):
                return self._error(403, "local operator access required")
            from gateway import expert_monitor
            return self._json(200, {"targets": expert_monitor.targets()})
        if path == "/api/expert-monitor/snapshot":
            if not self._control_allowed(require_origin=False):
                return self._error(403, "local operator access required")
            from urllib.parse import parse_qs, urlsplit
            from gateway import expert_monitor
            query = parse_qs(urlsplit(self.path).query)
            try:
                alias = query.get("alias", [""])[0]
                layer = int(query.get("layer", ["0"])[0])
                return self._json(200, expert_monitor.snapshot(alias, layer))
            except (ValueError, KeyError) as error:
                return self._json(400, {"error": str(error)})
        if path == "/api/expert-debug/snapshot":
            if not self._control_allowed(require_origin=False):
                return self._error(403, "local operator access required")
            from urllib.parse import parse_qs, urlsplit
            from gateway import expert_debug
            alias = parse_qs(urlsplit(self.path).query).get("alias", [""])[0]
            try:
                return self._json(200, expert_debug.snapshot(alias))
            except ValueError as error:
                return self._json(400, {"error": str(error)})
            except RuntimeError as error:
                return self._json(503, {"error": str(error)})
        if path == "/api/expert-debug/events":
            if not self._control_allowed(require_origin=False):
                return self._error(403, "private operator access required")
            from urllib.parse import parse_qs, urlsplit
            from gateway import expert_debug
            query = parse_qs(urlsplit(self.path).query)
            try:
                alias = query.get("alias", [""])[0]
                since = int(query.get("since", ["0"])[0])
                return self._json(200, expert_debug.events(alias, since))
            except ValueError as error:
                return self._json(400, {"error": str(error)})
            except RuntimeError as error:
                return self._json(503, {"error": str(error)})
        if path.startswith("/api/image-studio/"):
            if not self._control_allowed(require_origin=False):
                return self._error(403, "local operator access required")
            from . import image_studio
            if path == "/api/image-studio/models":
                try:
                    return self._json(200, {"aliases": image_studio.image_aliases()})
                except Exception as error:
                    return self._json(503, {"error": str(error)})
            match = re.fullmatch(r"/api/image-studio/jobs/([0-9a-f]{24})", path)
            if match:
                job = image_studio.job_status(match[1])
                return self._json(200, job) if job else self._json(404, {"error": "Unknown job"})
            match = re.fullmatch(r"/api/image-studio/images/([0-9a-f]{24})", path)
            if match:
                image = image_studio.image_path(match[1])
                return self._send(200, image.read_bytes(), "image/png") if image else self._error(404, "image not found")
            return self._error(404, "not found")
        if path == "/api/profile-template":
            if not self._control_allowed(require_origin=False):
                return self._error(403, "local operator access required")
            from urllib.parse import parse_qs, urlsplit
            name = parse_qs(urlsplit(self.path).query).get("deployment", [""])[0]
            if not re.fullmatch(r"[a-z][a-z0-9-]{1,63}", name):
                return self._error(400, "invalid deployment")
            return self._gateway("GET", "/control/profile-template?deployment=" + name)
        if path == "/api/service-profile":
            if not self._control_allowed(require_origin=False):
                return self._error(403, "local operator access required")
            from urllib.parse import parse_qs, urlsplit
            name = parse_qs(urlsplit(self.path).query).get("deployment", [""])[0]
            if not re.fullmatch(r"[a-z][a-z0-9-]{1,63}", name):
                return self._error(400, "invalid deployment")
            return self._gateway("GET", "/control/service-profile?deployment=" + name)
        if path.startswith("/api/lab/") or path == "/api/lab":
            if not self._control_allowed(require_origin=False):
                return self._error(403, "local operator access required")
            return self._gateway("GET", self.path.replace("/api/lab", "/lab", 1))
        match = re.fullmatch(r"/api/image-lab/runs/(\d+)/(\d{3,4}-[1-3]\.png)", path)
        if match:
            if not self._control_allowed(require_origin=False):
                return self._error(403, "local operator access required")
            from control import store
            from gateway import registry
            try:
                run = store.image_run(registry.DATABASE, int(match[1]))
                if match[2] not in {step.get("image") for step in run["result"].get("steps", [])}:
                    return self._error(404, "image not found")
                body = (ROOT / "state/image-benchmarks" / match[1] / match[2]).read_bytes()
            except (KeyError, OSError):
                return self._error(404, "image not found")
            return self._send(200, body, "image/png")
        if path == "/custom/dashboard-theme.css":
            directory = ROOT / "custom"
            target = directory / "dashboard-theme.css"
            try:
                if not target.resolve().is_relative_to(directory.resolve()):
                    return self._error(404, "theme not found")
                if target.is_file():
                    with target.open("rb") as stream:
                        body = stream.read(256 * 1024 + 1)
                else:
                    body = b""
                if len(body) > 256 * 1024:
                    return self._error(413, "theme too large")
            except OSError:
                return self._error(404, "theme not found")
            return self._send(200, body, "text/css; charset=utf-8")
        if re.fullmatch(r"/sprites/[a-z][a-z0-9-]*\.(?:png|jpg)", path):
            try:
                body = (WEB / path.lstrip("/")).read_bytes()
            except OSError:
                return self._error(404, "sprite not found")
            content_type = "image/jpeg" if path.endswith(".jpg") else "image/png"
            return self._send(200, body, content_type, cache_control="public, max-age=3600")
        if path in ASSETS:
            filename, content_type = ASSETS[path]
            try:
                body = (WEB / filename).read_bytes()
            except OSError:
                return self._error(500, "dashboard asset unavailable")
            return self._send(200, body, content_type)
        return self._error(404, "not found")

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/expert-debug/mode":
            if not self._control_allowed(require_origin=True):
                self.close_connection = True
                return self._error(403, "private operator access required")
            try:
                count = int(self.headers.get("Content-Length", "0"))
                if not 0 < count <= 4096:
                    return self._json(413, {"error": "Invalid debug request size"})
                from gateway import expert_debug
                body = json.loads(self.rfile.read(count))
                return self._json(200, expert_debug.set_mode(
                    body.get("alias"), body.get("viewer"), body.get("mode")))
            except (ValueError, TypeError, AttributeError) as error:
                return self._json(400, {"error": str(error)})
            except RuntimeError as error:
                return self._json(503, {"error": str(error)})
        if path == "/api/image-studio/jobs":
            if not self._control_allowed(require_origin=True):
                return self._error(403, "local operator access required")
            try:
                count = int(self.headers.get("Content-Length", "0"))
                if not 0 < count <= 15 * 1024 * 1024:
                    return self._json(413, {"error": "Request exceeds 15 MiB"})
                from . import image_studio
                job_id = image_studio.start_job(json.loads(self.rfile.read(count)))
                return self._json(202, {"id": job_id})
            except (ValueError, TypeError) as error:
                return self._json(400, {"error": str(error)})
            except Exception as error:
                return self._json(503, {"error": str(error)})
        actions = {"/api/control/load": "/control/load", "/api/control/unload": "/control/unload",
                   "/api/control/alias": "/control/alias", "/api/control/delete-alias": "/control/delete-alias",
                   "/api/control/profile": "/control/profile",
                   "/api/control/activate": "/control/activate", "/api/control/deployment": "/control/deployment",
                   "/api/control/external-service": "/control/external-service",
                    "/api/control/service": "/control/service",
                   "/api/control/resources": "/control/resources", "/api/control/test-profile": "/control/test-profile",
                   "/api/control/deployment-port": "/control/deployment-port"}
        lab = path.startswith("/api/lab/")
        if path not in actions and not lab:
            return self._error(405, "unsupported action")
        if not self._control_allowed(require_origin=True):
            self.close_connection = True
            return self._error(403, "local operator access required")
        try:
            count = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._error(400, "invalid request")
        if not 0 < count <= (3 * 1024 * 1024 if lab else 131072):
            return self._error(413, "control request too large")
        target = path.replace("/api/lab", "/lab", 1) if lab else actions[path]
        return self._gateway("POST", target, self.rfile.read(count))

    def _control_allowed(self, require_origin):
        origin = self.headers.get("Origin")
        host = (self.headers.get("Host") or "").strip().lower()
        if self.client_address[0] != "127.0.0.1" or host not in ALLOWED_HOSTS:
            return False
        if host in LOOPBACK_HOSTS:
            expected_origin = "http://" + host
        else:
            # The configured private HTTPS proxy connects to this loopback listener.
            expected_origin = "https://" + host.removesuffix(":443")
        return origin == expected_origin if require_origin else origin is None or origin == expected_origin

    def _gateway(self, method, path, body=None):
        from gateway.manager import key, ADMIN_KEY
        request = urllib.request.Request(CONTROL + path, data=body,
                                         headers={"Authorization": "Bearer " + key(ADMIN_KEY),
                                                  "Content-Type": "application/json"}, method=method)
        try:
            timeout = 2400 if path == "/control/test-profile" else 900
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as response:
                if response.status < 300 and path in ("/control/load", "/control/unload"):
                    from . import sessions
                    sessions.invalidate()
                return self._send(response.status, response.read(3 * 1024 * 1024 + 1), "application/json; charset=utf-8")
        except urllib.error.HTTPError as error:
            return self._send(error.code, error.read(8192), "application/json; charset=utf-8")
        except OSError:
            return self._send(503, json.dumps({"error": {"message": "Control service unavailable"}}).encode("utf-8"),
                              "application/json; charset=utf-8")


def serve():
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"OpenChamber dashboard: http://{HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    serve()
