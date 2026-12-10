"""Operator workflow for complete model replicas and fixed RPC assignments."""

import hashlib
import json
from pathlib import Path
import re

from gateway import registry
from . import catalog, gguf, replica_files, store


def create_manifest(paths, root=None):
    root = Path(root or registry.ROOT).resolve()
    try:
        from gguf import GGUFReader
    except ImportError as error:
        raise RuntimeError("Install the cluster requirements to index GGUF tensor ranges (gguf package required)") from error
    files = []
    for relative in paths:
        path = replica_files.inside(root, relative, "models")
        if path.suffix.lower() != ".gguf":
            raise ValueError("Model replicas currently accept GGUF files")
        current = replica_files.fingerprint(path)
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
                digest.update(chunk)
        reader = GGUFReader(path)
        files.append({"path": relative, "sha256": digest.hexdigest(), "bytes": current["bytes"],
                      "metadata": gguf.inspect(path),
                      "tensors": [{"name": tensor.name, "offset": int(tensor.data_offset), "bytes": int(tensor.n_bytes)} for tensor in reader.tensors]})
        if replica_files.fingerprint(path) != current:
            raise RuntimeError("Model changed while indexing")
    manifest = {"version": 1, "files": files}
    replica_files.validate_manifest(manifest)
    manifest["model_id"] = (files[0]["sha256"] if len(files) == 1 else hashlib.sha256(
        json.dumps(sorted(item["sha256"] for item in files)).encode()).hexdigest())
    manifest["total_bytes"] = sum(item["bytes"] for item in files)
    return manifest


def assignment_plan(manifest, pattern):
    replica_files.validate_manifest(manifest)
    expression = re.compile(pattern)
    rows = [{"path": item["path"], **tensor} for item in manifest["files"] for tensor in item.get("tensors", [])
            if tensor["bytes"] > 10 * 1024 * 1024 and expression.search(tensor["name"])]
    plan = {"version": 1, "model_id": manifest["model_id"], "files": manifest["files"],
            "cache_format": "llama.cpp-rpc-fnv1a64-v1", "tensor_pattern": pattern, "assignments": rows}
    plan["plan_id"] = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    replica_files.validate_plan(plan)
    return plan


def on_node(node, action, document, **options):
    if action not in ("inspect_replica", "cache_status", "prepare_cache"):
        raise ValueError("Unknown replica action")
    if node == "primary":
        return getattr(replica_files, action)(registry.ROOT, document, **options)
    if node != "secondary":
        raise ValueError("Unknown node")
    source = Path(replica_files.__file__).read_text(encoding="utf-8")
    code = ("__name__='replica_files_remote'\n" + source + "\nprint(json.dumps(" + action +
            "(Path.cwd()," + repr(document) + ",**" + repr(options) + ")),flush=True)")
    return catalog._remote(code, timeout=7200)


def inspect(node, manifest, verify=False):
    result = on_node(node, "inspect_replica", manifest, verify=verify)
    if verify and result["ready"]:
        for item in manifest["files"]:
            store.add_model(registry.DATABASE, item["sha256"], item["bytes"], item.get("metadata", {}), node, item["path"])
    return result
