"""Check repository source boundaries before an experiment is promoted.

Keep this independent of model runtimes, credentials, and local node state so
pull requests can run the same check in CI.
"""

import json
import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "config/source-truth.json").read_text(encoding="utf-8"))
errors = []

production_modules = MANIFEST["production_python_modules"]
for package in production_modules:
    for required in ("__init__.py", "__main__.py"):
        if not (ROOT / package / required).is_file():
            errors.append(f"Missing production entry point: {package}/{required}")

expected_python_modules = {
    f"{package}/{relative}" for package, files in production_modules.items()
    for relative in files
}
actual_python_modules = {
    path.relative_to(ROOT).as_posix()
    for package in production_modules
    for path in (ROOT / package).rglob("*.py")
}
if actual_python_modules != expected_python_modules:
    errors.append("Production Python modules differ from the source manifest: "
                  f"added={sorted(actual_python_modules - expected_python_modules)}, "
                  f"missing={sorted(expected_python_modules - actual_python_modules)}")

actual_root_modules = {path.name for path in ROOT.glob("*.py")}
expected_root_modules = set(MANIFEST["root_python_modules"])
if actual_root_modules != expected_root_modules:
    errors.append("Root Python modules differ from the source manifest: "
                  f"added={sorted(actual_root_modules - expected_root_modules)}, "
                  f"missing={sorted(expected_root_modules - actual_root_modules)}")

actual_integrations = {path.name for path in (ROOT / "integrations").iterdir()
                       if path.is_dir()}
expected_integrations = set(MANIFEST["integration_directories"])
if actual_integrations != expected_integrations:
    errors.append("Top-level integration directories differ from the source manifest: "
                  f"added={sorted(actual_integrations - expected_integrations)}, "
                  f"missing={sorted(expected_integrations - actual_integrations)}")

plugin_dir = ROOT / "config/openchamber/plugins"
actual_plugins = {path.name for path in plugin_dir.glob("*.js")}
expected_plugins = set(MANIFEST["openchamber_plugin_files"])
if actual_plugins != expected_plugins:
    errors.append("OpenChamber plugin files differ from the source manifest: "
                  f"added={sorted(actual_plugins - expected_plugins)}, "
                  f"missing={sorted(expected_plugins - actual_plugins)}")

actual_agents = {path.name for path in (ROOT / "config/openchamber/agents").glob("*.md")}
expected_agents = set(MANIFEST["openchamber_agent_files"])
if actual_agents != expected_agents:
    errors.append("Default OpenChamber agents differ from the source manifest: "
                  f"added={sorted(actual_agents - expected_agents)}, missing={sorted(expected_agents - actual_agents)}")
for path in (ROOT / "config/openchamber").rglob("*"):
    if path.is_file() and path.suffix in {".md", ".js", ".json"}:
        content = path.read_text(encoding="utf-8")
        if any(term in content for term in ("tools-wedding", "process-venue-email", "WeddingPlanning", "DnD/Wedding")):
            errors.append("Project-specific configuration returned: " + str(path.relative_to(ROOT)))

legacy_plugins = list((ROOT / ".opencode/plugins").glob("*.js"))
if legacy_plugins:
    errors.append("Old .opencode plugin tree returned: " +
                  ", ".join(str(p.relative_to(ROOT)) for p in legacy_plugins))

for relative in MANIFEST["retired_paths"]:
    if (ROOT / relative).exists():
        errors.append(f"Retired path returned: {relative}")

for relative in ("README.md", "skills/spawn-agent/SKILL.md"):
    content = (ROOT / relative).read_text(encoding="utf-8")
    for tool in MANIFEST["retired_chat_tool_names"]:
        if re.search(r"\b" + re.escape(tool) + r"\b", content):
            errors.append(f"Retired OpenChamber tool {tool} advertised in {relative}")

if errors:
    print("Source-truth check failed:\n" + "\n".join(f"- {e}" for e in errors),
          file=sys.stderr)
    sys.exit(1)

print(f"Source-truth check passed: {len(expected_python_modules)} production Python modules, "
      f"{len(expected_root_modules)} root modules, "
      f"{len(expected_integrations)} integration directories, "
      f"{len(expected_plugins)} current OpenChamber plugins, "
      f"{len(MANIFEST['retired_paths'])} retired paths excluded")
