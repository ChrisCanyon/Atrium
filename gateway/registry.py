"""Validated logical aliases and deployment locations."""

import copy
import json
import re
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "config/model-routes.json"
OVERRIDE = ROOT / "state/model-routes.json"
DATABASE = ROOT / "state/control.sqlite3"
LOCK = threading.RLock()
NAME = re.compile(r"[a-z][a-z0-9-]{1,63}\Z")
GROUP = re.compile(r"[a-z0-9][a-z0-9-]{1,63}\Z")
KINDS = ("chat", "vision", "speech-to-text", "text-to-speech", "image-generation")
TASKS = ("describe-image", "read-image", "speak", "transcribe", "image-quick", "image-detailed")
SERVICE_ADAPTERS = {"vision": "llama-vision", "speech-to-text": "whisper",
                    "text-to-speech": "piper", "image-generation": "sdcpp"}


def kind(row):
    return row.get("kind", "chat")


def candidates(alias):
    return [alias["deployment"], *alias.get("alternates", [])]


def task_alias(data, task):
    matches = [name for name, row in data["aliases"].items() if task in row.get("default_for", [])]
    if len(matches) != 1:
        raise ValueError("Task has no unique default alias: " + task)
    return matches[0]


def label(name, row):
    """Human-readable title derived from the one routable alias name."""
    title = name.replace("-", " ").title()
    score = row.get("intelligence_index")
    start, end = row.get("speed_start_tps"), row.get("speed_end_tps")
    if score is not None:
        title += f" ({score}{'*' if row.get('intelligence_estimated') else ''} int)"
    if start is not None and end is not None:
        title += f" ({start:.1f}-{end:.1f} t/s)"
    elif start is not None:
        title += f" ({start:.1f} t/s)"
    return title


def validate(data):
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError("Invalid route registry version")
    aliases, deployments = data.get("aliases"), data.get("deployments")
    if not isinstance(aliases, dict) or not isinstance(deployments, dict):
        raise ValueError("Route registry requires aliases and deployments")
    for name, row in deployments.items():
        if not NAME.fullmatch(name) or not isinstance(row, dict):
            raise ValueError("Invalid deployment")
        if row.get("node") not in ("primary", "secondary") or row.get("manager") not in ("primary", "secondary-fast-chat", "secondary-secondary-reasoning", "secondary-code-helper", "local", "secondary-local", "external", "image-process", "service-process"):
            raise ValueError("Unsupported deployment manager")
        if kind(row) not in KINDS or (row["manager"] == "image-process" and kind(row) != "image-generation") or (row["manager"] not in ("external", "image-process", "service-process") and kind(row) != "chat") or (row["manager"] == "service-process" and kind(row) == "chat"):
            raise ValueError("Unsupported deployment capability")
        if row["manager"] in ("local", "secondary-local"):
            profile = row.get("profile")
            expected_node = "primary" if row["manager"] == "local" else "secondary"
            if (row["node"] != expected_node or not isinstance(profile, str) or
                    not (ROOT / profile).resolve().is_relative_to(ROOT.resolve() / "profiles")):
                raise ValueError("Managed deployment requires a saved profile")
        if row["manager"] in ("image-process", "service-process"):
            profile = row.get("profile")
            if (not isinstance(profile, str) or
                    not ((ROOT / profile).resolve().is_relative_to(ROOT.resolve() / "config/image-services") or
                         (ROOT / profile).resolve().is_relative_to(ROOT.resolve() / "state/image-services") or
                         (ROOT / profile).resolve().is_relative_to(ROOT.resolve() / "config/service-profiles") or
                         (ROOT / profile).resolve().is_relative_to(ROOT.resolve() / "state/service-profiles"))):
                raise ValueError("Managed service requires a saved profile")
            try:
                settings = json.loads((ROOT / profile).read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as error:
                raise ValueError("Service profile is unavailable") from error
            port = settings.get("port")
            if (type(port) is not int or not 1024 <= port <= 65535 or
                    (row["node"] == "primary" and row["base_url"] != f"http://127.0.0.1:{port}")):
                raise ValueError("Service port does not match its profile")
            if row["manager"] == "service-process" and row.get("adapter") not in ((SERVICE_ADAPTERS.get(kind(row)), "sprite", "comfy") if kind(row) == "image-generation" else (SERVICE_ADAPTERS.get(kind(row)),)):
                raise ValueError("Service adapter does not match capability")
        if kind(row) == "chat" and (not isinstance(row.get("context"), int) or row["context"] < 1024):
            raise ValueError("Invalid deployment context")
        if kind(row) != "chat" and row.get("context") is not None:
            raise ValueError("Non-chat deployments do not have a text context")
        if row["manager"] == "external" and kind(row) != "chat" and row.get("adapter", "sprite" if kind(row) == "image-generation" else SERVICE_ADAPTERS[kind(row)]) not in (("sprite", "sdcpp", "comfy") if kind(row) == "image-generation" else (SERVICE_ADAPTERS[kind(row)],)):
            raise ValueError("External service adapter does not match capability")
        if not isinstance(row.get("resource_group"), str) or not GROUP.fullmatch(row["resource_group"]):
            raise ValueError("Invalid resource group")
        if "ram_required_mb" in row and (type(row["ram_required_mb"]) is not int or row["ram_required_mb"] < 256):
            raise ValueError("Invalid measured RAM requirement")
        if "vram_required_mb" in row and (type(row["vram_required_mb"]) is not int or row["vram_required_mb"] < 0):
            raise ValueError("Invalid measured VRAM requirement")
        if "latency_ms" in row and (type(row["latency_ms"]) not in (int, float) or row["latency_ms"] <= 0):
            raise ValueError("Invalid measured latency")
        if "exclusive_node" in row and type(row["exclusive_node"]) is not bool:
            raise ValueError("Invalid exclusive-node setting")
        efforts = row.get("reasoning_effort_aliases", {})
        if (not isinstance(efforts, dict) or len(efforts) > 8 or
                any(not isinstance(source, str) or not isinstance(target, str) or
                    source not in ("low", "medium", "high", "xhigh") or
                    target not in ("low", "medium", "high", "xhigh")
                    for source, target in efforts.items())):
            raise ValueError("Invalid reasoning effort aliases")
        effort_budgets = row.get("reasoning_budget_by_effort", {})
        if (not isinstance(effort_budgets, dict) or len(effort_budgets) > 4 or
                (effort_budgets and kind(row) != "chat") or
                any(source not in ("low", "medium", "high", "xhigh") or
                    type(limit) is not int or limit < -1 or limit > row.get("context", 0)
                    for source, limit in effort_budgets.items())):
            raise ValueError("Invalid reasoning budget by effort")
        for field in ("model", "base_url"):
            if not isinstance(row.get(field), str) or not row[field]:
                raise ValueError("Missing deployment " + field)
        if row["manager"] not in ("external", "image-process", "service-process") and not isinstance(row.get("key_file"), str):
            raise ValueError("Missing deployment key_file")
        if not re.fullmatch(r"http://127\.0\.0\.1:\d{4,5}", row["base_url"]):
            raise ValueError("Deployment endpoint must be loopback")
        if row.get("key_file") and not (ROOT / row["key_file"]).resolve().is_relative_to(ROOT.resolve() / "state"):
            raise ValueError("Key path must be under ignored state")
        if row["manager"] in ("external", "image-process", "service-process"):
            if row.get("health_path", "/health") != "/health":
                raise ValueError("External service health path must be /health")
            if row.get("key_file") is not None:
                raise ValueError("External service authentication is not configured")
        if row["manager"] == "local" and row["key_file"] != "state/model-api-key.txt":
            raise ValueError("Local deployments use the shared llama key")
        if row["manager"] == "secondary-local" and row["key_file"] != "state/remote-starter-api-key.txt":
            raise ValueError("Secondary deployments use the shared remote llama key")
        if row["manager"] in ("secondary-fast-chat", "secondary-secondary-reasoning", "secondary-code-helper"):
            if type(row.get("remote_port")) is not int or not 1024 <= row["remote_port"] <= 65535:
                raise ValueError("Secondary bridge requires a remote port")
    for name, row in aliases.items():
        if not NAME.fullmatch(name) or not isinstance(row, dict) or row.get("deployment") not in deployments:
            raise ValueError("Invalid alias mapping")
        deployment = deployments[row["deployment"]]
        alternates = row.get("alternates", [])
        if (not isinstance(alternates, list) or len(alternates) != len(set(alternates)) or
                row["deployment"] in alternates or any(item not in deployments or
                kind(deployments[item]) != kind(deployment) for item in alternates)):
            raise ValueError("Alias alternatives must have the same capability")
        if kind(deployment) == "chat" and any(deployments[item]["context"] < row.get("minimum_context", 0) for item in alternates):
            raise ValueError("Alternate deployment cannot satisfy alias context")
        defaults = row.get("default_for", [])
        if (not isinstance(defaults, list) or len(defaults) != len(set(defaults)) or
                any(task not in TASKS for task in defaults)):
            raise ValueError("Invalid task defaults")
        expected = {"describe-image": "vision", "read-image": "vision", "speak": "text-to-speech",
                    "transcribe": "speech-to-text", "image-quick": "image-generation",
                    "image-detailed": "image-generation"}
        if any(expected[task] != kind(deployment) for task in defaults):
            raise ValueError("Task default capability mismatch")
        if kind(deployment) == "chat":
            if not isinstance(row.get("minimum_context"), int) or row["minimum_context"] < 1024:
                raise ValueError("Invalid alias context contract")
            if row["minimum_context"] > deployment["context"]:
                raise ValueError("Deployment cannot satisfy alias context contract")
        elif row.get("minimum_context") is not None:
            raise ValueError("Image alias cannot have a text context contract")
        if "display_name" in row:
            raise ValueError("Aliases have one name; remove display_name")
        if "sprite" in row and (kind(deployment) != "chat" or
                                not isinstance(row["sprite"], str) or
                                not re.fullmatch(r"[a-z][a-z0-9-]*\.png", row["sprite"])):
            raise ValueError("Invalid alias sprite")
        if "description" in row and (not isinstance(row["description"], str) or not 1 <= len(row["description"]) <= 500):
            raise ValueError("Invalid alias description")
        if "supports_edit" in row and (kind(deployment) != "image-generation" or type(row["supports_edit"]) is not bool):
            raise ValueError("Invalid image editing capability")
        if "supports_prompt_enhancement" in row and (kind(deployment) != "image-generation" or
                                                     type(row["supports_prompt_enhancement"]) is not bool):
            raise ValueError("Invalid image prompt enhancement capability")
        if "default" in row and type(row["default"]) is not bool:
            raise ValueError("Invalid default alias flag")
        if "openchamber_tools" in row and (kind(deployment) != "chat" or
                                            type(row["openchamber_tools"]) is not bool):
            raise ValueError("Invalid OpenChamber tool setting")
        if "intelligence_index" in row and (kind(deployment) != "chat" or
                                            type(row["intelligence_index"]) is not int or
                                            not 0 <= row["intelligence_index"] <= 100):
            raise ValueError("Invalid intelligence index")
        if "intelligence_estimated" in row and type(row["intelligence_estimated"]) is not bool:
            raise ValueError("Invalid intelligence estimate flag")
        for field in ("intelligence_source", "speed_source", "speed_basis"):
            if field in row and (not isinstance(row[field], str) or not 1 <= len(row[field]) <= 250):
                raise ValueError("Invalid alias " + field)
        for field in ("speed_start_tps", "speed_end_tps"):
            if field in row and (kind(deployment) != "chat" or type(row[field]) not in (int, float) or
                                 not 0 < row[field] < 10000):
                raise ValueError("Invalid alias " + field)
        if "output_limit" in row and (kind(deployment) != "chat" or type(row["output_limit"]) is not int or
                                       row["output_limit"] < 1 or row["output_limit"] > deployment["context"]):
            raise ValueError("Invalid alias output limit")
        if "thinking_budget_tokens" in row and (kind(deployment) != "chat" or
                                                type(row["thinking_budget_tokens"]) is not int or
                                                not (row["thinking_budget_tokens"] == -1 or
                                                     0 <= row["thinking_budget_tokens"] <= deployment["context"])):
            raise ValueError("Invalid alias thinking budget")
    if sum(bool(row.get("default")) for row in aliases.values()) > 1:
        raise ValueError("Only one default chat alias is supported")
    for task in TASKS:
        if sum(task in row.get("default_for", []) for row in aliases.values()) > 1:
            raise ValueError("Only one default alias is supported per task")
    return data


def load():
    with LOCK:
        from control import store
        source = OVERRIDE if OVERRIDE.exists() else DEFAULT
        store.init(DATABASE, source, ROOT)
        return copy.deepcopy(validate(store.routes(DATABASE)))


def save(data):
    with LOCK:
        validate(data)
        from control import store
        source = OVERRIDE if OVERRIDE.exists() else DEFAULT
        store.init(DATABASE, source, ROOT)
        store.save_routes(DATABASE, data)


def public(data):
    return {"aliases": {name: {"label": label(name, row),
                                **{field: row[field] for field in ("intelligence_index", "intelligence_estimated",
                                    "intelligence_source", "speed_start_tps", "speed_end_tps", "speed_basis",
                                    "speed_source") if field in row},
                                "sprite": row.get("sprite"),
                                "description": row.get("description", ""),
                                "supports_edit": row.get("supports_edit", False),
                                "supports_prompt_enhancement": row.get("supports_prompt_enhancement", False),
                                "deployment": row["deployment"], "alternates": row.get("alternates", []),
                                "default_for": row.get("default_for", []),
                                "kind": kind(data["deployments"][row["deployment"]]),
                                "minimum_context": row.get("minimum_context"),
                                "output_limit": row.get("output_limit"),
                                "thinking_budget_tokens": row.get("thinking_budget_tokens"),
                                "openchamber_tools": row.get("openchamber_tools", True) if kind(data["deployments"][row["deployment"]]) == "chat" else None,
                                "default": row.get("default", False)}
                        for name, row in data["aliases"].items()},
            "deployments": {name: {key: row.get(key) for key in ("node", "model", "context", "resource_group", "profile", "manager", "adapter", "ram_required_mb", "vram_required_mb", "latency_ms", "exclusive_node", "reasoning_effort_aliases", "reasoning_budget_by_effort")}
                            | {"kind": kind(row)}
                            | {"local_port": int(row["base_url"].rsplit(":", 1)[1])}
                            | ({"base_url": row["base_url"]} if row["manager"] in ("external", "image-process", "service-process") else {})
                            for name, row in data["deployments"].items()}}
