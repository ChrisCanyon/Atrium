"""Build OpenChamber's OpenCode model limits from the live alias registry."""

import json
import sys
from pathlib import Path

from . import registry, service_ports


TEMPLATE = registry.ROOT / "config/openchamber/opencode.json"
INSTALLED_PATH = registry.ROOT / "state/openchamber-config-path.txt"


def render(routes=None):
    routes = routes or registry.load()
    config = json.loads(TEMPLATE.read_text(encoding="utf-8-sig"))
    provider = config["provider"]["atrium"]
    provider["options"]["baseURL"] = service_ports.url("gateway") + "/v1"
    models = {}
    for alias, mapping in routes["aliases"].items():
        deployment = routes["deployments"][mapping["deployment"]]
        if registry.kind(deployment) != "chat":
            continue
        context = deployment["context"]
        output = mapping.get("output_limit", min(4096, context))
        models[alias] = {"name": registry.label(alias, mapping),
                         "limit": {"context": context, "output": min(output, context)}}
        profile_path = ("config.json" if deployment.get("manager") == "primary"
                        else deployment.get("profile"))
        profile = None
        if profile_path:
            profile = json.loads((registry.ROOT / profile_path).read_text(encoding="utf-8-sig"))
            if deployment.get("manager") == "primary" and profile.get("model") != deployment["model"]:
                profile = None
        elif deployment.get("manager", "").startswith("secondary-"):
            from . import worker_profiles
            agent = deployment["manager"].removeprefix("secondary-")
            profile = worker_profiles.catalog()["templates"].get(agent)
        if profile and profile.get("mmproj_path"):
            models[alias]["modalities"] = {"input": ["text", "image"], "output": ["text"]}
        if mapping.get("openchamber_tools") is False:
            models[alias]["capabilities"] = {
                "tools": False,
                "input": ["text", "image"] if profile and profile.get("mmproj_path") else ["text"],
                "output": ["text"],
            }
            models[alias]["headers"] = {"X-Atrium-Tool-Mode": "none"}
    provider["models"] = models
    defaults = [alias for alias, row in routes["aliases"].items() if row.get("default") and alias in models]
    if not models:
        raise ValueError("OpenChamber requires a chat alias")
    config["model"] = "atrium/" + (defaults[0] if defaults else next(iter(models)))
    config["agent"] = {}
    config.pop("agents", None)
    return config


def write(destination):
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(render(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def refresh_installed():
    """Update the installed config from routes; the launcher records its location."""
    if INSTALLED_PATH.is_file():
        destination = Path(INSTALLED_PATH.read_text(encoding="utf-8-sig").strip())
        if destination.name != "opencode.json" or not destination.is_file():
            raise ValueError("Recorded OpenChamber config path is invalid")
        write(destination)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m gateway.openchamber_config <destination>")
    write(sys.argv[1])
