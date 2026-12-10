"""Warm image-size benchmarks through the public client and gateway aliases."""

import hashlib
import csv
import json
import struct
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gateway import registry, service_ports
from . import store

POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="image-lab")
EVENTS = {}
LOCK = threading.RLock()
IMAGE_ROOT = registry.ROOT / "state/image-benchmarks"
DEFAULT_PROMPT = "A blue potion bottle on a wooden table, detailed fantasy illustration"
BASELINE = "benchmarks/results/image-size-2060-3090-2026-10-09.csv"


def baseline():
    """Expose the earlier manual sweep as a read-only reference."""
    with (registry.ROOT / BASELINE).open(encoding="utf-8", newline="") as source:
        rows = list(csv.DictReader(source))
    return {"source": BASELINE, "rows": rows}


def profile_snapshot(row):
    path = row.get("profile")
    if not path:
        return {"external_url": row["base_url"]}
    return json.loads((registry.ROOT / path).read_text(encoding="utf-8-sig"))


def fingerprint(profile):
    encoded = json.dumps(profile, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def deployments():
    """List testable image aliases and the exact profiles they currently select."""
    data = registry.load()
    prior = store.image_runs(registry.DATABASE)
    result = []
    for alias, settings in data["aliases"].items():
        name = settings["deployment"]
        row = data["deployments"][name]
        if registry.kind(row) != "image-generation":
            continue
        profile = profile_snapshot(row)
        profile_hash = fingerprint(profile)
        matched = [run for run in prior if run["specification"]["deployment"] == name
                   and run["specification"]["profile_sha256"] == profile_hash]
        successes = [step["size"] for run in matched for step in run["result"].get("steps", [])
                     if step["status"] == "success"]
        failures = [step["size"] for run in matched for step in run["result"].get("steps", [])
                    if step["status"] == "failed"]
        result.append({"alias": alias, "deployment": name, "model": row["model"],
                       "node": row["node"], "profile_sha256": profile_hash,
                       "profile": profile, "description": settings.get("description", ""),
                       "supports_prompt_enhancement": settings.get("supports_prompt_enhancement", False),
                       "alternates": settings.get("alternates", []),
                       "largest_verified_square": max(successes, default=None),
                       "smallest_failed_square": min(failures, default=None)})
    return result


def running_on(node):
    with LOCK:
        return any(active_node == node for _, active_node in EVENTS.values())


def validate_sizes(value):
    if isinstance(value, str):
        try:
            value = [int(part.strip()) for part in value.split(",")]
        except ValueError as error:
            raise ValueError("Sizes must be comma-separated pixel widths") from error
    if (not isinstance(value, list) or not 1 <= len(value) <= 12 or
            any(type(size) is not int or size < 256 or size > 4096 or size % 64 for size in value) or
            value != sorted(set(value))):
        raise ValueError("Use 1–12 distinct ascending square sizes, 256–4096 pixels in multiples of 64")
    return value


def start(value):
    alias = value.get("alias")
    choices = {item["alias"]: item for item in deployments()}
    if alias not in choices:
        raise ValueError("Choose a registered image alias")
    selected = choices[alias]
    if selected["alternates"]:
        raise ValueError("Image Lab needs an alias with one deployment so results identify the tested machine")
    sizes = validate_sizes(value.get("sizes", [512, 768, 1024, 1536, 2048]))
    prompt = value.get("prompt", DEFAULT_PROMPT)
    repeats = value.get("repetitions", 1)
    stop_on_failure = value.get("stop_on_failure", True)
    enhance_prompt = value.get("enhance_prompt")
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 500:
        raise ValueError("Prompt must contain 1–500 characters")
    if type(repeats) is not int or not 1 <= repeats <= 3:
        raise ValueError("Repetitions must be between 1 and 3")
    if type(stop_on_failure) is not bool:
        raise ValueError("stop_on_failure must be true or false")
    if enhance_prompt is not None and type(enhance_prompt) is not bool:
        raise ValueError("enhance_prompt must be true or false")
    from . import jobs
    node = selected["node"]
    with jobs.EVENT_LOCK, LOCK:
        if running_on(node) or jobs.running_on(node):
            raise RuntimeError("A benchmark is already running on this machine")
        specification = {"alias": alias, "deployment": selected["deployment"],
                         "model": selected["model"], "node": node,
                         "profile": selected["profile"],
                         "profile_sha256": selected["profile_sha256"],
                         "sizes": sizes, "prompt": prompt.strip(),
                         "repetitions": repeats, "stop_on_failure": stop_on_failure}
        if enhance_prompt is not None:
            specification["enhance_prompt"] = enhance_prompt
        run_id = store.create_image_run(registry.DATABASE, specification)
        event = threading.Event()
        EVENTS[run_id] = (event, node)
    POOL.submit(_run, run_id, specification, event)
    return store.image_run(registry.DATABASE, run_id)


def _client():
    source = registry.ROOT / "client/src"
    if not source.is_dir():
        raise RuntimeError("Client submodule is missing")
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
    from atrium_client import AtriumClient
    return AtriumClient(url=service_ports.url("gateway"),
                            api_key_file=registry.ROOT / "state/gateway-client-key.txt")


def _profile_unchanged(specification):
    data = registry.load()
    alias = data["aliases"].get(specification["alias"])
    if not alias or alias["deployment"] != specification["deployment"] or alias.get("alternates"):
        raise RuntimeError("Alias routing changed during the benchmark")
    row = data["deployments"][specification["deployment"]]
    if fingerprint(profile_snapshot(row)) != specification["profile_sha256"]:
        raise RuntimeError("Image service profile changed during the benchmark")


def _diagnostic(specification):
    name = specification["deployment"]
    path = Path("logs") / ("image-" + name + ".log")
    try:
        if specification["node"] == "primary":
            content = (registry.ROOT / path).read_text(encoding="utf-8", errors="replace")[-12000:]
        else:
            from cluster_observer import ssh_command, ssh_payload
            from gateway import remote
            code = ("from pathlib import Path\n"
                    f"p=Path({str(path)!r})\n"
                    "print(p.read_text(encoding='utf-8',errors='replace')[-12000:] if p.exists() else '')\n")
            process = subprocess.run(ssh_command(remote.node()), input=ssh_payload(code),
                                     capture_output=True, text=True, timeout=20)
            content = process.stdout if process.returncode == 0 else ""
        lines = [line.strip() for line in content.splitlines()
                 if any(mark in line.lower() for mark in
                        ("[error", "cannot make enough memory", "cuda error", "failed during"))]
        return " | ".join(lines[-4:])[-700:]
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return ""


def _request(client, specification, size, output):
    started = time.monotonic()
    options = {"enhance_prompt": specification["enhance_prompt"]} if "enhance_prompt" in specification else {}
    image = client.generate_image(specification["prompt"], model=specification["alias"],
                                  size=f"{size}x{size}", timeout=900, **options)
    seconds = round(time.monotonic() - started, 2)
    if not image.startswith(b"\x89PNG\r\n\x1a\n") or len(image) < 24:
        raise RuntimeError("Image service returned an invalid PNG")
    if struct.unpack(">II", image[16:24]) != (size, size):
        raise RuntimeError("Image dimensions differ from the requested size")
    output.write_bytes(image)
    return {"seconds": seconds, "bytes": len(image)}


def _run(run_id, specification, event):
    result = {"phase": "queued", "warmup_seconds": None, "steps": []}
    folder = IMAGE_ROOT / str(run_id)
    failure = None
    cancelled = False
    try:
        folder.mkdir(parents=True, exist_ok=True)
        client = _client()
        _profile_unchanged(specification)
        result["phase"] = "warming"
        store.update_image_run(registry.DATABASE, run_id, state="warming", result=result)
        if event.is_set():
            raise InterruptedError("Benchmark cancelled before warmup")
        warmup = _request(client, specification, specification["sizes"][0], folder / "warmup.png")
        result["warmup_seconds"] = warmup["seconds"]
        result["phase"] = "running"
        store.update_image_run(registry.DATABASE, run_id,
                               state="cancelling" if event.is_set() else "running", result=result)
        for size in specification["sizes"]:
            for repetition in range(1, specification["repetitions"] + 1):
                if event.is_set():
                    raise InterruptedError("Benchmark cancelled after the current image")
                _profile_unchanged(specification)
                filename = f"{size}-{repetition}.png"
                step = {"size": size, "repetition": repetition}
                started = time.monotonic()
                try:
                    metrics = _request(client, specification, size, folder / filename)
                    step.update(metrics, status="success", image=filename)
                except (OSError, RuntimeError, ValueError, KeyError) as error:
                    step.update(status="failed", seconds=round(time.monotonic() - started, 2),
                                error=str(error), diagnostic=_diagnostic(specification))
                result["steps"].append(step)
                store.update_image_run(registry.DATABASE, run_id,
                                       state="cancelling" if event.is_set() else "running", result=result)
                if step["status"] == "failed" and specification["stop_on_failure"]:
                    break
            if result["steps"][-1]["status"] == "failed" and specification["stop_on_failure"]:
                break
    except InterruptedError as error:
        cancelled, failure = True, str(error)
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        failure = str(error)
        if result["phase"] == "warming":
            result["warmup_error"] = failure
            result["warmup_diagnostic"] = _diagnostic(specification)
    finally:
        result["phase"] = "finished"
        with LOCK:
            state = "cancelled" if cancelled or event.is_set() else "failed" if failure else "done"
            store.update_image_run(registry.DATABASE, run_id, state=state, result=result, error=failure)
            EVENTS.pop(run_id, None)


def cancel(run_id):
    with LOCK:
        row = store.image_run(registry.DATABASE, run_id)
        if row["state"] in ("done", "failed", "cancelled"):
            return row
        item = EVENTS.get(run_id)
        if not item:
            return row
        item[0].set()
        store.update_image_run(registry.DATABASE, run_id, state="cancelling",
                               result=row["result"])
        return store.image_run(registry.DATABASE, run_id)
