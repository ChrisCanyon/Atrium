"""Integrity gates for node-local preloaded model weights."""

import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from control import replica_files, replicas


class ReplicaTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "models").mkdir()
        self.path = self.root / "models/test.gguf"
        self.path.write_bytes(b"verified test weights")
        self.manifest = {"version": 1, "model_id": "test", "files": [{"path": "models/test.gguf",
            "bytes": self.path.stat().st_size, "sha256": hashlib.sha256(self.path.read_bytes()).hexdigest()}]}

    def test_checksum_verification_and_changed_file(self):
        self.assertFalse(replica_files.inspect_replica(self.root, self.manifest)["ready"])
        self.assertTrue(replica_files.inspect_replica(self.root, self.manifest, verify=True)["ready"])
        # An independent status call models a fresh process after restart.
        self.assertTrue(replica_files.inspect_replica(self.root, self.manifest)["ready"])
        self.path.write_bytes(b"changed test weights!")
        self.assertFalse(replica_files.inspect_replica(self.root, self.manifest)["ready"])
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            replica_files.inspect_replica(self.root, self.manifest, verify=True)

    def test_model_paths_cannot_escape(self):
        self.manifest["files"][0]["path"] = "models/../../outside.gguf"
        with self.assertRaisesRegex(ValueError, "escapes"):
            replica_files.inspect_replica(self.root, self.manifest)

    def plan(self):
        self.path.write_bytes(b"x" * (11 * 1024 * 1024))
        item = self.manifest["files"][0]
        item.update(bytes=self.path.stat().st_size, sha256=hashlib.sha256(self.path.read_bytes()).hexdigest(),
                    tensors=[{"name": "blk.12.ffn_exps.weight", "offset": 0, "bytes": self.path.stat().st_size}])
        return replicas.assignment_plan(self.manifest, r"^blk\.12\.")

    def test_cache_requires_verified_replica(self):
        plan = self.plan()
        with self.assertRaisesRegex(RuntimeError, "Verify"):
            replica_files.prepare_cache(self.root, plan)

    def test_plan_edit_invalidates_identity(self):
        plan = self.plan()
        plan["assignments"][0]["offset"] = 1
        with self.assertRaises(ValueError):
            replica_files.validate_plan(plan)

    def test_prepare_cache_is_repeatable_and_reports_persistent_location(self):
        plan = self.plan()
        replica_files.inspect_replica(self.root, plan, verify=True)
        helper = self.root / "runtime/rpc-cache/seed_rpc_cache.exe"
        helper.parent.mkdir(parents=True)
        helper.touch()
        cache_file = self.root / "state/rpc-cache/rpc/0123456789abcdef"

        def prepare(*args, **kwargs):
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.path, cache_file)
            entry = {"tensor": plan["assignments"][0]["name"], "bytes": plan["assignments"][0]["bytes"],
                     "hash": cache_file.name}
            from subprocess import CompletedProcess
            return CompletedProcess(args[0], 0, stdout=json.dumps(entry) + "\n", stderr="")

        with patch("control.replica_files.subprocess.run", side_effect=prepare) as run:
            result = replica_files.prepare_cache(self.root, plan)
            self.assertTrue(result["ready"])
            self.assertEqual(result["rpc_arguments"], ["--cache"])
            self.assertEqual(Path(result["rpc_environment"]["LLAMA_CACHE"]), cache_file.parent.parent.resolve())
            self.assertTrue(replica_files.prepare_cache(self.root, plan)["ready"])
            self.assertEqual(run.call_count, 1)
        cache_file.unlink()
        self.assertFalse(replica_files.cache_status(self.root, plan)["ready"])


if __name__ == "__main__":
    unittest.main()
