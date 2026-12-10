"""Resolve deployment roles from installed node configuration, never GPU names."""
import json
from pathlib import Path


def configured(root):
    root = Path(root)
    path = root / "state/cluster-observer-config.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8-sig"))["nodes"]
    path = root / "config.json"
    if not path.is_file():
        raise ValueError("Node configuration is not installed")
    settings = json.loads(path.read_text(encoding="utf-8-sig"))
    return [{"id": settings["node_id"], "config": "config.json"}]


def resolve(role, root):
    if role not in ("primary", "secondary"):
        raise ValueError("Unknown node role")
    matches = [row for row in configured(root) if ("ssh" in row) == (role == "secondary")]
    if len(matches) != 1:
        raise ValueError("Expected exactly one configured " + role + " node")
    return matches[0]


def identity(role, root):
    return resolve(role, root)["id"]


def role_for_id(node_id, root):
    matches = [row for row in configured(root) if row["id"] == node_id]
    if len(matches) != 1:
        raise ValueError("Profile node is not uniquely configured")
    return "secondary" if "ssh" in matches[0] else "primary"


def deployment_defaults(role, root):
    """Installation defaults are data; a node's own runtime setting takes precedence."""
    root = Path(root)
    node = resolve(role, root)
    override = root / "custom/deployment-defaults.json"
    source = override if override.is_file() else root / "config/deployment-defaults.json"
    document = json.loads(source.read_text(encoding="utf-8-sig"))
    if document.get("schema_version") != 1:
        raise ValueError("Unsupported deployment defaults version")
    defaults = dict(document.get(role, {}))
    defaults["resource_groups"] = dict(defaults.get("resource_groups", {}))
    defaults["resource_groups"].update(node.get("resource_groups", {}))
    path = (root / node.get("config", "config.json")).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Node configuration escapes installation")
    if path.is_file():
        settings = json.loads(path.read_text(encoding="utf-8-sig"))
        if settings.get("runtime_path"):
            defaults["runtime_path"] = settings["runtime_path"]
    if not defaults.get("runtime_path") or not defaults["resource_groups"].get("gpu"):
        raise ValueError("Node runtime and resource-group defaults are not configured")
    return defaults
