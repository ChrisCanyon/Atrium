"""Node-local verification and cache preparation, independent of model services.

This module is also sent through the existing authenticated SSH transport. Keep
it standalone so a node can prepare weights without a running control service.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time


def inside(root, relative, directory=None):
    root = Path(root).resolve()
    if not isinstance(relative, str) or Path(relative).is_absolute() or "\\" in relative:
        raise ValueError("Use a repository-relative path with forward slashes")
    path = (root / relative).resolve()
    allowed = (root / directory).resolve() if directory else root
    if not path.is_relative_to(allowed) or path == allowed:
        raise ValueError("Path escapes its allowed directory")
    return path


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    temporary.replace(path)


def fingerprint(path):
    details = path.stat()
    return {"bytes": details.st_size, "mtime_ns": details.st_mtime_ns}


def validate_manifest(manifest):
    if manifest.get("version") != 1 or not manifest.get("files"):
        raise ValueError("Unsupported or empty replica manifest")
    paths = []
    for item in manifest["files"]:
        if not re.fullmatch(r"[0-9a-f]{64}", item.get("sha256", "")):
            raise ValueError("Every model file needs a SHA-256 identity")
        if not isinstance(item.get("bytes"), int) or item["bytes"] <= 0:
            raise ValueError("Model file size must be positive")
        paths.append(item["path"])
    if len(set(paths)) != len(paths):
        raise ValueError("Duplicate model file path")


def inspect_replica(root, manifest, verify=False):
    validate_manifest(manifest)
    rows = []
    for item in manifest["files"]:
        path = inside(root, item["path"], "models")
        ticket = inside(root, "state/model-replicas/" + item["sha256"] + ".json", "state")
        row = {"path": item["path"], "sha256": item["sha256"], "available": path.is_file(), "verified": False}
        if path.is_file():
            current = fingerprint(path)
            row["size_matches"] = current["bytes"] == item["bytes"]
            try:
                saved = json.loads(ticket.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                saved = {}
            row["verified"] = (saved.get("path") == item["path"] and saved.get("sha256") == item["sha256"]
                               and saved.get("fingerprint") == current and row["size_matches"])
            if verify:
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
                        digest.update(chunk)
                if not row["size_matches"] or digest.hexdigest() != item["sha256"]:
                    raise ValueError("Replica checksum mismatch: " + item["path"])
                if fingerprint(path) != current:
                    raise RuntimeError("Model changed during verification")
                save(ticket, {"path": item["path"], "sha256": item["sha256"], "fingerprint": current, "verified_at": time.time()})
                row["verified"] = True
        rows.append(row)
    return {"model_id": manifest.get("model_id"), "ready": all(row["verified"] for row in rows), "files": rows}


def validate_plan(plan):
    validate_manifest(plan)
    if plan.get("cache_format") != "llama.cpp-rpc-fnv1a64-v1" or not plan.get("assignments"):
        raise ValueError("Unsupported or empty RPC cache plan")
    files = {item["path"]: item for item in plan["files"]}
    for row in plan["assignments"]:
        item = files.get(row.get("path"))
        if item is None or not re.fullmatch(r"[A-Za-z0-9._-]+", row.get("name", "")):
            raise ValueError("Unknown source file or invalid tensor name")
        offset, count = row.get("offset"), row.get("bytes")
        if not isinstance(offset, int) or not isinstance(count, int) or offset < 0 or count <= 10 * 1024 * 1024:
            raise ValueError("Invalid cache tensor range or size")
        if offset + count > item["bytes"]:
            raise ValueError("Tensor extends beyond its verified source file")
        known = {(tensor["name"], tensor["offset"], tensor["bytes"]) for tensor in item.get("tensors", [])}
        if (row["name"], offset, count) not in known:
            raise ValueError("Assignment differs from the model tensor index")
    encoded = json.dumps({k: v for k, v in plan.items() if k != "plan_id"}, sort_keys=True, separators=(",", ":"))
    identity = hashlib.sha256(encoded.encode()).hexdigest()
    if plan.get("plan_id") != identity:
        raise ValueError("Cache plan identity does not match its contents")


def cache_status(root, plan, cache_root="state/rpc-cache"):
    validate_plan(plan)
    cache = inside(root, cache_root, "state") / "rpc"
    marker = inside(root, "state/rpc-cache-plans/" + plan["plan_id"] + ".json", "state")
    try:
        saved = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    rows = saved.get("tensors", [])
    ready = (saved.get("cache_root") == cache_root and len(rows) == len(plan["assignments"])
             and inspect_replica(root, plan)["ready"])
    for row in rows:
        if not re.fullmatch(r"[0-9a-f]{16}", row.get("hash", "")):
            ready = False
            break
        path = cache / row["hash"]
        if not path.is_file() or fingerprint(path) != row.get("fingerprint"):
            ready = False
    return {"model_id": plan["model_id"], "plan_id": plan["plan_id"], "ready": bool(ready),
            "planned_tensors": len(plan["assignments"]), "cached_tensors": len(rows),
            "weight_bytes": sum(row["bytes"] for row in plan["assignments"]),
            "cache_directory": str(cache),
            "rpc_environment": {"LLAMA_CACHE": str(cache.parent)}, "rpc_arguments": ["--cache"]}


def prepare_cache(root, plan, helper="runtime/rpc-cache/seed_rpc_cache.exe", cache_root="state/rpc-cache"):
    validate_plan(plan)
    replica = inspect_replica(root, plan)
    if not replica["ready"]:
        raise RuntimeError("Verify the complete local replica before preparing assigned weights")
    previous = cache_status(root, plan, cache_root)
    if previous["ready"]:
        return previous
    executable = inside(root, helper)
    if not executable.is_file():
        raise FileNotFoundError("Build or install the RPC cache helper: " + helper)
    cache = inside(root, cache_root, "state") / "rpc"
    cache.mkdir(parents=True, exist_ok=True)
    work = inside(root, "state/rpc-cache-plans/" + plan["plan_id"], "state")
    work.mkdir(parents=True, exist_ok=True)
    rows = []
    for index, item in enumerate(plan["files"]):
        selected = [row for row in plan["assignments"] if row["path"] == item["path"]]
        if not selected:
            continue
        listing = work / f"source-{index}.tsv"
        listing.write_text("".join(f'{row["name"]}\t{row["offset"]}\t{row["bytes"]}\n' for row in selected), encoding="utf-8")
        completed = subprocess.run([str(executable), str(inside(root, item["path"], "models")), str(listing), str(cache)],
            capture_output=True, text=True, timeout=3600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if completed.returncode:
            raise RuntimeError("Local RPC cache preparation failed: " + completed.stderr[-1200:])
        entries = [json.loads(line) for line in completed.stdout.splitlines() if line.startswith("{")]
        if len(entries) != len(selected):
            raise RuntimeError("Cache helper returned an incomplete tensor list")
        for entry, assigned in zip(entries, selected):
            if entry.get("tensor") != assigned["name"] or entry.get("bytes") != assigned["bytes"] or not re.fullmatch(r"[0-9a-f]{16}", entry.get("hash", "")):
                raise RuntimeError("Cache helper output differs from the assignment")
            entry["fingerprint"] = fingerprint(cache / entry["hash"])
            if entry["fingerprint"]["bytes"] != assigned["bytes"]:
                raise RuntimeError("Prepared cache file has the wrong size")
            rows.append(entry)
    marker = work.with_suffix(".json")
    save(marker, {"plan_id": plan["plan_id"], "cache_root": cache_root, "tensors": rows, "prepared_at": time.time()})
    return cache_status(root, plan, cache_root)
