"""Isolated, operator-triggered profile trial on one machine."""

import base64
import json
import struct
import threading
import time
import zlib
from contextlib import ExitStack
from datetime import datetime, timezone

from . import admission, manager, registry


def _vision_probe_png():
    """A small red PNG that requires image input to answer the probe."""
    def chunk(tag, payload):
        return (struct.pack(">I", len(payload)) + tag + payload +
                struct.pack(">I", zlib.crc32(tag + payload) & 0xffffffff))

    width = height = 128
    rows = b"".join(b"\x00" + b"\xff\x00\x00" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" +
            chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def _loaded_on_node(data, node):
    rows = {}
    for name, row in data["deployments"].items():
        if row["node"] != node:
            continue
        healthy = manager.ready(row)
        if row["manager"] == "secondary-local" and not healthy:
            from . import remote
            if remote.action("status", name, row)["instance"]:
                raise RuntimeError("Secondary CPU process is running without a verified tunnel; test refused")
        if healthy:
            rows.setdefault(row["base_url"], (name, row))
    return list(rows.values())


def run(deployment, preset, max_tokens=256):
    if not isinstance(deployment, str) or not isinstance(preset, str) or not registry.NAME.fullmatch(preset):
        raise ValueError("Invalid deployment or saved preset")
    if type(max_tokens) is not int or not 1 <= max_tokens <= 4096:
        raise ValueError("Invalid test output limit")
    from control import store
    path = store.materialize_profile(registry.DATABASE, preset, registry.ROOT)
    target = json.loads(path.read_text(encoding="utf-8-sig"))
    target["model"] = (registry.ROOT / target["model_path"]).stem
    data = registry.load()
    original_configuration = store.deployment_configuration(registry.DATABASE, deployment)
    if deployment not in data["deployments"]:
        raise ValueError("Unknown deployment")
    row = data["deployments"][deployment]
    node = row["node"]
    expected_id = "node-3090" if node == "primary" else manager._secondary_node_id()
    if target.get("node_id") != expected_id or target.get("host") != "127.0.0.1":
        raise ValueError("Test profile must belong to the selected machine and bind loopback")
    if row["manager"] not in ("primary", "local", "secondary-local", "secondary-fast-chat"):
        raise ValueError("Profile testing is unavailable for this managed worker")
    expected_port = (json.loads((registry.ROOT / row["profile"]).read_text(encoding="utf-8-sig"))["port"]
                     if row["manager"] == "secondary-local" else
                     row["remote_port"] if row["manager"].startswith("secondary-") else manager.url_port(row["base_url"]))
    if target.get("port") != expected_port:
        raise ValueError("Test profile must use the selected deployment's port")
    slots, context = target.get("parallel", 1), target.get("context_size")
    if type(slots) is not int or slots < 1 or type(context) is not int or context < 1024 * slots:
        raise ValueError("Invalid test profile context")
    if row["manager"] == "secondary-local" and (target.get("backend") != "cpu" or target.get("gpu_layers") != 0):
        raise ValueError("Secondary local profile must use the CPU backend")
    if node == "primary":
        for field in ("model_path", "runtime_path", "mmproj_path"):
            if field == "mmproj_path" and not target.get(field):
                continue
            asset = (registry.ROOT / target.get(field, "")).resolve()
            if not asset.is_relative_to(registry.ROOT.resolve()) or not asset.is_file():
                raise ValueError("Test profile asset is unavailable")
    # Activation validates endpoint, context contract, asset paths and manager support.
    groups = sorted({item["resource_group"] for item in data["deployments"].values() if item["node"] == node})
    with manager.LOCK:
        if node in manager.TESTING_NODES:
            raise RuntimeError("Machine is already running a profile test")
        manager.TESTING_NODES.add(node)
    manager.TEST_THREAD.active = True
    loaded = []
    try:
        with ExitStack() as stack:
            for group in groups:
                stack.enter_context(manager._group(group))
            stack.enter_context(manager._node(node))
            if manager._node_reserved(row):
                raise RuntimeError("Machine is reserved by an OpenChamber session")
            if any(manager.ACTIVE.get(name, 0) for name, item in data["deployments"].items() if item["node"] == node):
                raise RuntimeError("Machine has active gateway requests")
            loaded = _loaded_on_node(data, node)
            for name, item in loaded:
                if manager._busy(item) or not manager._owner_name(name, item):
                    raise RuntimeError("Loaded model is busy or not gateway-owned; test refused")
            for name, item in loaded:
                manager._unload(name, item)
            baseline = admission.available_mb(node)
            original_config = ((registry.ROOT / "config.json").read_text(encoding="utf-8-sig")
                               if row["manager"] == "primary" else None)
            samples = [baseline]
            hardware = []
            errors = []
            stop = threading.Event()
            def sample():
                while not stop.is_set():
                    try:
                        samples.append(admission.available_mb(node))
                    except Exception as error:
                        errors.append(str(error))
                    stop.wait(0.25 if node == "primary" else 2)
            sampler = threading.Thread(target=sample, daemon=True)
            def sample_hardware():
                from cluster_observer import collect, registry as node_registry
                spec = next(item for item in node_registry()["nodes"] if ("ssh" in item) == (node == "secondary"))
                while not stop.is_set():
                    try:
                        point = collect(spec)
                        hardware.append({"cpu_percent": point.get("cpu", {}).get("utilization_percent"),
                                         "gpu_used_mb": [gpu.get("memory_used_bytes") // 1048576
                                                         if isinstance(gpu.get("memory_used_bytes"), int) else None
                                                         for gpu in point.get("gpus", [])],
                                         "gpu_percent": [gpu.get("utilization_percent") for gpu in point.get("gpus", [])]})
                    except Exception:
                        pass
                    stop.wait(2 if node == "primary" else 5)
            hardware_sampler = threading.Thread(target=sample_hardware, daemon=True)
            sampler.start()
            hardware_sampler.start()
            answer = None
            elapsed = None
            trial_error = None
            restore_error = None
            try:
                manager.activate_profile(deployment, preset)
                active = registry.load()["deployments"][deployment]
                started = time.monotonic()
                if target.get("mmproj_path"):
                    image_url = "data:image/png;base64," + base64.b64encode(_vision_probe_png()).decode("ascii")
                    content = [{"type": "text", "text": "What is the color of this image? Answer with one color name."},
                               {"type": "image_url", "image_url": {"url": image_url}}]
                    messages = [{"role": "user", "content": content}]
                else:
                    messages = [{"role": "user", "content": "Describe a quiet village tavern in a few paragraphs."}]
                answer = manager.request(active, "/v1/chat/completions", {
                    "model": active["model"], "messages": messages,
                    "max_tokens": max_tokens, "reasoning_effort": "low"} if target.get("mmproj_path") else {
                    "model": active["model"], "messages": messages,
                    "max_tokens": max_tokens}, timeout=1800)
                elapsed = time.monotonic() - started
                if target.get("mmproj_path"):
                    reply = answer.get("choices", [{}])[0].get("message", {}).get("content", "")
                    if "red" not in (reply or "").lower():
                        raise RuntimeError("Vision probe did not identify the red image: " + repr(reply))
                samples.append(admission.available_mb(node))
            except Exception as error:
                trial_error = error
            finally:
                stop.set()
                sampler.join(timeout=15)
                hardware_sampler.join(timeout=15)
                try:
                    current = registry.load()
                    trial = current["deployments"][deployment]
                    if not manager.ready(trial) and manager._is_owned(deployment, trial):
                        raise RuntimeError("Test model process is unhealthy but still running; manual recovery required")
                    if manager.ready(trial) and manager._owner_name(deployment, trial):
                        manager._unload(deployment, trial)
                    current["deployments"][deployment] = row
                    registry.save(current)
                    if original_configuration:
                        store.set_deployment_configuration(registry.DATABASE, deployment,
                                                           original_configuration["id"])
                    if original_config is not None:
                        (registry.ROOT / "config.json").write_text(original_config, encoding="utf-8")
                    for name, _ in loaded:
                        for attempt in range(2):
                            try:
                                manager.ensure(name, registry.load())
                                break
                            except RuntimeError:
                                if attempt:
                                    raise
                                time.sleep(5)
                except Exception as error:
                    restore_error = error
            if trial_error or restore_error:
                parts = []
                if trial_error:
                    parts.append("Test failed: " + str(trial_error))
                if restore_error:
                    parts.append("Restore failed: " + str(restore_error))
                raise RuntimeError("; ".join(parts))
            if errors:
                raise RuntimeError("RAM sampling failed: " + errors[0])
            usage = answer.get("usage", {}) if isinstance(answer, dict) else {}
            peaks = lambda values: max((value for value in values if isinstance(value, (int, float))), default=None)
            result = {"deployment": deployment, "profile": preset, "node": node,
                      "tested_at": datetime.now(timezone.utc).isoformat(),
                      "previously_loaded": [name for name, _ in loaded],
                      "baseline_available_mb": baseline, "minimum_available_mb": min(samples),
                      "additional_ram_mb": max(0, baseline - min(samples)),
                      "sample_count": len(samples), "test_seconds": round(elapsed, 2),
                      "completion_tokens": usage.get("completion_tokens"),
                      "vision_probe_answer": (answer.get("choices", [{}])[0].get("message", {}).get("content")
                                              if target.get("mmproj_path") else None),
                      "peak_cpu_percent": peaks(point["cpu_percent"] for point in hardware),
                      "peak_gpu_memory_mb": peaks(value for point in hardware for value in point["gpu_used_mb"]),
                      "peak_gpu_percent": peaks(value for point in hardware for value in point["gpu_percent"]),
                      "restored": True,
                      "note": "Previous models restored. RAM result covers this short trial; use a representative workload before certifying coexistence."}
            output = registry.ROOT / "logs/profile-tests"
            output.mkdir(parents=True, exist_ok=True)
            record = output / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + preset + ".json")
            with record.open("x", encoding="utf-8") as stream:
                json.dump(result, stream, indent=2)
            result["record"] = record.resolve().relative_to(registry.ROOT.resolve()).as_posix()
            return result
    finally:
        manager.TEST_THREAD.active = False
        with manager.LOCK:
            manager.TESTING_NODES.discard(node)
