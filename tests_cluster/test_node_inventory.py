import json
import math
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import node_inventory as inv


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.errors = []

    def tearDown(self):
        self.tmp.cleanup()

    def make_psutil(self, **overrides):
        class NoSuchProcess(Exception):
            pass

        class AccessDenied(Exception):
            pass

        ns = SimpleNamespace(
            cpu_count=mock.Mock(return_value=8),
            cpu_percent=mock.Mock(return_value=12),
            virtual_memory=mock.Mock(
                return_value=SimpleNamespace(total=100, available=20)
            ),
            Process=mock.Mock,
            NoSuchProcess=NoSuchProcess,
            AccessDenied=AccessDenied,
        )
        for key, value in overrides.items():
            setattr(ns, key, value)
        return ns

    def test_cpu_valid(self):
        with mock.patch.object(inv, "psutil", self.make_psutil()):
            result = inv._cpu(self.errors)
        self.assertEqual(result["logical"], 8)
        self.assertEqual(result["utilization_percent"], 12)
        self.assertEqual(self.errors, [])

    def test_cpu_nan_util_null(self):
        psutil = self.make_psutil(cpu_percent=mock.Mock(return_value=float("nan")))
        with mock.patch.object(inv, "psutil", psutil):
            result = inv._cpu(self.errors)
        self.assertIsNone(result["utilization_percent"])
        self.assertIn("cpu:invalid", self.errors)

    def test_ram_valid(self):
        with mock.patch.object(inv, "psutil", self.make_psutil()):
            result = inv._ram(self.errors)
        self.assertEqual(result["total_bytes"], 100)
        self.assertEqual(result["available_bytes"], 20)
        self.assertEqual(self.errors, [])

    def test_ram_used_greater_than_total_null(self):
        psutil = self.make_psutil(
            virtual_memory=mock.Mock(
                return_value=SimpleNamespace(total=100, available=120)
            )
        )
        with mock.patch.object(inv, "psutil", psutil):
            result = inv._ram(self.errors)
        self.assertIsNone(result["total_bytes"])
        self.assertIsNone(result["available_bytes"])
        self.assertIn("ram:invalid", self.errors)

    def test_ram_fallback_windows_zero_available(self):
        psutil = None
        with mock.patch.object(inv, "psutil", psutil), mock.patch.object(
            inv, "_windows_ram", return_value=(100, 0)
        ), mock.patch.object(os, "cpu_count", return_value=7):
            ram = inv._ram(self.errors)
            cpu = inv._cpu(self.errors)
        self.assertEqual(ram["available_bytes"], 0)
        self.assertEqual(cpu["logical"], 7)

    def test_gpus_malformed_stdout(self):
        completed = SimpleNamespace(returncode=0, stdout="bad")
        with mock.patch.object(inv.subprocess, "run", return_value=completed):
            gpus = inv._gpus(self.errors)
        self.assertTrue(self.errors)
        self.assertFalse(gpus[0]["available"])
        self.assertIsNone(gpus[0]["memory_total_bytes"])

    def test_gpus_timeout(self):
        with mock.patch.object(
            inv.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd="cmd", timeout=1),
        ):
            gpus = inv._gpus(self.errors)
        self.assertIn("gpu:timeout", self.errors)
        self.assertFalse(gpus[0]["available"])

    def test_process_status_mismatch_unverified(self):
        pid_path = self.root / "pid"
        pid_path.parent.mkdir(parents=True, exist_ok=True)
        pid_path.write_text("4242\n", encoding="utf-8")

        class FakeProcess:
            def exe(self):
                return str(pid_path.parent / "wrong.exe")

            def memory_info(self):
                return SimpleNamespace(rss=1234)

        psutil = self.make_psutil(Process=mock.Mock(return_value=FakeProcess()))
        with mock.patch.object(inv, "psutil", psutil):
            status = inv._process_status(self.root, pid_path, self.errors)
        self.assertEqual(status["process_status"], "running_unverified")
        self.assertIsNone(status["process_alive"])
        self.assertIsNone(status["process_rss_bytes"])

    def test_write_atomic_failure_preserves_old_snapshot(self):
        logs = self.root / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        target = logs / "node-inventory.json"
        target.write_text('{"old":true}\n', encoding="utf-8")
        old_content = target.read_text(encoding="utf-8")

        with mock.patch.object(
            os, "replace", side_effect=OSError("replace failed")
        ):
            with self.assertRaises(OSError):
                inv._write_atomic(self.root, {"new": True})

        self.assertEqual(target.read_text(encoding="utf-8"), old_content)
        leftovers = list(logs.glob(".node-inventory-*.tmp"))
        self.assertEqual(leftovers, [])

    def test_collect_bom_metadata_and_no_logs(self):
        config = {"node_id":"node-test", "context_size":8192,
                  "model_path":"models/Qwen3.8-27B-Q3_K_M.gguf", "secret":"marker"}
        (self.root / "config.json").write_text(json.dumps(config), encoding="utf-8-sig")
        with mock.patch.object(inv, "_gpus", return_value=[]), mock.patch.object(inv, "_cpu", return_value={}), mock.patch.object(inv, "_ram", return_value={}):
            collected = inv.collect_inventory(self.root)
        self.assertEqual(collected["node_id"], "node-test")
        deployment = collected["deployments"][0]
        self.assertEqual(len(collected["deployments"]), 1)
        self.assertEqual(deployment["deployment_id"], "node-test:gpu-llama")
        self.assertEqual(deployment["context"], 8192)
        self.assertEqual(deployment["quantization"], "q3_k_m")
        self.assertFalse(deployment["process_running"])
        self.assertNotIn("marker", json.dumps(collected))
        self.assertFalse((self.root / "logs").exists())

    def test_selected_profile_identity_and_runtime(self):
        (self.root/'state').mkdir()
        (self.root/'state/model.pid').write_text('123')
        profile={'node_id':'node-secondary','runtime_path':'runtime-2060/llama-server.exe','context_size':4096,'model_path':'models/starter-Q4_K_M.gguf'}
        (self.root/'state/node-config.json').write_text(json.dumps(profile))
        process=SimpleNamespace(exe=lambda:str(self.root/'runtime-2060/llama-server.exe'),memory_info=lambda:SimpleNamespace(rss=1234))
        with mock.patch.object(inv,'psutil',self.make_psutil(Process=lambda pid:process)), mock.patch.object(inv,'_gpus',return_value=[]), mock.patch.object(inv,'_cpu',return_value={}), mock.patch.object(inv,'_ram',return_value={}):
            result=inv.collect_inventory(self.root,'state/node-config.json')
        self.assertEqual(result['node_id'],'node-secondary')
        self.assertEqual(result['deployments'][0]['process_status'],'running_verified')

    def test_runtime_outside_workspace_cannot_verify_process(self):
        (self.root/'model.pid').write_text('123')
        outside=self.root.parent/'unrelated/llama-server.exe'
        process=SimpleNamespace(exe=lambda:str(outside),memory_info=lambda:SimpleNamespace(rss=1234))
        with mock.patch.object(inv,'psutil',self.make_psutil(Process=lambda pid:process)):
            result=inv._process_status(self.root,self.root/'model.pid',self.errors,str(outside))
        self.assertEqual(result['process_status'],'running_unverified')
        self.assertIsNone(result['process_rss_bytes'])


if __name__ == "__main__":
    unittest.main()
