import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class ToolPresetTests(unittest.TestCase):
    def test_presets_are_native_primary_agents_with_closed_allowlists(self):
        expected = {
            "chat": [],
            "research": ["read", "glob", "grep", "question", "webfetch", "websearch"],
            "coding": ["read", "edit", "glob", "grep", "question", "webfetch", "websearch", "workspace_move", "workspace_delete"],
            "media": ["read", "edit", "glob", "question", "media_*", "models_inventory"],
        }
        for name, actions in expected.items():
            with self.subTest(name=name):
                text = (ROOT / "config/openchamber/agents" / f"tools-{name}.md").read_text()
                config = json.loads(text.split("---")[1])
                self.assertEqual(config["mode"], "primary")
                self.assertEqual(config["permissions"], [{"action": "*", "resource": "*", "effect": "deny"}] + [{"action": action, "resource": "*", "effect": "allow"} for action in actions] + ([{"action": "subagent", "resource": agent, "effect": "allow"} for agent in ("tools-worker", "tools-explore")] if name == "coding" else []))

    def test_workers_have_scoped_tools_and_no_recursive_delegation(self):
        for name, parent in (("tools-worker", "tools-coding"), ("tools-explore", "tools-research")):
            def config(agent):
                return json.loads((ROOT / "config/openchamber/agents" / f"{agent}.md").read_text().split("---")[1])
            worker = config(name)
            self.assertEqual(worker["mode"], "subagent")
            self.assertEqual(worker["permissions"], [rule for rule in config(parent)["permissions"] if rule["action"] != "subagent"])

    def test_gateway_has_no_chat_delegation_tool(self):
        text = (ROOT / "config/openchamber/plugins/media.js").read_text()
        self.assertNotIn('name: "chat"', text)

    def test_setup_and_start_sync_only_owned_presets(self):
        for script in ("setup-openchamber.ps1", "start-openchamber.ps1"):
            text = (ROOT / "scripts" / script).read_text()
            self.assertIn("-Filter 'tools-*.md'", text)
            self.assertIn("config\\openchamber\\agents", text)

if __name__ == "__main__":
    unittest.main()
