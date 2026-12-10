import http.client
from http.server import ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from dashboard import server, workspace


class WorkspaceTests(unittest.TestCase):
    def test_publish_replaces_the_canvas_and_clear_removes_it(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(workspace, "DOCUMENT", Path(directory) / "canvas.html"):
            self.assertFalse(workspace.status()["available"])
            first = workspace.publish("<h1>First experiment</h1>")
            self.assertEqual(workspace.publish("<h1>First experiment</h1>"), first)
            second = workspace.publish("<svg><text>New graph</text></svg>")
            self.assertNotEqual(second["revision"], first["revision"])
            self.assertNotIn(b"First experiment", workspace.content())
            self.assertFalse(workspace.clear()["available"])

    def test_render_keeps_scripts_isolated_and_cannot_be_written_over_http(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(workspace, "DOCUMENT", Path(directory) / "canvas.html"):
            workspace.publish("<script>document.body.textContent='Interactive graph'</script>")
            app = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            thread = threading.Thread(target=app.serve_forever, daemon=True)
            thread.start()
            try:
                connection = http.client.HTTPConnection(*app.server_address, timeout=5)
                connection.request("GET", "/api/workspace/render", headers={"Host": "127.0.0.1:8020"})
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                policy = response.getheader("Content-Security-Policy")
                self.assertIn("sandbox allow-scripts", policy)
                self.assertIn("connect-src 'none'", policy)
                self.assertNotIn("allow-same-origin", policy)
                self.assertIn(b"Interactive graph", response.read())
                connection.close()
                connection = http.client.HTTPConnection(*app.server_address, timeout=5)
                connection.request("POST", "/api/workspace", body="<h1>Overwrite</h1>", headers={"Host": "127.0.0.1:8020", "Content-Type": "text/html"})
                response = connection.getresponse()
                self.assertGreaterEqual(response.status, 400)
                response.read()
                self.assertIn(b"Interactive graph", workspace.content())
                connection.close()
            finally:
                app.shutdown()
                app.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
