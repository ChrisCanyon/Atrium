"""Conservative shared-RAM admission for distinct deployments on one machine."""

import json

from . import registry
from .request_lifecycle import ResourceWaitTimeout

RAM_FLOOR_MB = 2048


def available_mb(node):
    if node == "primary":
        import psutil
        return psutil.virtual_memory().available // 1048576
    from cluster_observer import collect, registry as node_registry
    spec = next(item for item in node_registry()["nodes"] if "ssh" in item)
    sample = collect(spec)
    value = sample.get("ram", {}).get("available_bytes")
    if not isinstance(value, int) or value < 0:
        raise RuntimeError("Secondary RAM inventory unavailable")
    return value // 1048576


def available_vram_mb(node):
    from cluster_observer import collect, registry as node_registry
    spec = next(item for item in node_registry()["nodes"]
                if (node == "primary" and "ssh" not in item) or (node == "secondary" and "ssh" in item))
    sample = collect(spec)
    gpus = sample.get("gpus", [])
    if not gpus or not isinstance(gpus[0].get("memory_total_bytes"), int):
        raise RuntimeError("GPU inventory unavailable")
    gpu = gpus[0]
    return max(0, gpu["memory_total_bytes"] - gpu.get("memory_used_bytes", 0)) // 1048576


def minimum_ram_mb(target_name, target):
    """Read the active saved configuration; zero explicitly allows paging."""
    from control import store
    saved = (store.deployment_configuration(registry.DATABASE, target_name)
             if registry.DATABASE.is_file() else None)
    if saved:
        settings = saved["settings"]
    else:
        relative_path = target.get("profile")
        path = registry.ROOT / relative_path if relative_path else None
        settings = (json.loads(path.read_text(encoding="utf-8-sig"))
                    if path and path.is_file() else {})
    minimum = settings.get("min_available_ram_mb", RAM_FLOOR_MB)
    if type(minimum) is not int or minimum < 0:
        raise ValueError("Profile RAM floor must be a nonnegative MiB value")
    return max(RAM_FLOOR_MB, minimum) if minimum else 0


def check(target_name, data, ready, *, check_headroom=True):
    """Run after same-resource-group workers are stopped, before starting target."""
    target = data["deployments"][target_name]
    others = [(name, row) for name, row in data["deployments"].items()
              if name != target_name and row["node"] == target["node"]
              and row["resource_group"] != target["resource_group"] and ready(row)]
    # Aliases can have duplicate deployment rows pointing at one physical server.
    others = list({row["base_url"]: (name, row) for name, row in others}.values())
    if others:
        if target.get("exclusive_node") or any(row.get("exclusive_node") for _, row in others):
            raise RuntimeError("A loaded model requires exclusive use of this machine")
        if not target.get("ram_required_mb") or (target["manager"] != "service-process" and
                any(not row.get("ram_required_mb") for _, row in others)):
            raise RuntimeError("Coexistence needs measured RAM requirements for both loaded and requested models")
    # Same-group workers still own their RAM during candidate selection. Check
    # policy now, then check actual free memory after ensure() unloads them.
    if not check_headroom:
        return
    free = available_mb(target["node"])
    minimum = minimum_ram_mb(target_name, target)
    if free < minimum:
        raise ResourceWaitTimeout(f"Machine needs {minimum:,} MiB RAM headroom; only {free:,} MiB is available. Close other applications and retry.", code="insufficient_ram")
    if others:
        needed = target["ram_required_mb"] + minimum
        if free < needed:
            raise ResourceWaitTimeout(f"Coexistence needs {needed:,} MiB free; only {free:,} MiB is available", code="insufficient_ram")


def check_gpu(target):
    required = target.get("vram_required_mb", 0)
    if not required:
        return
    free = available_vram_mb(target["node"])
    needed = required + 512
    if free < needed:
        raise ResourceWaitTimeout(f"GPU needs {needed:,} MiB free; only {free:,} MiB is available. Close other GPU applications and retry.", code="insufficient_vram")
