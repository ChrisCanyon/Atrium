"""Cheap runtime rate snapshots for the Activity page, without content logging."""

import json
from pathlib import Path
import re

import psutil

from cluster_probe import questwend_snapshot, runtime_log_tail

from . import hardware


ROOT = Path(__file__).resolve().parents[1]
DEPLOYMENT = re.compile(r"[a-z0-9][a-z0-9-]{1,63}\Z")
FIELDS = ("state", "dps", "prefill_tps", "prefill", "context_used",
          "slots_busy", "slots_total", "slots")


def snapshot():
    """Read QuestWend scalars locally and llama counters over existing transports."""
    models = {}
    for row in hardware.local_deployments():
        deployment = row.get("deployment_id")
        identity = row.get("instance_id")
        if not isinstance(deployment, str) or not DEPLOYMENT.fullmatch(deployment):
            continue
        if not isinstance(identity, str):
            continue
        try:
            settings = json.loads((ROOT / "state/launch" / (deployment + ".json")).read_text(encoding="utf-8-sig"))
            if settings.get("runtime_kind") != "questwend":
                continue
            pid = int((ROOT / "state/deployments" / deployment / "model.pid").read_text(encoding="ascii"))
            process = psutil.Process(pid)
            started = process.create_time()
            if identity != row.get("node_id", "") + ":" + str(pid) + ":" + str(int(started)):
                continue
            text, age = runtime_log_tail(ROOT / "logs/deployments" / deployment / "model.stderr.log", started)
            if age is None:
                continue
            current = questwend_snapshot(text, age, row.get("configured_context"))
            prefill = current.get("prefill")
            if isinstance(prefill, dict):
                prefill.pop("sample_age_seconds", None)
            for slot in current.get("slots") or []:
                if isinstance(slot.get("prefill"), dict):
                    slot["prefill"].pop("sample_age_seconds", None)
            models[deployment] = {"instance_id": identity, **{key: current.get(key) for key in FIELDS}}
        except (OSError, ValueError, KeyError, TypeError, psutil.Error):
            continue
    from . import llama_rates, token_history
    models.update(llama_rates.snapshot(hardware.runtime_deployments()))
    token_history.observe(list(models.values()))
    token_history.attach(list(models.values()))
    return {"models": models}
