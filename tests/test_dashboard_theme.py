"""Private themes are optional and never expose other operator files."""
import http.client
from http.server import ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from dashboard import server


class DashboardThemeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        binding = patch.object(server, "ROOT", self.root)
        binding.start()
        self.addCleanup(binding.stop)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def get(self, path):
        client = http.client.HTTPConnection("127.0.0.1", self.http.server_port, timeout=5)
        try:
            client.request("GET", path, headers={"Host": "127.0.0.1:8020"})
            response = client.getresponse()
            return response.status, response.getheader("Content-Type"), response.read()
        finally:
            client.close()

    def test_empty_install_has_valid_empty_stylesheet(self):
        status, kind, body = self.get("/custom/dashboard-theme.css")
        self.assertEqual((status, kind, body), (200, "text/css; charset=utf-8", b""))

    def test_only_named_stylesheet_is_served(self):
        (self.root / "custom").mkdir()
        (self.root / "custom/dashboard-theme.css").write_text("body{color:cyan}")
        (self.root / "custom/operator.txt").write_text("private-fixture")
        self.assertEqual(self.get("/custom/dashboard-theme.css")[2], b"body{color:cyan}")
        self.assertEqual(self.get("/custom/operator.txt")[0], 404)
        self.assertEqual(self.get("/custom/../custom/operator.txt")[0], 404)

    def test_oversized_theme_is_rejected(self):
        (self.root / "custom").mkdir()
        (self.root / "custom/dashboard-theme.css").write_bytes(b"x" * (256 * 1024 + 1))
        self.assertEqual(self.get("/custom/dashboard-theme.css")[0], 413)


if __name__ == "__main__":
    unittest.main()
