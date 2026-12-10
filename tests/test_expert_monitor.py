"""The live expert monitor must stay read-only and route only to local models."""

import json
import unittest
from unittest.mock import patch
import urllib.error

from gateway import expert_monitor


def model_routes(manager="local", node="primary"):
    return {"aliases": {"treant": {"deployment": "flash"}},
            "deployments": {"flash": {"kind": "chat", "manager": manager,
                                      "node": node, "base_url": "http://127.0.0.1:8412"}}}


class Response:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def read(self, *_):
        return json.dumps({"status": "ok", "layer": 4, "experts": 2,
                           "gpu_mask": [7, 0], "ram_mask": [0, 7],
                           "observations": [12, 3]}).encode()


class ExpertMonitorTests(unittest.TestCase):
    def test_snapshot_reads_only_the_registered_loopback_runtime(self):
        opened = []

        class Opener:
            def open(self, request, timeout):
                opened.append((request.full_url, timeout))
                return Response()

        with patch.object(expert_monitor, "routes", model_routes), patch.object(
                expert_monitor.urllib.request, "build_opener", return_value=Opener()):
            result = expert_monitor.snapshot("treant", 4)
        self.assertEqual(opened, [("http://127.0.0.1:8412/expert-telemetry?layer=4", 0.35)])
        self.assertEqual(result["alias"], "treant")
        self.assertEqual(result["gpu_mask"], [7, 0])

    def test_unsupported_or_invalid_target_never_opens_a_connection(self):
        with patch.object(expert_monitor, "routes", lambda: model_routes(node="secondary")), patch.object(
                expert_monitor.urllib.request, "build_opener", side_effect=AssertionError("unexpected connection")):
            self.assertEqual(expert_monitor.snapshot("treant", 0)["status"], "unsupported")
            with self.assertRaises(ValueError):
                expert_monitor.snapshot("../treant", 0)
            with self.assertRaises(ValueError):
                expert_monitor.snapshot("treant", -1)

    def test_unloaded_model_is_reported_without_loading_it(self):
        class Opener:
            def open(self, *_args, **_kwargs):
                raise urllib.error.URLError("connection refused")

        with patch.object(expert_monitor, "routes", model_routes), patch.object(
                expert_monitor.urllib.request, "build_opener", return_value=Opener()):
            self.assertEqual(expert_monitor.snapshot("treant", 0)["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
