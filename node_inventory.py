import csv
import ctypes
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import psutil
except ImportError:
    psutil = None

SCHEMA_VERSION = 1
GPU_CMD = [
    "nvidia-smi",
    "--query-gpu=name,uuid,memory.total,memory.used,utilization.gpu",
    "--format=csv,noheader,nounits",
]
GPU_TIMEOUT_S = 5
MiB = 1024 * 1024


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: Path, errors: List[str], key: str) -> Dict[str, Any]:
    if not path.is_file():
        errors.append(f"{key}:missing")
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        errors.append(f"{key}:invalid")
        return {}


def _quant_from_filename(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    match = re.search(r"(?i)([qf]\d+(?:[_-][a-z0-9]+)*)", name)
    return match.group(1).lower() if match else None


def _quantization(weight_file: Optional[str]) -> Optional[str]:
    if not weight_file:
        return None
    lowered = weight_file.lower()
    if lowered.endswith(".alias") or not lowered.endswith(".gguf"):
        return None
    return _quant_from_filename(weight_file)


def _windows_ram() -> Optional[Tuple[int, int]]:
    if sys.platform != "win32":
        return None

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        return None
    return int(stat.ullTotalPhys), int(stat.ullAvailPhys)


def _cpu(errors: List[str]) -> Dict[str, Any]:
    logical = physical = util = None
    if psutil is not None:
        try:
            logical = psutil.cpu_count()
        except Exception:
            logical = None
        try:
            physical = psutil.cpu_count(logical=False)
        except Exception:
            physical = None
        try:
            util = psutil.cpu_percent(interval=0.1)
        except Exception:
            util = None
    if logical is None:
        logical = os.cpu_count()
    if util is not None:
        try:
            util = float(util)
        except Exception:
            util = None
        if util is not None and (not math.isfinite(util) or util < 0 or util > 100):
            util = None
            errors.append("cpu:invalid")
    return {"logical": logical, "physical": physical, "utilization_percent": util}


def _ram(errors: List[str]) -> Dict[str, Any]:
    total = available = None
    if psutil is not None:
        try:
            vm = psutil.virtual_memory()
            total = int(vm.total)
            available = int(vm.available)
        except Exception:
            total = available = None
    if total is None:
        try:
            mem = _windows_ram()
            if mem:
                total, available = mem
        except Exception:
            pass
    if total is None or available is None or total <= 0 or available < 0 or available > total:
        errors.append("ram:invalid")
        return {"total_bytes": None, "available_bytes": None}
    return {"total_bytes": total, "available_bytes": available}


def _unavailable_gpu() -> Dict[str, Any]:
    return {
        "available": False,
        "name": None,
        "uuid": None,
        "memory_total_bytes": None,
        "memory_used_bytes": None,
        "utilization_percent": None,
    }


def _int_or_none(value: str) -> Optional[int]:
    try:
        return int(value.strip())
    except Exception:
        return None


def _parse_gpu_row(row: List[str], errors: List[str]) -> Dict[str, Any]:
    if len(row) < 5:
        errors.append("gpu:malformed-row")
        return _unavailable_gpu()

    name, uuid, total_s, used_s, util_s = [x.strip() for x in row[:5]]
    name = name if name and name.upper() != "N/A" else None
    uuid = uuid if uuid and uuid.upper() != "N/A" else None
    total = _int_or_none(total_s)
    used = _int_or_none(used_s)
    util = _int_or_none(util_s)
    invalid = False

    if total is not None and total < 0:
        total = None
        invalid = True
    if used is not None and used < 0:
        used = None
        invalid = True
    if total is not None and used is not None and used > total:
        used = None
        invalid = True
    if util is not None and (util < 0 or util > 100):
        util = None
        invalid = True
    if invalid:
        errors.append("gpu:invalid-values")

    available = bool(name or uuid or total is not None or used is not None or util is not None)
    return {
        "available": available,
        "name": name,
        "uuid": uuid,
        "memory_total_bytes": total * MiB if total is not None else None,
        "memory_used_bytes": used * MiB if used is not None else None,
        "utilization_percent": util,
    }


def _gpus(errors: List[str]) -> List[Dict[str, Any]]:
    try:
        proc = subprocess.run(GPU_CMD, capture_output=True, text=True, timeout=GPU_TIMEOUT_S)
    except FileNotFoundError:
        errors.append("gpu:not-found")
        return [_unavailable_gpu()]
    except subprocess.TimeoutExpired:
        errors.append("gpu:timeout")
        return [_unavailable_gpu()]
    except Exception:
        errors.append("gpu:failed")
        return [_unavailable_gpu()]

    if proc.returncode != 0:
        errors.append("gpu:nonzero")
        return [_unavailable_gpu()]

    rows = [row for row in csv.reader(io.StringIO(proc.stdout)) if row and any(cell.strip() for cell in row)]
    if not rows:
        errors.append("gpu:empty")
        return [_unavailable_gpu()]
    return [_parse_gpu_row(row, errors) for row in rows]


def _models(root: Path, errors: List[str]) -> List[Dict[str, Any]]:
    models: List[Dict[str, Any]] = []
    models_dir = root / "models"
    try:
        for path in sorted(models_dir.glob("*.gguf")):
            try:
                st = path.stat()
                models.append(
                    {
                        "filename": path.name,
                        "size_bytes": int(st.st_size),
                        "modified_utc": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
                    }
                )
            except Exception:
                errors.append(f"model:{path.name}:stat")
    except Exception:
        errors.append("models:read")
    return models


def _read_pid(path: Path, errors: List[str]) -> Tuple[Optional[int], str]:
    if not path.is_file():
        return None, "absent"
    try:
        pid = int(path.read_text(encoding="utf-8-sig").strip())
        if pid <= 0:
            raise ValueError
        return pid, "ok"
    except Exception:
        errors.append("pid:malformed")
        return None, "malformed"


def _process_status(root: Path, pid_path: Path, errors: List[str], runtime_path: str = "runtime/llama-server.exe") -> Dict[str, Any]:
    pid, pid_state = _read_pid(pid_path, errors)
    if pid_state == "absent":
        return {"process_alive": False, "process_rss_bytes": None, "process_status": "stopped"}
    if pid_state == "malformed":
        return {"process_alive": None, "process_rss_bytes": None, "process_status": "unknown"}
    if psutil is None:
        return {"process_alive": None, "process_rss_bytes": None, "process_status": "unknown"}

    try:
        process = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return {"process_alive": False, "process_rss_bytes": None, "process_status": "stopped"}
    except psutil.AccessDenied:
        errors.append("process:access-denied")
        return {"process_alive": None, "process_rss_bytes": None, "process_status": "unknown"}
    except Exception:
        errors.append("process:unknown")
        return {"process_alive": None, "process_rss_bytes": None, "process_status": "unknown"}

    rss = None
    status = "running_unverified"
    try:
        rss = int(process.memory_info().rss)
    except psutil.AccessDenied:
        errors.append("process:access-denied")
        rss = None
        status = "unknown"
    except Exception:
        rss = None

    if status != "unknown":
        try:
            exe = Path(process.exe()).resolve()
            expected = (root / runtime_path).resolve()
            if not expected.is_relative_to(root.resolve()):
                raise ValueError("runtime outside workspace")
            if exe == expected:
                status = "running_verified"
        except psutil.AccessDenied:
            errors.append("process:access-denied")
            status = "unknown"
        except Exception:
            status = "running_unverified"

    verified = status == "running_verified"
    return {"process_alive": True if verified else None, "process_rss_bytes": rss if verified else None, "process_status": status}


def _deployment(root: Path, backend: str, cfg: Dict[str, Any], pid_path: Path, errors: List[str], node_id: Optional[str]) -> Dict[str, Any]:
    model_path = cfg.get("model_path")
    weight_file = Path(model_path).name if model_path else None
    agent_id = cfg.get("agent_id")
    deployment_id = cfg.get("deployment_id")
    if not deployment_id or deployment_id in (agent_id, node_id):
        deployment_id = f"{node_id or 'unknown'}:{backend}-llama"

    process = _process_status(root, pid_path, errors, cfg.get("runtime_path", "runtime/llama-server.exe"))
    alive = process["process_alive"]

    if not weight_file:
        state = "not_configured"
    elif alive is True:
        state = "running_verified" if process["process_status"] == "running_verified" else "running_unverified"
    elif alive is False:
        state = "stopped"
    else:
        state = "process_unknown"

    return {
        "deployment_id": deployment_id,
        "node_id": node_id,
        "weight_file": weight_file,
        "quantization": _quantization(weight_file),
        "context": cfg.get("context_size"),
        "thread_budget": cfg.get("threads") or cfg.get("thread_budget") or cfg.get("n_threads"),
        "backend": cfg.get("backend") or backend,
        "process_alive": alive,
        "process_running": alive,
        "process_rss_bytes": process["process_rss_bytes"],
        "process_status": process["process_status"],
        "inference_healthy": None,
        "state": state,
        "config_file": cfg.get("_config_file"),
        "pid_file": str(pid_path.relative_to(root)).replace("\\", "/"),
        "log_file": cfg.get("_log_file"),
    }


def collect_inventory(root: Path, config_file: str = "config.json") -> Dict[str, Any]:
    root = Path(root)
    errors: List[str] = []
    config = _read_json(root / config_file, errors, "config")
    node_id = config.get("node_id")
    if not node_id:
        errors.append("node_id:missing")

    deployments = [
        _deployment(root, "gpu", config, root / "state" / "model.pid", errors, node_id),
    ]
    from gateway.registry import load as load_routes
    routes = load_routes()["deployments"]
    for profile_path in sorted((root / "profiles/custom").glob("*.json")):
        try:
            profile = _read_json(profile_path, errors, "profile")
            deployment_name = profile_path.stem
            for name, route in routes.items():
                if route.get("manager") != "local" or str(route.get("profile", "")).replace("\\", "/") != "profiles/custom/" + deployment_name + ".json":
                    continue
                profile = dict(profile, deployment_id=name, _config_file=str(profile_path.relative_to(root)).replace("\\", "/"),
                               _log_file="logs/deployments/" + name + "/model.stderr.log")
                deployments.append(_deployment(root, "gpu", profile, root / "state/deployments" / name / "model.pid", errors, node_id))
        except (OSError, ValueError, TypeError):
            errors.append("local_deployment:invalid")

    return {
        "schema_version": SCHEMA_VERSION,
        "observed_at": _utcnow(),
        "node_id": node_id,
        "cpu": _cpu(errors),
        "ram": _ram(errors),
        "gpus": _gpus(errors),
        "installed_models": _models(root, errors),
        "deployments": deployments,
        "errors": errors,
    }


def _write_atomic(root: Path, inventory: Dict[str, Any]) -> None:
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    target = logs / "node-inventory.json"
    fd, tmp = tempfile.mkstemp(dir=str(logs), prefix=".node-inventory-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(inventory, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, target)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def main() -> None:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent
    inventory = collect_inventory(root, sys.argv[2] if len(sys.argv)>2 else "config.json")
    try:
        _write_atomic(root, inventory)
    except Exception:
        sys.exit(1)

    cpu = inventory["cpu"]
    ram = inventory["ram"]
    print(
        "node={node_id} cpu_logical={logical} cpu_physical={physical} "
        "ram_total={ram_total} ram_available={ram_available} gpus={gpus} "
        "models={models} deployments={deployments} errors={errors}".format(
            node_id=inventory["node_id"],
            logical=cpu["logical"],
            physical=cpu["physical"],
            ram_total=ram["total_bytes"],
            ram_available=ram["available_bytes"],
            gpus=len(inventory["gpus"]),
            models=len(inventory["installed_models"]),
            deployments=len(inventory["deployments"]),
            errors=len(inventory["errors"]),
        )
    )


if __name__ == "__main__":
    main()
