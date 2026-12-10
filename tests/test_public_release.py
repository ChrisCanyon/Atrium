"""Release regressions: disclose no values; preserve existing operator state."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PublicReleaseTests(unittest.TestCase):
    def test_local_identity_is_unique_and_existing_profile_is_never_overwritten(self):
        initialize = load("initialize-gateway").initialize
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            template = {"node_id": "placeholder", "model": "unconfigured"}
            (root / "config/node.example.json").write_text(json.dumps(template))
            destination = initialize(root)
            first = destination.read_bytes()
            created = json.loads(first)
            self.assertRegex(created["node_id"], r"^node-[a-f0-9]{32}$")
            self.assertEqual(created["model"], "unconfigured")
            for name in ("state", "logs", "profiles/custom", "models", "runtime", "web/sprites"):
                self.assertTrue((root / name).is_dir(), name)
            with self.assertRaises(FileExistsError):
                initialize(root)
            self.assertEqual(destination.read_bytes(), first)
            self.assertEqual(json.loads((root / "config/node.example.json").read_text()), template)

    def test_disclosure_findings_do_not_echo_private_values(self):
        inspect = load("check_public_release").inspect_text
        private = "192" + ".168.77.42"
        home = "C:/" + "Users/" + "fixture-person/project"
        errors = inspect("example.json", private + "\n" + home)
        self.assertEqual(len(errors), 2)
        self.assertNotIn(private, str(errors))
        self.assertNotIn(home, str(errors))

    def test_documentation_addresses_and_overlay_fixture_are_permitted(self):
        inspect = load("check_public_release").inspect_text
        text = "192.0.2.15 https://dashboard.example.ts.net https://example.ts.net C:/example/app"
        self.assertEqual(inspect("example.json", text), [])

    def test_overlay_addresses_are_blocked_without_leaking_matches(self):
        inspect = load("check_public_release").inspect_text
        for prefix in (64, 99, 100, 127):
            address = "100." + str(prefix) + ".12.34"
            errors = inspect("example.json", address)
            self.assertEqual(errors, ["example.json:1: private-overlay-address"])
            self.assertNotIn(address, str(errors))
        self.assertEqual(inspect("example.json", "100.63.12.34 100.128.12.34"), [])

    def test_default_routes_require_explicit_operator_configuration(self):
        routes = json.loads((ROOT / "config/model-routes.json").read_text())
        self.assertEqual(routes, {"schema_version": 1, "aliases": {}, "deployments": {}})

    def test_installation_resource_groups_override_generic_release_defaults(self):
        from gateway import nodes
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "config").mkdir()
            (root / "custom").mkdir()
            (root / "config.json").write_text(json.dumps({
                "node_id": "local-fixture", "runtime_path": "runtime/installed-server.exe"}))
            generic = {"schema_version": 1, "primary": {
                "runtime_path": "runtime/default-server.exe", "resource_groups": {"gpu": "primary-gpu"}}}
            local = {"schema_version": 1, "primary": {
                "runtime_path": "runtime/older-server.exe", "resource_groups": {"gpu": "existing-physical-gpu"}}}
            (root / "config/deployment-defaults.json").write_text(json.dumps(generic))
            (root / "custom/deployment-defaults.json").write_text(json.dumps(local))
            result = nodes.deployment_defaults("primary", root)
            self.assertEqual(result["resource_groups"]["gpu"], "existing-physical-gpu")
            self.assertEqual(result["runtime_path"], "runtime/installed-server.exe")
            self.assertEqual(json.loads((root / "config/deployment-defaults.json").read_text()), generic)

    def test_asset_checks_normalize_root_aliases_without_permitting_escapes(self):
        from unittest.mock import patch
        from control import benchmark
        from control.questwend_benchmark import QuestWendServer
        from gateway import registry, load_times
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            for name in ("anchor", "runtime", "profiles"):
                (root / name).mkdir()
            # Like Windows short names/junctions, this spelling resolves to root.
            alias = root / "anchor" / ".."
            (root / "runtime/server.exe").touch()
            (root / "model.gguf").touch()
            settings = {"runtime_path": "runtime/server.exe", "model_path": "model.gguf"}
            command = benchmark._command(settings, 4096, 1, 8125, alias)
            self.assertEqual(command[0], str(root / "runtime/server.exe"))
            server = QuestWendServer(settings, 4096, 1, alias, lambda: False, root / "test.log")
            self.assertEqual(server.command()[0], command[0])
            profile = root / "profiles/model.json"
            profile.write_text('{"context_size": 4096}', encoding="utf-8")
            row = {"node": "primary", "manager": "local", "model": "fixture", "context": 4096,
                   "profile": "profiles/model.json", "base_url": "http://127.0.0.1:8125",
                   "resource_group": "fixture-gpu", "key_file": "state/model-api-key.txt"}
            routes = {"schema_version": 1, "aliases": {}, "deployments": {"fixture": row}}
            with patch.object(registry, "ROOT", alias):
                registry.validate(routes)
                before = load_times.signature(row)
                profile.write_text('{"context_size": 8192}', encoding="utf-8")
                self.assertNotEqual(load_times.signature(row), before)
                row["profile"] = "../outside.json"
                with self.assertRaisesRegex(ValueError, "saved profile"):
                    registry.validate(routes)
            # Both assets exist, so rejection must be containment, not absence.
            settings["runtime_path"] = "../" + root.name + "/runtime/server.exe"
            command = benchmark._command(settings, 4096, 1, 8125, alias)
            self.assertEqual(command[0], str(root / "runtime/server.exe"))
            settings["runtime_path"] = str(Path(__file__).resolve())
            with self.assertRaisesRegex(ValueError, "inside the node"):
                benchmark._command(settings, 4096, 1, 8125, alias)


if __name__ == "__main__":
    unittest.main()
