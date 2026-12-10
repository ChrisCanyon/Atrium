"""Every dashboard page carries the same Atrium brand and favicon."""
import http.client
from http.server import ThreadingHTTPServer
import re
import threading
import unittest
import xml.etree.ElementTree as ElementTree

from dashboard import server

BRAND_MARKUP = ('<a class="brand" href="/"><svg class="brand-mark" viewBox="0 0 32 32" aria-hidden="true">'
                '<use href="/atrium-mark.svg#mark"/></svg><span class="brand-name">atrium</span></a>')


class DashboardBrandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()

    def get(self, path):
        client = http.client.HTTPConnection("127.0.0.1", self.http.server_port, timeout=5)
        try:
            client.request("GET", path, headers={"Host": "127.0.0.1:8020"})
            response = client.getresponse()
            return response.status, response.getheader("Content-Type"), response.read()
        finally:
            client.close()

    def served_pages(self):
        return {path: filename for path, (filename, kind) in server.ASSETS.items() if kind.startswith("text/html")}

    def test_every_served_page_uses_the_shared_brand(self):
        for path in self.served_pages():
            with self.subTest(path=path):
                status, _, body = self.get(path)
                page = body.decode("utf-8")
                self.assertEqual(status, 200)
                self.assertEqual(page.count(BRAND_MARKUP), 1)
                self.assertIn('<link rel="icon" href="/favicon.svg" type="image/svg+xml">', page)
                self.assertNotIn("◌", page)

    def test_theme_loads_after_brand_so_private_themes_can_recolour_it(self):
        for path in self.served_pages():
            page = self.get(path)[2].decode("utf-8")
            if "/custom/dashboard-theme.css" in page:
                with self.subTest(path=path):
                    self.assertLess(page.index("/brand.css"), page.index("/custom/dashboard-theme.css"))

    def test_page_stylesheets_do_not_restyle_the_brand(self):
        for path, (filename, kind) in server.ASSETS.items():
            if kind.startswith("text/css") and filename != "brand.css":
                with self.subTest(stylesheet=filename):
                    css = (server.WEB / filename).read_text(encoding="utf-8")
                    self.assertIsNone(re.search(r"\.brand(?:-[a-z]+)?\s*\{", css))

    def test_brand_assets_are_valid_svg_and_css(self):
        for path in ("/atrium-mark.svg", "/favicon.svg"):
            with self.subTest(path=path):
                status, kind, body = self.get(path)
                self.assertEqual((status, kind), (200, "image/svg+xml"))
                ElementTree.fromstring(body)
        mark = ElementTree.fromstring(self.get("/atrium-mark.svg")[2])
        self.assertIsNotNone(mark.find("{http://www.w3.org/2000/svg}symbol[@id='mark']"))
        status, kind, body = self.get("/brand.css")
        self.assertEqual((status, kind), (200, "text/css; charset=utf-8"))
        self.assertIn(b"--brand-accent", body)


if __name__ == "__main__":
    unittest.main()
