"""Opt-in mmap controls validate without changing unrelated profiles."""
import os
from pathlib import Path
import subprocess
import sys
import unittest

from gateway.runtime_adapters import validate_profile
from runtime_maintenance.process_memory import limit_working_set


class MmapMemoryOptions(unittest.TestCase):
    def settings(self):
        return {"runtime_path": "runtime/server.exe", "model_path": "models/model.gguf",
                "context_size": 4096, "load_mode": "mmap", "host": "127.0.0.1",
                "port": 8100, "node_id": "test-node", "mmap_prefetch": False,
                "working_set_limit_mib": 1024}

    def test_options_validate(self):
        validate_profile(self.settings(), Path.cwd())

    def test_invalid_options(self):
        for changes in ({"mmap_prefetch": 0}, {"mmap_prefetch": "false"},
                        {"working_set_limit_mib": True}, {"working_set_limit_mib": 0},
                        {"working_set_limit_mib": -1}, {"working_set_limit_mib": "1024"},
                        {"load_mode": "none"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_profile(self.settings() | changes, Path.cwd())

    @unittest.skipUnless(os.name == "nt", "Windows working-set API")
    def test_limit_on_owned_child(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            result = limit_working_set(child.pid, 256 * 1024 * 1024)
            self.assertEqual(result["pid"], child.pid)
            self.assertLessEqual(result["maximum_bytes"], 256 * 1024 * 1024)
            self.assertTrue(result["flags"] & 4)
        finally:
            child.terminate()
            child.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
