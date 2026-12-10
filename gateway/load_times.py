"""Measured cold-start estimates for the exact deployed model configuration."""

import hashlib
import json
import statistics

from control import store

from . import registry


def signature(row):
    fields = ("node", "model", "context", "resource_group", "manager", "adapter", "profile")
    digest = hashlib.sha256(json.dumps({key: row.get(key) for key in fields},
                                     sort_keys=True).encode("utf-8"))
    profile = row.get("profile")
    if profile:
        path = (registry.ROOT / profile).resolve()
        if path.is_file() and path.is_relative_to(registry.ROOT.resolve()):
            digest.update(path.read_bytes())
    return digest.hexdigest()


def record(deployment, row, seconds):
    store.record_deployment_load(registry.DATABASE, deployment, signature(row), seconds)


def summaries(deployments):
    signatures = {name: signature(row) for name, row in deployments.items()}
    samples = store.deployment_load_samples(registry.DATABASE, signatures)
    return {name: ({"estimated_load_seconds": round(statistics.median(values), 1),
                   "last_load_seconds": round(values[0], 1),
                   "load_time_samples": len(values)} if values else
                  {"estimated_load_seconds": None, "last_load_seconds": None,
                   "load_time_samples": 0})
            for name, rows in samples.items()
            for values in [[row["seconds"] for row in rows]]}
