"""Plan fixed weight-bank placement using local replicas and node budgets.

The planner is independent of inference. The llama.cpp adapter applies a plan
when loading a model; it cannot change placement inside a running generation.
"""

import hashlib
import json
import re

from . import replica_files, replicas


def identity(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def weight_groups(manifest):
    """Keep a layer's gate/up/down expert banks together for RPC locality."""
    groups = {}
    for item in manifest["files"]:
        for tensor in item.get("tensors", []):
            expert = re.match(r"^(blk\.\d+)\.ffn_(gate|up|down)_exps\.weight$", tensor["name"])
            key = expert[1] + ".expert_banks" if expert else tensor["name"]
            row = groups.setdefault(key, {"id": key, "bytes": 0, "tensors": [], "expert_banks": bool(expert)})
            row["bytes"] += tensor["bytes"]
            row["tensors"].append({"path": item["path"], **tensor})
    if not groups:
        raise ValueError("The model manifest needs a tensor index")
    return list(groups.values())


def make_plan(manifest, specification, verified_nodes):
    replica_files.validate_manifest(manifest)
    tiers = specification.get("tiers", [])
    if not tiers or len({row["id"] for row in tiers}) != len(tiers):
        raise ValueError("Provide uniquely named memory tiers in preference order")
    usage = {}
    for tier in tiers:
        if tier.get("node") not in verified_nodes:
            raise ValueError("Every target node requires a verified full replica")
        if tier.get("kind") not in ("vram", "ram", "disk"):
            raise ValueError("Unknown memory tier")
        if not isinstance(tier.get("capacity_bytes"), int) or tier["capacity_bytes"] < 0:
            raise ValueError("Tier capacities must be nonnegative byte counts after reserves")
        if not re.fullmatch(r"[A-Za-z0-9_.:\[\]-]+", tier.get("runtime_device", "")):
            raise ValueError("Provide the discovered llama.cpp runtime device for each tier")
        usage[tier["id"]] = 0
    scores = specification.get("access_counts", {})
    previous = specification.get("previous_placement", {})
    pinned = specification.get("pinned_placement", {})
    groups = weight_groups(manifest)
    known = {group["id"] for group in groups}
    if set(pinned) - known or set(previous) - known:
        raise ValueError("Placement references an unknown weight group")
    if any(value not in usage for value in pinned.values()):
        raise ValueError("Pinned placement references an unknown memory tier")
    # Dense/router weights precede expert banks. Among banks, measured access
    # count per byte favors frequently used banks without favoring larger ones.
    groups.sort(key=lambda row: (row["id"] not in pinned, row["expert_banks"],
                                -float(scores.get(row["id"], 0)) / max(1, row["bytes"]), row["id"]))
    assignments = []
    for group in groups:
        candidates = [tier for tier in tiers if group["id"] not in pinned or tier["id"] == pinned[group["id"]]]
        chosen = next((tier for tier in candidates if usage[tier["id"]] + group["bytes"] <= tier["capacity_bytes"]), None)
        if chosen is None:
            raise ValueError("No tier has capacity for weight group: " + group["id"])
        usage[chosen["id"]] += group["bytes"]
        assignments.append({**group, "tier": chosen["id"], "node": chosen["node"],
                            "kind": chosen["kind"], "runtime_device": chosen["runtime_device"]})
    moves = [{"group": row["id"], "from": previous[row["id"]], "to": row["tier"],
              "bytes": row["bytes"], "source": "target-node-local-replica"}
             for row in assignments if row["id"] in previous and previous[row["id"]] != row["tier"]]
    plan = {"version": 1, "model_id": manifest["model_id"], "manifest": manifest,
            "tiers": tiers, "usage_bytes": usage, "assignments": assignments, "relocations": moves,
            "runtime_adapter": "llama.cpp-static-rpc", "supports_live_migration": False,
            "placement_change_requires_reload": True, "large_weight_network_transfer_required": False,
            "small_tensor_transfers_may_be_required": True}
    plan["plan_id"] = identity(plan)
    return plan


def plan(manifest, specification):
    verified = set()
    for node in {row["node"] for row in specification.get("tiers", [])}:
        if replicas.inspect(node, manifest)["ready"]:
            verified.add(node)
    return make_plan(manifest, specification, verified)


def validate(plan):
    if plan.get("runtime_adapter") != "llama.cpp-static-rpc" or plan.get("plan_id") != identity({k: v for k, v in plan.items() if k != "plan_id"}):
        raise ValueError("Invalid scheduler plan identity or runtime adapter")
    if plan.get("supports_live_migration") is not False:
        raise ValueError("This adapter does not support live expert migration")


def cache_plans(plan):
    validate(plan)
    result = {}
    for node in {row["node"] for row in plan["assignments"] if row["node"] != "primary"}:
        names = [tensor["name"] for group in plan["assignments"] if group["node"] == node for tensor in group["tensors"]
                 if tensor["bytes"] > 10 * 1024 * 1024]
        if names:
            expression = "^(?:" + "|".join(re.escape(name) for name in names) + ")$"
            result[node] = replicas.assignment_plan(plan["manifest"], expression)
    return result


def prepare(plan):
    validate(plan)
    # Verify readiness everywhere before any cache preparation starts. Model
    # services remain untouched; source weights must exist at the target node.
    for node in {row["node"] for row in plan["assignments"]}:
        if not replicas.inspect(node, plan["manifest"])["ready"]:
            raise RuntimeError("Replica no longer verified on " + node)
    prepared = {node: replicas.on_node(node, "prepare_cache", cache_plan)
                for node, cache_plan in cache_plans(plan).items()}
    return {"plan_id": plan["plan_id"], "prepared": True, "caches": prepared,
            "requires_model_load": True, "supports_live_migration": False}


def runtime_options(plan):
    validate(plan)
    endpoints = sorted({match[1] for row in plan["assignments"]
                        if (match := re.search(r"\[([^\]]+)\]", row["runtime_device"]))})
    devices = sorted({row["runtime_device"].split("[")[0] for row in plan["assignments"]
                      if row["runtime_device"].startswith("RPC")})
    arguments = ["--fit", "off", "--load-mode", "mmap", "-ngl", "99", "--split-mode", "layer"]
    if endpoints:
        arguments += ["--rpc", ",".join(endpoints), "--device", ",".join(["CUDA0", *devices]),
                      "--tensor-split", ",".join(["1", *["0" for _ in devices]])]
    for group in plan["assignments"]:
        if group["runtime_device"] == "CUDA0":
            continue
        pattern = "^(?:" + "|".join(re.escape(tensor["name"]) for tensor in group["tensors"]) + ")$"
        arguments += ["--override-tensor", pattern + "=" + group["runtime_device"]]
    return {"arguments": arguments, "requires_configured_rpc_devices_and_tunnels": True,
            "supports_live_migration": False, "placement_change_requires_reload": True,
            "notes": ["Disk-tier CPU weights use mmap and OS paging; use a measured host resident-memory ceiling.",
                      "Budgets must already reserve KV cache, compute buffers, OS memory and other processes."]}
