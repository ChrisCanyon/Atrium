import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class RepositoryBoundaryTests(unittest.TestCase):
    def test_default_modes_are_declared_and_domain_neutral(self):
        manifest = json.loads((ROOT / "config/source-truth.json").read_text())
        paths = list((ROOT / "config/openchamber/agents").glob("*.md"))
        self.assertEqual({p.name for p in paths}, set(manifest["openchamber_agent_files"]))
        for path in paths:
            self.assertNotIn("gmail_", path.read_text())
            self.assertNotIn("work_queue_", path.read_text())

    def test_extracted_files_are_not_shipped(self):
        for relative in ["scripts/openchamber-queue.py", "scripts/configure-openchamber-gmail.ps1",
                         "config/openchamber/plugins/work-queue.js", "config/openchamber/plugins/gmail-read-status.js",
                         "config/openchamber/agents/tools-wedding.md"]:
            self.assertFalse((ROOT / relative).exists(), relative)

    def test_source_truth_passes(self):
        result = subprocess.run([sys.executable, str(ROOT / "scripts/check_source_truth.py")], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
