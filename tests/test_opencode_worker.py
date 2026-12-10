import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "opencode-worker.py"
SPEC = importlib.util.spec_from_file_location("opencode_worker", SCRIPT)
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)


class WorkerBridgeTests(unittest.TestCase):
    def test_helper_preserves_structured_activation_error(self):
        detail = 'Remote RAM headroom 1.04 GiB is below 2 GiB after activation'
        stderr = json.dumps({'error': 'Activation failed: ' + detail}) + '\n' + 'progress' * 300
        with patch.object(worker.subprocess, 'run', return_value=SimpleNamespace(
                returncode=1, stderr=stderr, stdout='')):
            with self.assertRaisesRegex(RuntimeError, '1.04 GiB is below 2 GiB'):
                worker.helper('open', 'secondary-reasoning')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "state" / "opencode-worker.json"
        self.lock = self.root / "state" / "opencode-worker.lock"
        self.state.parent.mkdir()
        routes = json.loads((SCRIPT.parents[1] / "tests/fixtures/model-routes.json").read_text(encoding="utf-8"))
        routes["deployments"] = {name: row for name, row in routes["deployments"].items() if row["manager"].startswith("secondary-")}
        routes["aliases"] = {name: row for name, row in routes["aliases"].items() if row["deployment"] in routes["deployments"]}
        config_dir = self.root / "config"
        config_dir.mkdir()
        (config_dir / "model-routes.json").write_text(json.dumps(routes), encoding="utf-8")
        self.patches = [patch.object(worker, "ROOT", self.root),
                        patch.object(worker, "STATE", self.state),
                        patch.object(worker, "LOCK", self.lock),
                        patch.object(worker.registry, "DEFAULT", config_dir / "model-routes.json"),
                        patch.object(worker.registry, "OVERRIDE", self.root / "state/model-routes.json"),
                        patch.object(worker.registry, "DATABASE", self.root / "state/control.sqlite3"),
                        patch.object(worker, "node", return_value={"id": "secondary"})]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def session(self, sid, status="open"):
        path = self.root / "state" / "local-agent-sessions" / (sid + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"id": sid, "status": status}), encoding="utf-8")

    def test_ensure_opens_named_worker_and_verifies_model(self):
        sid = "a" * 32
        with patch.object(worker, "helper", return_value={"session": sid}) as helper, \
             patch.object(worker, "tunnel", return_value={"Qwen_Qwen3.6-35B-A3B-Q4_K_M"}):
            result = worker.ensure("secondary-reasoning", "C:/project")
        self.assertTrue(result["ready"])
        self.assertEqual(result["model"], "Qwen_Qwen3.6-35B-A3B-Q4_K_M")
        self.assertEqual(json.loads(self.state.read_text())["session"], sid)
        self.assertEqual(helper.call_args.args[:3], ("open", "secondary-reasoning", "131072"))

    def test_worker_target_tracks_registry_edit(self):
        data = worker.registry.load()
        data["deployments"]["qwen36-q4-2060"].update(model="replacement", context=135168)
        worker.registry.save(data)
        self.assertEqual(worker.worker_target("secondary-reasoning"), ("135168", "replacement"))

    def test_switch_closes_managed_worker_before_opening_next(self):
        old = "b" * 32
        new = "c" * 32
        self.session(old)
        self.state.write_text(json.dumps({"agent": "fast-chat", "session": old}))
        calls = []
        def helper(*args, **_):
            calls.append(args)
            return {"session": new} if args[0] == "open" else {}
        with patch.object(worker, "helper", side_effect=helper), \
             patch.object(worker, "tunnel", return_value={"Qwen_Qwen3.6-35B-A3B-Q4_K_M"}):
            worker.ensure("secondary-reasoning", "C:/project")
        self.assertEqual(calls[0], ("close", old))
        self.assertEqual(calls[1][:3], ("open", "secondary-reasoning", "131072"))
        self.assertEqual(json.loads(self.state.read_text())["agent"], "secondary-reasoning")

    def test_failed_new_activation_releases_lease(self):
        sid = "d" * 32
        self.session(sid)
        calls = []
        def helper(*args, **_):
            calls.append(args)
            return {"session": sid} if args[0] == "open" else {}
        with patch.object(worker, "helper", side_effect=helper), \
             patch.object(worker, "tunnel", side_effect=RuntimeError("tunnel failed")):
            with self.assertRaisesRegex(RuntimeError, "tunnel failed"):
                worker.ensure("fast-chat", "C:/project")
        self.assertEqual(calls[-1], ("close", sid))
        self.assertFalse(self.state.exists())

    def test_busy_release_keeps_recovery_record(self):
        sid = "e" * 32
        self.session(sid)
        self.state.write_text(json.dumps({"agent": "fast-chat", "session": sid}))
        with patch.object(worker, "helper", side_effect=RuntimeError("Worker busy")):
            with self.assertRaisesRegex(RuntimeError, "Worker busy"):
                worker.release()
        self.assertTrue(self.state.exists())

    def test_existing_worker_tunnel_failure_keeps_lease(self):
        sid = "f" * 32
        self.session(sid)
        self.state.write_text(json.dumps({"agent": "secondary-reasoning", "model": "Qwen_Qwen3.6-35B-A3B-Q4_K_M", "context": "131072", "session": sid}))
        with patch.object(worker, "helper") as helper, \
             patch.object(worker, "tunnel", side_effect=RuntimeError("tunnel failed")):
            with self.assertRaisesRegex(RuntimeError, "tunnel failed"):
                worker.ensure("secondary-reasoning", "C:/project")
        helper.assert_not_called()
        self.assertTrue(self.state.exists())

    def test_other_opencode_session_cannot_switch_or_release(self):
        sid = "1" * 32
        self.session(sid)
        self.state.write_text(json.dumps({"agent": "fast-chat", "session": sid,
                                          "owner": "ses_first"}))
        with patch.object(worker, "helper") as helper:
            with self.assertRaisesRegex(RuntimeError, "another OpenCode session"):
                worker.ensure("secondary-reasoning", "C:/project", "ses_second")
            with self.assertRaisesRegex(RuntimeError, "another OpenCode session"):
                worker.release("ses_second")
        helper.assert_not_called()
        self.assertTrue(self.state.exists())

    def test_same_opencode_session_can_release(self):
        sid = "2" * 32
        self.session(sid)
        self.state.write_text(json.dumps({"agent": "fast-chat", "session": sid,
                                          "owner": "ses_first"}))
        with patch.object(worker, "helper", return_value={}) as helper:
            result = worker.release("ses_first")
        self.assertTrue(result["released"])
        helper.assert_called_once_with("close", sid)
        self.assertFalse(self.state.exists())

    def test_missing_session_record_never_silently_reassigns_worker(self):
        sid = "3" * 32
        self.state.write_text(json.dumps({"agent": "fast-chat", "session": sid,
                                          "owner": "ses_first"}))
        with patch.object(worker, "helper") as helper:
            with self.assertRaisesRegex(RuntimeError, "record missing"):
                worker.ensure("secondary-reasoning", "C:/project", "ses_second")
            with self.assertRaisesRegex(RuntimeError, "record missing"):
                worker.release("ses_first")
        helper.assert_not_called()
        self.assertTrue(self.state.exists())

    def test_gateway_lease_transfers_only_when_idle(self):
        sid = "4" * 32
        self.session(sid)
        self.state.write_text(json.dumps({"agent": "fast-chat", "session": sid,
                                          "owner": "gateway-qwen35-4b-2060"}))
        with patch.object(worker, "idle_slots", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "busy"):
                worker.transfer("gateway-qwen35-4b-2060", "ses_test")
        self.assertEqual(json.loads(self.state.read_text())["owner"], "gateway-qwen35-4b-2060")
        with patch.object(worker, "idle_slots", return_value=True):
            self.assertTrue(worker.transfer("gateway-qwen35-4b-2060", "ses_test")["transferred"])
        self.assertEqual(json.loads(self.state.read_text())["owner"], "ses_test")


if __name__ == "__main__":
    unittest.main()
