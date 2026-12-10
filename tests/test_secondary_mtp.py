"""Regression checks for saved secondary runtimes and MTP option isolation."""
from contextlib import ExitStack
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from control import store
from gateway import activations, manager, registry, worker_profiles

spec = importlib.util.spec_from_file_location("remote_profile", ROOT / "scripts/remote-model-profile.py")
remote_profile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(remote_profile)


class SecondaryMTPTests(unittest.TestCase):
    def test_saved_secondary_profile_activation_and_launch_rollback(self):
        for fail_launch in (False, True):
            with self.subTest(fail_launch=fail_launch), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path = root / "profiles/custom/mtp.json"
                path.parent.mkdir(parents=True)
                settings = {"host": "127.0.0.1", "node_id": "node-secondary", "port": 8011,
                            "model_path": "models/qwen.gguf", "runtime_path": "runtime/new/llama-server.exe",
                            "context_size": 131072, "parallel": 1,
                            "spec_type": "draft-mtp", "spec_draft_n_max": 2, "mmproj_offload": False}
                path.write_text(json.dumps(settings))
                (root / "state").mkdir()
                (root / "state/cluster-observer-config.json").write_text(json.dumps({"nodes": [
                    {"id": "local"}, {"id": "node-secondary", "ssh": {}}]}))
                row = {"manager": "secondary-secondary-reasoning", "node": "secondary",
                       "remote_port": 8011, "resource_group": "secondary-gpu", "model": "qwen",
                       "context": 65536, "profile": "profiles/custom/old.json"}
                routes = {"deployments": {"test-secondary": row}, "aliases": {}}
                with ExitStack() as stack:
                    for obj, name, value in ((manager, "ROOT", root), (worker_profiles, "ROOT", root),
                                             (manager, "ACTIVE", {}), (manager, "TESTING_NODES", set())):
                        stack.enter_context(patch.object(obj, name, value))
                    stack.enter_context(patch.object(store, "materialize_profile", return_value=path))
                    stack.enter_context(patch.object(store, "named_profile", return_value={"id": 2}))
                    stack.enter_context(patch.object(store, "deployment_configuration", return_value={"id": 1}))
                    staged = stack.enter_context(patch.object(activations, "stage"))
                    rollback = stack.enter_context(patch.object(activations, "rollback"))
                    stack.enter_context(patch.object(activations, "finish"))
                    stack.enter_context(patch.object(manager, "_owned", return_value={}))
                    stack.enter_context(patch.object(registry, "load", return_value=routes))
                    saved = stack.enter_context(patch.object(registry, "save"))
                    stack.enter_context(patch.object(registry, "validate"))
                    stack.enter_context(patch.object(manager, "ready", return_value=False))
                    stack.enter_context(patch.object(manager, "_node_reserved", return_value=False))
                    stack.enter_context(patch.object(manager, "_secondary_node_id", return_value="node-secondary"))
                    ensured = stack.enter_context(patch.object(manager, "ensure", side_effect=RuntimeError("launch failed") if fail_launch else None))
                    if fail_launch:
                        with self.assertRaisesRegex(RuntimeError, "launch failed"):
                            manager.activate_profile("test-secondary", "mtp")
                        self.assertEqual(staged.call_args.args[2], routes)
                        rollback.assert_called_once()
                    else:
                        outcome = manager.activate_profile("test-secondary", "mtp")
                        self.assertTrue(outcome["activated"])
                        active = ensured.call_args.args[1]["deployments"]["test-secondary"]
                        self.assertEqual(active["profile"], "profiles/custom/mtp.json")
                        self.assertEqual(active["context"], 131072)

    def test_new_runtime_must_be_a_real_asset_inside_node_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("models/qwen.gguf", "runtime/new/llama-server.exe"):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            current = {"node_id": "secondary", "port": 8011, "runtime_path": "runtime/old/llama-server.exe"}
            target = {**current, "host": "127.0.0.1", "context_size": 131072,
                      "runtime_path": "runtime/new/llama-server.exe", "model_path": "models/qwen.gguf"}
            with patch.object(remote_profile, "ROOT", root):
                remote_profile.validate_target(target, current)
                for invalid in ("../outside.exe", "runtime/missing.exe"):
                    with self.subTest(runtime=invalid), self.assertRaisesRegex(ValueError, "asset unavailable"):
                        remote_profile.validate_target(dict(target, runtime_path=invalid), current)
                with self.assertRaisesRegex(ValueError, "loopback endpoint"):
                    remote_profile.validate_target(dict(target, host="0.0.0.0"), current)

    def test_switching_workers_does_not_inherit_another_models_mtp(self):
        original = {"spec_type": "draft-mtp", "spec_draft_n_max": 2, "mmproj_offload": False}
        target = worker_profiles.build("fast-chat", 4096, original)
        for key in original:
            self.assertNotIn(key, target)


if __name__ == "__main__":
    unittest.main(verbosity=2)
