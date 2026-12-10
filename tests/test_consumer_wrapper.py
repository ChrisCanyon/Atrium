"""The compatibility launcher delegates credentials and behavior to the client."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("consumer_wrapper", ROOT / "scripts/atrium.py")
wrapper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wrapper)


class WrapperTests(unittest.TestCase):
    def test_consumer_commands_never_inject_internal_keys_or_local_url(self):
        observed = []
        cli = ModuleType("atrium_client.cli")
        cli.main = lambda argv: observed.append((argv, dict(os.environ))) or 0
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "client/src").mkdir(parents=True)
            for explicit in ({}, {"ATRIUM_URL": "https://gateway.example", "ATRIUM_API_KEY_FILE": "named.key"}):
                with patch.object(wrapper, "ROOT", root), patch.dict(os.environ, explicit, clear=True), patch.dict(sys.modules, {"atrium_client.cli": cli}), patch.object(sys, "path", list(sys.path)):
                    for argv in (["connect", "https://gateway.example", "--key-file", "named.key"], ["inventory"], ["npc", "--help"]):
                        self.assertEqual(wrapper.main(argv), 0)
                        self.assertEqual(observed[-1], (argv, explicit))

    def test_legacy_operator_commands_use_canonical_operator_cli(self):
        calls = []
        with patch.object(wrapper.runpy, "run_path", return_value={"main": lambda argv: calls.append(argv) or 0}) as run:
            self.assertEqual(wrapper.main(["status"]), 0)
            self.assertEqual(wrapper.main(["lease-worker", "example", "owner"]), 0)
        self.assertEqual(calls, [["status"], ["lease-worker", "example", "owner"]])
        self.assertEqual(Path(run.call_args.args[0]), ROOT / "scripts/cluster-admin.py")

    def test_quickstart_uses_installable_commands_and_valid_import_name(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("model-import primary model.gguf", text)
        self.assertNotIn("model-import primary ./models/", text)
        self.assertIn("./scripts/atrium.ps1 connect", text)
        self.assertNotIn("\natrium ", text)
