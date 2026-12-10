"""Measured secondary worker profiles shared by the gateway and OpenChamber bridge."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "config/secondary-worker-profiles.json"
CLEAR = ("n_cpu_moe", "kv_cache_type", "kv_use_unified", "kv_offload", "kv_no_unified",
         "mmproj_path", "mmproj_offload", "spec_type", "spec_draft_n_max",
         "lazy_mode", "moe_cache_mib", "cpu_tensor_patterns")


def catalog():
    return json.loads(CATALOG.read_text(encoding="utf-8-sig"))


def select_fast_chat(minimum):
    choices = catalog()["fast-chat"]
    if type(minimum) is not int or minimum < 1024 or minimum > choices[-1]["context"]:
        raise ValueError(f"Remote Fast chat preset supports up to {choices[-1]['context']:,} tokens per slot")
    return next(row for row in choices if row["context"] >= minimum)


def build(agent, minimum, original=None, budget=None):
    data = catalog()
    if agent not in data["templates"]:
        raise ValueError("Unknown secondary worker")
    target = {key: value for key, value in (original or {}).items() if key not in CLEAR}
    target.update(data["templates"][agent])
    target["model"] = Path(target["model_path"]).stem
    if agent == "fast-chat":
        choice = select_fast_chat(minimum)
        target.update(context_size=choice["context"] * choice["parallel"], parallel=choice["parallel"])
    else:
        limit = data["limits"][agent]
        if type(minimum) is not int or minimum < 1024 or minimum > limit:
            raise ValueError(f"Remote {agent.title()} preset supports up to {limit:,} context")
        if agent == "secondary-reasoning":
            target["context_size"] = minimum
    if budget is not None:
        target["reasoning_budget"] = budget
    return target


def for_route(agent, row, original=None):
    """Build the active profile and reject a route that advertises a different model."""
    target = build(agent, row["context"], original)
    if row.get("profile"):
        path = (ROOT / row["profile"]).resolve()
        if not path.is_relative_to(ROOT.resolve() / "profiles"):
            raise ValueError("Worker profile must be saved under profiles")
        saved = json.loads(path.read_text(encoding="utf-8-sig"))
        target = {key: value for key, value in (original or {}).items() if key not in CLEAR}
        target.update(saved)
        target["model"] = Path(target["model_path"]).stem
    parallel = target.get("parallel", 1)
    if (target.get("model") != row["model"] or type(parallel) is not int or parallel < 1 or
            target.get("context_size") != row["context"] * parallel):
        raise ValueError("Worker profile does not match deployment model and context")
    return target
