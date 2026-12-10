"""Check persisted MTP options and reject invalid launch settings through the API."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gateway import registry, server
from tests import test_gateway


class MTPProfileTests(test_gateway.GatewayTests):
    def profile_settings(self):
        return {"model_path": "models/test.gguf", "runtime_path": "runtime/llama-server.exe",
                "node_id": "node-3090", "host": "127.0.0.1", "port": 8130,
                "context_size": 8192, "spec_type": "draft-mtp", "spec_draft_n_max": 2,
                "mmproj_offload": False, "reasoning_budget": -1}

    def test_round_trip_mtp_options(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(registry, "ROOT", Path(directory)), \
             patch.object(server.Handler, "_local_control", return_value=True), \
             patch.object(server.manager, "key", return_value="admin"):
            (Path(directory) / "config.json").write_text(json.dumps({"node_id": "node-3090"}))
            code, response = self.request("/control/profile", {
                "name": "trained-mtp", "settings": self.profile_settings()}, token="Bearer admin")
            self.assertEqual(code, 201, response)
            saved = json.loads((Path(directory) / response["profile"]).read_text())
            self.assertEqual(saved["spec_type"], "draft-mtp")
            self.assertEqual(saved["spec_draft_n_max"], 2)
            self.assertIs(saved["mmproj_offload"], False)
            self.assertEqual(saved["reasoning_budget"], -1)

    def test_reject_invalid_mtp_options(self):
        variants = [{"spec_type": "unverified"}, {"spec_draft_n_max": 0},
                    {"spec_draft_n_max": True}, {"spec_draft_n_max": 17},
                    {"spec_type": "none"}, {"mmproj_offload": "false"}]
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(registry, "ROOT", Path(directory)), \
             patch.object(server.Handler, "_local_control", return_value=True), \
             patch.object(server.manager, "key", return_value="admin"):
            for index, changes in enumerate(variants):
                with self.subTest(changes=changes):
                    code, response = self.request("/control/profile", {
                        "name": "invalid-" + str(index),
                        "settings": self.profile_settings() | changes}, token="Bearer admin")
                    self.assertEqual(code, 400, response)


if __name__ == "__main__":
    suite = unittest.TestSuite(MTPProfileTests(name) for name in (
        "test_round_trip_mtp_options", "test_reject_invalid_mtp_options"))
    outcome = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not outcome.wasSuccessful())
