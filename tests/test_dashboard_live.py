"""The fast dashboard feed reads only bounded local model telemetry."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dashboard import live


class FakeProcess:
    def create_time(self):
        return 1234.5


class DashboardLiveTests(unittest.TestCase):
    def test_questwend_prefill_rate_uses_current_log_without_node_probe(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            launch = root / "state/launch/treant.json"
            launch.parent.mkdir(parents=True)
            launch.write_text(json.dumps({"runtime_kind": "questwend"}), encoding="utf-8")
            pid = root / "state/deployments/treant/model.pid"
            pid.parent.mkdir(parents=True)
            pid.write_text("123", encoding="ascii")
            row = {"deployment_id": "treant", "node_id": "node-3090",
                   "instance_id": "node-3090:123:1234", "configured_context": 180224}
            log = ("QuestWend server:\n[12:00:00] req: 8000 tok, KV reuse 0 (none), prefill 8000\n"
                   "  [12:00:01] prefill 4096/8000 (51%) 40 tok/s\n")
            with patch.object(live, "ROOT", root), \
                 patch.object(live.hardware, "local_deployments", return_value=[row]), \
                 patch.object(live.psutil, "Process", return_value=FakeProcess()), \
                 patch.object(live, "runtime_log_tail", return_value=(log, 0.2)):
                result = live.snapshot()
            model = result["models"]["treant"]
            self.assertEqual(model["state"], "prefill")
            self.assertEqual(model["prefill_tps"], 40.0)
            self.assertEqual(model["prefill"]["processed_tokens"], 4096)
            self.assertNotIn("sample_age_seconds", model["prefill"])

    def test_stale_process_identity_is_ignored(self):
        with patch.object(live.hardware, "local_deployments", return_value=[{
            "deployment_id": "treant", "instance_id": "node-3090:123:1234",
            "node_id": "node-3090", "configured_context": 180224,
        }]), patch.object(live, "ROOT", Path("C:/nonexistent")):
            self.assertEqual(live.snapshot(), {"models": {}})


if __name__ == "__main__":
    unittest.main()
