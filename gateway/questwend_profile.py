"""Launch saved QuestWend profiles through the existing local model lifecycle."""
import json
import os
from pathlib import Path
import re
import subprocess

import psutil


def validate(settings):
    if settings.get("runtime_kind") != "questwend":
        raise ValueError("Expected a QuestWend profile")
    if settings.get("parallel", 1) != 1:
        raise ValueError("QuestWend currently supports one managed slot")
    if not isinstance(settings.get("served_model_id"), str) or not settings["served_model_id"]:
        raise ValueError("QuestWend needs its GGUF general.name as served_model_id")
    if settings.get("kv_cache_type", "f16") not in ("f16", "q8_0"):
        raise ValueError("QuestWend attention cache supports f16 or q8_0")
    options = settings.get("runtime_options")
    if not isinstance(options, dict) or set(options) != {"vram_budget", "ngram_cache_mib", "expert_ram_cache", "cuda_runtime_path"}:
        raise ValueError("Provide the four supported QuestWend runtime options")
    for field in ("vram_budget", "expert_ram_cache"):
        if not isinstance(options[field], str) or not re.fullmatch(r"[1-9][0-9]*[MG]", options[field]):
            raise ValueError("Invalid QuestWend memory size: " + field)
    if type(options["ngram_cache_mib"]) is not int or options["ngram_cache_mib"] < 0:
        raise ValueError("Invalid ngram cache size")
    if not isinstance(options["cuda_runtime_path"], str) or not options["cuda_runtime_path"]:
        raise ValueError("Provide a CUDA runtime directory")
    environment = settings.get("runtime_environment", {})
    if not isinstance(environment, dict) or any(
            not isinstance(name, str) or not name.startswith(("QWEN_", "GGML_CUDA_")) or
            not isinstance(value, str) or "\x00" in value for name, value in environment.items()):
        raise ValueError("QuestWend environment accepts QWEN_ and GGML_CUDA_ string settings")


def profile(row, root):
    path = row.get("profile")
    if not path or row.get("manager") != "local":
        return None
    settings = json.loads((root / path).read_text(encoding="utf-8-sig"))
    return settings if settings.get("runtime_kind") == "questwend" else None


def cache_arguments(settings, root):
    """Legacy runtimes use F16; Q8 must be explicitly supported by the binary."""
    cache_type = settings.get("kv_cache_type", "f16")
    if cache_type == "f16":
        return []
    if cache_type != "q8_0":
        raise ValueError("QuestWend attention cache supports f16 or q8_0")
    runtime = (Path(root) / settings["runtime_path"]).resolve()
    manifest = runtime.with_name("capabilities.json")
    if not manifest.is_file():
        raise ValueError("This QuestWend runtime does not advertise Q8 KV support")
    capabilities = json.loads(manifest.read_text(encoding="utf-8"))
    if cache_type not in capabilities.get("kv_cache_types", []):
        raise ValueError("The selected QuestWend runtime does not support " + cache_type)
    return ["--kv-cache-type", cache_type]


def command(settings, root):
    validate(settings)
    options = settings["runtime_options"]
    return [str((root / settings["runtime_path"]).resolve()),
            "-m", str((root / settings["model_path"]).resolve()),
            "--host", settings["host"], "--port", str(settings["port"]),
            "--n-ctx", str(settings["context_size"]), "--no-mmproj", "--time-slice", "0",
            "--vram-budget", options["vram_budget"], "--experts", "ssd",
            "--ngram", "disk", "--ngram-cache", str(options["ngram_cache_mib"]),
            "--expert-ram-cache", options["expert_ram_cache"],
            "--reasoning", "on"] + cache_arguments(settings, root)


def environment(settings, root):
    result = os.environ.copy()
    runtime = (root / settings["runtime_path"]).resolve().parent
    result.update(settings.get("runtime_environment", {}))
    result["QW_CUDA_BACKEND"] = str(runtime / "ggml-cuda.dll")
    result["OMP_NUM_THREADS"] = str(settings.get("threads", 8))
    result["PATH"] = str(runtime) + ";" + settings["runtime_options"]["cuda_runtime_path"] + ";" + result.get("PATH", "")
    return result


def busy(row):
    """QuestWend has no /slots; conservatively protect any connected consumer."""
    from urllib.parse import urlsplit
    port = urlsplit(row["base_url"]).port
    try:
        return any(connection.status == psutil.CONN_ESTABLISHED and connection.laddr and
                   connection.laddr.port == port for connection in psutil.net_connections(kind="tcp"))
    except psutil.Error as error:
        raise RuntimeError("QuestWend connection state unavailable; refusing unload") from error


def launch(root, config_file, deployment):
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,63}", deployment):
        raise ValueError("QuestWend needs a managed deployment ID")
    settings = json.loads((root / config_file).read_text(encoding="utf-8-sig"))
    args = command(settings, root)
    for asset in (args[0], str(root / settings["model_path"])):
        if not Path(asset).is_file():
            raise ValueError("QuestWend asset is missing: " + asset)
    if settings["host"] != "127.0.0.1":
        raise ValueError("QuestWend must bind loopback")
    minimum = settings.get("min_available_ram_mb", 2048)
    if psutil.virtual_memory().available // 1048576 < minimum:
        raise RuntimeError("Insufficient available RAM")
    state = root / "state/deployments" / deployment
    logs = root / "logs/deployments" / deployment
    state.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    pid_file = state / "model.pid"
    if pid_file.exists() and psutil.pid_exists(int(pid_file.read_text().strip())):
        raise RuntimeError("A recorded deployment process is already running")
    flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0) |
             getattr(subprocess, "DETACHED_PROCESS", 0) |
             getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) |
             getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0))
    with (logs / "model.stdout.log").open("ab") as output, (logs / "model.stderr.log").open("ab") as errors:
        process = subprocess.Popen(args, cwd=root, env=environment(settings, root),
                                   stdin=subprocess.DEVNULL, stdout=output, stderr=errors,
                                   creationflags=flags)
    pid_file.write_text(str(process.pid), encoding="ascii")
    print(json.dumps({"started": True, "pid": process.pid, "runtime_kind": "questwend"}))
