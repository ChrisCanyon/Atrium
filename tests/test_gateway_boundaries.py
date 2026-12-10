"""Behavioral contracts for engine, placement and activation boundaries."""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from control import store
from gateway import activations, deployment_adapters as placement, diagnostics, manager, nodes, registry, runtime_adapters as engines


class NodeContracts(unittest.TestCase):
    def test_roles_do_not_depend_on_gpu_or_machine_names(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "state").mkdir()
            config = {"nodes": [{"id": "office-linux"}, {"id": "spare-pc", "ssh": {}}]}
            (root / "state/cluster-observer-config.json").write_text(json.dumps(config))
            self.assertEqual(nodes.identity("primary", root), "office-linux")
            self.assertEqual(nodes.role_for_id("spare-pc", root), "secondary")
            with self.assertRaisesRegex(ValueError, "uniquely"):
                nodes.role_for_id("unregistered", root)
            config["nodes"].append({"id": "another-spare", "ssh": {}})
            (root / "state/cluster-observer-config.json").write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError, "exactly one"):
                nodes.identity("secondary", root)


class InstallationContracts(unittest.TestCase):
    def test_clean_install_does_not_inherit_development_paths_or_load_model(self):
        with tempfile.TemporaryDirectory(prefix="runtime with spaces ") as folder:
            root = Path(folder)
            (root / "config.json").write_text(json.dumps({"node_id": "new-machine"}))
            (root / "runtime").mkdir()
            (root / "runtime/server.exe").touch()
            (root / "model.gguf").touch()
            settings = {"model_path": "model.gguf", "runtime_path": "runtime/server.exe", "node_id": "new-machine",
                        "host": "127.0.0.1", "port": 8456, "context_size": 4096}
            with patch.object(diagnostics.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
                result = diagnostics.check(settings, root)
            self.assertTrue(result["ok"])
            self.assertEqual(run.call_args.args[0], [str((root / "runtime/server.exe").resolve()), "--help"])
            self.assertNotIn("PYTHONPATH", run.call_args.kwargs["env"])
            self.assertNotIn(".venv", run.call_args.kwargs["env"]["PATH"])
            (root / "runtime/capabilities.json").write_text(json.dumps({"production_core": {"upstream_chat_required": True}}))
            with patch.object(diagnostics.subprocess, "run") as run:
                result = diagnostics.check(settings, root)
            self.assertFalse(result["ok"])
            self.assertIn({"check": "upstream_chat_helper", "ok": False}, result["checks"])
            run.assert_not_called()

    def test_coordinator_does_not_import_engine_or_worker_implementations(self):
        import ast
        tree = ast.parse(Path(manager.__file__).read_text())
        imports = {alias.name for node in ast.walk(tree) if isinstance(node, (ast.ImportFrom, ast.Import)) for alias in node.names}
        self.assertTrue(imports.isdisjoint({"questwend_profile", "worker_profiles", "service_adapters"}))

    def test_common_profile_validation_rejects_boolean_and_fractional_slots(self):
        settings = {"model_path": "model.gguf", "runtime_path": "runtime/server.exe", "node_id": "test",
                    "host": "127.0.0.1", "port": 8456, "context_size": 4096}
        for changes in ({"parallel": True}, {"parallel": 3}, {"threads": 0}, {"port": True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                engines.validate_profile(dict(settings, **changes), Path.cwd())

    def test_llama_batch_sizes_are_optional_positive_integers(self):
        settings = {"model_path": "model.gguf", "runtime_path": "runtime/server.exe", "node_id": "test",
                    "host": "127.0.0.1", "port": 8456, "context_size": 4096}
        engines.validate_profile(settings, Path.cwd())
        engines.validate_profile(dict(settings, batch_size=512, ubatch_size=256), Path.cwd())
        for field in ("batch_size", "ubatch_size"):
            for value in (0, -1, True, 1.5, "256", None):
                with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, field):
                    engines.validate_profile(dict(settings, **{field: value}), Path.cwd())
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            engines.validate_profile(dict(settings, runtime_kind="questwend", batch_size=512), Path.cwd())


class RuntimeContracts(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.row = {"manager": "local", "model": "logical-name", "base_url": "http://127.0.0.1:8456"}
        self.io = engines.BackendIO(self.root, Mock(), Mock(return_value=False), Mock(return_value={"logical-name"}))

    def test_llama_readiness_requires_matching_model(self):
        adapter = engines.for_row(self.row, self.root)
        self.io.model_ids.return_value = {"wrong-model"}
        self.assertFalse(adapter.ready(self.row, self.io))
        self.io.model_ids.return_value = {"logical-name"}
        self.assertTrue(adapter.ready(self.row, self.io))
        self.io.request.return_value = [{"is_processing": True}]
        self.assertTrue(adapter.busy(self.row, self.io))

    def test_questwend_maps_served_identity_without_using_llama_slots(self):
        (self.root / "profile.json").write_text(json.dumps({"runtime_kind": "questwend", "served_model_id": "GGUF name"}))
        self.row["profile"] = "profile.json"
        adapter = engines.for_row(self.row, self.root)
        self.io.request.return_value = {"data": [{"id": "GGUF name"}]}
        self.assertEqual(adapter.model_ids(self.row, self.io), {"GGUF name", "logical-name"})
        with patch("gateway.questwend_profile.busy", return_value=True):
            self.assertTrue(adapter.busy(self.row, self.io))
        self.assertNotIn("/slots", [call.args[1] for call in self.io.request.call_args_list])

    def test_closed_endpoint_never_attempts_http(self):
        self.io.closed.return_value = True
        self.assertEqual(engines.for_row(self.row, self.root).model_ids(self.row, self.io), set())
        self.io.request.assert_not_called()

    def test_service_ready_is_not_a_chat_model_probe(self):
        self.row.update(kind="image-generation", manager="service-process", adapter="comfy")
        with patch("gateway.service_adapters._get", return_value={"status": "ready", "busy": False}):
            adapter = engines.for_row(self.row, self.root)
            self.assertTrue(adapter.ready(self.row, self.io))
            self.assertFalse(adapter.busy(self.row, self.io))
        self.io.request.assert_not_called()

    def test_unknown_runtime_is_rejected_before_launch(self):
        with self.assertRaisesRegex(ValueError, "Unsupported runtime"):
            engines.for_settings({"runtime_kind": "typo"})


class ActivationContracts(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.database = self.root / "control.sqlite3"
        self.before = {"schema_version": 1, "aliases": {}, "deployments": {"worker": {
            "node": "primary", "manager": "local", "model": "old", "context": 4096,
            "profile": "profiles/old.json", "base_url": "http://127.0.0.1:8456",
            "key_file": "state/model-api-key.txt", "resource_group": "gpu"}}}
        with store.connect(self.database) as db:
            db.execute("INSERT INTO route_state VALUES (1, ?, ?)", (json.dumps(self.before), store.utcnow()))
        self.config = store.save_configuration(self.database, {"context_size": 8192}, "primary")
        self.after = copy.deepcopy(self.before)
        self.after["deployments"]["worker"].update(model="new", context=8192, profile="profiles/new.json")

    def stage(self, configuration=None):
        activations.stage(self.database, "worker", self.before, self.after,
                          self.config if configuration is None else configuration)

    def test_failed_binding_commits_nothing(self):
        with self.assertRaises(Exception):
            self.stage(configuration=987654321)
        self.assertEqual(store.routes(self.database), self.before)
        self.assertEqual(activations.pending(self.database), [])

    def test_reopened_database_rolls_back_and_removes_absent_original_binding(self):
        self.stage()
        self.assertEqual(store.deployment_configuration(self.database, "worker")["id"], self.config)
        self.assertEqual(activations.pending(self.database)[0]["deployment"], "worker")
        activations.rollback(self.database, "worker", lambda value: value)
        self.assertEqual(store.routes(self.database), self.before)
        self.assertIsNone(store.deployment_configuration(self.database, "worker"))

    def test_rollback_preserves_unrelated_route_edits_and_original_binding(self):
        original = store.save_configuration(self.database, {"context_size": 4096}, "primary")
        store.set_deployment_configuration(self.database, "worker", original)
        self.stage()
        changed = store.routes(self.database)
        changed["aliases"]["another"] = {"deployment": "worker"}
        store.save_routes(self.database, changed)
        activations.rollback(self.database, "worker", lambda value: value)
        self.assertIn("another", store.routes(self.database)["aliases"])
        self.assertEqual(store.deployment_configuration(self.database, "worker")["id"], original)

    def test_concurrent_route_change_cannot_be_overwritten(self):
        changed = copy.deepcopy(self.before)
        changed["aliases"]["new-alias"] = {}
        store.save_routes(self.database, changed)
        with self.assertRaisesRegex(RuntimeError, "Routes changed"):
            self.stage()
        self.assertEqual(store.routes(self.database), changed)

    def test_changed_candidate_keeps_recovery_record(self):
        self.stage()
        changed = store.routes(self.database)
        changed["deployments"]["worker"]["model"] = "third-model"
        store.save_routes(self.database, changed)
        with self.assertRaisesRegex(RuntimeError, "manual recovery"):
            activations.rollback(self.database, "worker", lambda value: value)
        self.assertTrue(activations.pending(self.database))
        with self.assertRaisesRegex(RuntimeError, "changed before activation"):
            activations.finish(self.database, "worker")
        self.assertTrue(activations.pending(self.database))

    def test_recovery_refuses_active_or_unowned_process(self):
        self.stage()
        context = [patch.object(registry, "DATABASE", self.database),
                   patch.object(registry, "ROOT", self.root), patch.object(manager, "ROOT", self.root),
                   patch.object(manager, "_owned", return_value={})]
        for item in context:
            item.start()
            self.addCleanup(item.stop)
        with patch.dict(manager.ACTIVE, {"worker": 1}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "active requests"):
                manager.recover_activation("worker")
        adapter = Mock()
        adapter.instance.return_value = {"pid": 100, "started": 1}
        with patch.dict(manager.ACTIVE, {}, clear=True), patch.object(placement, "for_row", return_value=adapter):
            with self.assertRaisesRegex(RuntimeError, "unowned"):
                manager.recover_activation("worker")
            self.assertTrue(activations.pending(self.database))
            adapter.instance.return_value = None
            self.assertTrue(manager.recover_activation("worker"))
        self.assertEqual(store.routes(self.database), self.before)

    def test_success_clears_journal_without_rolling_back(self):
        self.stage()
        activations.finish(self.database, "worker")
        self.assertEqual(store.routes(self.database), self.after)
        self.assertEqual(activations.pending(self.database), [])


class ProcessContracts(unittest.TestCase):
    def test_switch_refuses_busy_worker_before_starting_replacement(self):
        old = {"manager": "local", "model": "old", "node": "primary", "resource_group": "gpu"}
        new = dict(old, model="new")
        data = {"deployments": {"old": old, "new": new}}
        with patch.object(manager, "recover_activation", return_value=False), \
             patch.object(manager, "ready", side_effect=lambda row: row["model"] == "old"), \
             patch.object(manager.registry, "load", return_value=data), \
             patch.object(manager.admission, "check"), patch.object(manager.admission, "check_gpu"), \
             patch.object(manager, "_busy", return_value=True), \
             patch.object(placement.LOCAL, "start") as start:
            with self.assertRaisesRegex(RuntimeError, "busy or reserved"):
                manager.ensure("new", data)
        start.assert_not_called()

    def test_changed_instance_refuses_stop(self):
        adapter = Mock()
        adapter.instance.return_value = {"pid": 42, "started": 200}
        with patch.object(placement, "for_row", return_value=adapter):
            with self.assertRaisesRegex(RuntimeError, "instance changed"):
                placement.stop_owned("test", {}, Mock(), {"pid": 42, "started": 100})
        adapter.stop.assert_not_called()

    def test_local_identity_checks_real_executable_and_model(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state = root / "state/deployments/test"
            state.mkdir(parents=True)
            model = root / "test.gguf"
            model.touch()
            process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "-m", str(model)],
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                (state / "model.pid").write_text(str(process.pid))
                profile = root / "profile.json"
                profile.write_text(json.dumps({"runtime_path": sys.executable, "model_path": str(model)}))
                context = placement.Context(root, Mock(), Mock(), Mock(), Mock(return_value={}))
                row = {"manager": "local", "profile": "profile.json"}
                observed = placement.LOCAL.instance("test", row, context)
                self.assertEqual(observed["pid"], process.pid)
                with self.assertRaisesRegex(RuntimeError, "not gateway-owned"):
                    placement.LOCAL.start("test", row, context)
                profile.write_text(json.dumps({"runtime_path": sys.executable, "model_path": "other.gguf"}))
                with self.assertRaisesRegex(RuntimeError, "another model"):
                    placement.LOCAL.instance("test", row, context)
                context.script.assert_not_called()
            finally:
                process.terminate()
                process.wait(timeout=5)

    def test_failed_readiness_cleans_only_new_matching_instance(self):
        row = {"manager": "local", "model": "test", "node": "primary", "resource_group": "gpu"}
        data = {"deployments": {"test": row}}
        adapter = Mock()
        adapter.start.return_value = placement.Started({"pid": 123, "started": 1}, True)
        with patch.object(manager, "recover_activation", return_value=False), \
             patch.object(manager, "ready", return_value=False), \
             patch.object(manager, "_node_reserved", return_value=False), \
             patch.object(manager.admission, "check"), patch.object(manager.admission, "check_gpu"), \
             patch.object(placement, "for_row", return_value=adapter), \
             patch.object(placement, "stop_owned") as stop, \
             patch.object(manager, "_set_owned") as record, patch.object(manager.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "identity was not verified"):
                manager.ensure("test", data)
            self.assertEqual(stop.call_args.args[-1], {"pid": 123, "started": 1})
            self.assertEqual(record.call_args.args, ("test", False))


class ActivationFlowContracts(unittest.TestCase):
    def run_failed_activation(self, originally_loaded, original_binding):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "profiles/custom").mkdir(parents=True)
            (root / "models").mkdir()
            (root / "runtime").mkdir()
            (root / "models/old.gguf").touch()
            (root / "models/new.gguf").touch()
            (root / "runtime/server.exe").touch()
            (root / "config.json").write_text(json.dumps({"node_id": "arbitrary-machine"}))
            database = root / "state/control.sqlite3"
            old = {"model_path": "models/old.gguf", "runtime_path": "runtime/server.exe",
                   "node_id": "arbitrary-machine", "host": "127.0.0.1", "port": 8456, "context_size": 4096}
            new = dict(old, model_path="models/new.gguf", context_size=8192)
            (root / "profiles/custom/old.json").write_text(json.dumps(old))
            before = {"schema_version": 1, "aliases": {}, "deployments": {"worker": {
                "node": "primary", "manager": "local", "model": "old", "context": 4096,
                "profile": "profiles/custom/old.json", "base_url": "http://127.0.0.1:8456",
                "key_file": "state/model-api-key.txt", "resource_group": "gpu"}}}
            with store.connect(database) as db:
                db.execute("INSERT INTO route_state VALUES (1, ?, ?)", (json.dumps(before), store.utcnow()))
            old_id = store.save_configuration(database, old, "primary")
            if original_binding:
                store.set_deployment_configuration(database, "worker", old_id)
            store.save_named_profile(database, "candidate", new, "primary")
            owned = {}
            calls = []

            def ensure(name, data):
                model = data["deployments"][name]["model"]
                calls.append(("ensure", model))
                if model == "new":
                    owned[name] = {"pid": 99, "started": 1}
                    raise RuntimeError("injected launch failure")

            def unload(name, row):
                calls.append(("unload", row["model"]))
                owned.pop(name, None)

            with patch.object(registry, "ROOT", root), patch.object(registry, "DATABASE", database), \
                 patch.object(manager, "ROOT", root), patch.object(manager, "ready", return_value=originally_loaded), \
                 patch.object(manager, "_busy", return_value=False), patch.object(manager, "_node_reserved", return_value=False), \
                 patch.object(manager, "_owner_name", return_value="worker"), \
                 patch.object(manager, "_owned", side_effect=lambda: dict(owned)), \
                 patch.object(manager, "_unload", side_effect=unload), patch.object(manager, "ensure", side_effect=ensure):
                with self.assertRaisesRegex(RuntimeError, "injected launch failure"):
                    manager.activate_profile("worker", "candidate")
            self.assertEqual(store.routes(database), before)
            self.assertEqual(activations.pending(database), [])
            binding = store.deployment_configuration(database, "worker")
            self.assertEqual(binding["id"] if binding else None, old_id if original_binding else None)
            self.assertIn(("unload", "new"), calls)
            self.assertEqual(("ensure", "old") in calls, originally_loaded)
            self.assertFalse(getattr(manager.ACTIVATION_THREAD, "active", False))

    def test_failed_activation_stops_candidate_before_restoring_loaded_profile(self):
        self.run_failed_activation(True, True)

    def test_failed_activation_restores_empty_binding_without_loading_old_model(self):
        self.run_failed_activation(False, False)


if __name__ == "__main__":
    unittest.main()
