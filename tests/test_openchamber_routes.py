"""OpenChamber must not offer direct workers that bypass gateway loading."""

import json
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway import openchamber_config, registry


ROOT = Path(__file__).resolve().parents[1]


class OpenChamberRouteTests(unittest.TestCase):
    def setUp(self):
        # A clean checkout has no installed profiles/custom or live model state.
        # Keep those installation details out of this configuration contract.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        fixture_root = Path(folder.name)
        routes = json.loads((ROOT / "tests/fixtures/model-routes.json").read_text(encoding="utf-8"))
        vision = routes["aliases"]["dragon"]["deployment"]
        for name, deployment in routes["deployments"].items():
            if registry.kind(deployment) != "chat":
                continue
            relative = "config.json" if deployment.get("manager") == "primary" else deployment.get("profile")
            if relative:
                profile = {"model": deployment["model"]}
                if name == vision:
                    profile["mmproj_path"] = "models/synthetic-mmproj.gguf"
                path = fixture_root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(profile), encoding="utf-8")
        binding = patch.object(registry, "ROOT", fixture_root)
        binding.start()
        self.addCleanup(binding.stop)

    def test_every_configured_model_uses_gateway(self):
        config = json.loads((ROOT / "config/openchamber/opencode.json").read_text(encoding="utf-8"))
        self.assertNotIn("model", config)
        self.assertEqual(set(config["provider"]), {"atrium"})
        self.assertEqual(config["provider"]["atrium"]["options"]["baseURL"],
                         "http://127.0.0.1:8021/v1")
        for collection in ("agent", "agents"):
            for row in config.get(collection, {}).values():
                if "model" in row:
                    self.assertTrue(row["model"].startswith("atrium/"), row["model"])

    def test_opencode_uses_registry_names_and_configured_context(self):
        routes = json.loads((ROOT / "tests/fixtures/model-routes.json").read_text(encoding="utf-8"))
        config = openchamber_config.render(routes)
        models = config["provider"]["atrium"]["models"]
        for alias, settings in models.items():
            deployment = routes["deployments"][routes["aliases"][alias]["deployment"]]
            self.assertEqual(settings["limit"]["context"], deployment["context"], alias)
            self.assertEqual(settings["name"], registry.label(alias, routes["aliases"][alias]))

    def test_generated_config_tracks_aliases_and_active_context(self):
        routes = json.loads((ROOT / "tests/fixtures/model-routes.json").read_text(encoding="utf-8"))
        changed = copy.deepcopy(routes)
        changed["deployments"]["qwen36-q6-3090"]["context"] = 131072
        changed["aliases"]["new-chat"] = {"description": "Test",
                                           "deployment": "qwen36-q6-3090", "minimum_context": 8192}
        models = openchamber_config.render(changed)["provider"]["atrium"]["models"]
        self.assertEqual(models["wizard"]["limit"]["context"], 131072)
        self.assertEqual(models["new-chat"]["limit"]["context"], 131072)
        self.assertNotIn("npc-sprite", models)

    def test_vision_profile_advertises_image_input(self):
        routes = json.loads((ROOT / "tests/fixtures/model-routes.json").read_text(encoding="utf-8"))
        models = openchamber_config.render(routes)["provider"]["atrium"]["models"]
        self.assertEqual(models["dragon"]["modalities"],
                         {"input": ["text", "image"], "output": ["text"]})
        for alias in ("sorcerer", "goblin"):
            self.assertEqual(models[alias]["modalities"],
                             {"input": ["text", "image"], "output": ["text"]})
        self.assertNotIn("modalities", models["wizard"])

    def test_chat_alias_can_disable_opencode_tools_without_affecting_other_models(self):
        routes = json.loads((ROOT / "tests/fixtures/model-routes.json").read_text(encoding="utf-8"))
        models = openchamber_config.render(routes)["provider"]["atrium"]["models"]
        self.assertEqual(models["goblin"]["capabilities"], {
            "tools": False, "input": ["text", "image"], "output": ["text"]})
        self.assertEqual(models["goblin"]["headers"], {"X-Atrium-Tool-Mode": "none"})
        self.assertNotIn("capabilities", models["wizard"])

    def test_model_aliases_do_not_enable_delegation(self):
        routes = json.loads((ROOT / "tests/fixtures/model-routes.json").read_text(encoding="utf-8"))
        changed = copy.deepcopy(routes)
        changed["aliases"]["banana"] = changed["aliases"].pop("goblin")
        config = openchamber_config.render(changed)
        self.assertIn("banana", config["provider"]["atrium"]["models"])
        self.assertEqual(config["agent"], {})
        self.assertEqual(config["tools"], {"skill": False, "task": False, "subagent": False})
        self.assertEqual(config["permission"]["task"], {"*": "deny"})
        self.assertEqual(config["permission"]["skill"], "deny")
        permissions = {(rule["action"], rule["resource"]): rule["effect"]
                       for rule in config["permissions"]}
        self.assertEqual(permissions[("shell", "*")], "deny")
        self.assertEqual(permissions[("external_directory", "*")], "deny")
        self.assertEqual(permissions[("workspace_delete", "*")], "allow")
        self.assertEqual(permissions[("workspace_move", "*")], "allow")
        self.assertEqual(permissions[("media_inventory", "*")], "allow")
        self.assertEqual(permissions[("media_generate", "*")], "allow")
        for action in ("models_inventory", "media_describe", "media_read_text",
                       "media_speak", "media_transcribe"):
            self.assertEqual(permissions[(action, "*")], "allow")
        self.assertEqual(permissions[("subagent", "*")], "deny")
        for action in ("worker_ensure", "worker_status", "worker_release", "models_chat"):
            self.assertNotIn((action, "*"), permissions)


if __name__ == "__main__":
    unittest.main()
