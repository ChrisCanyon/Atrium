"""Offline installation checks. Never load weights, switch aliases or start a server."""
import json
import os
import subprocess
from pathlib import Path

from . import nodes, runtime_adapters


def check(settings, root):
    root = Path(root).resolve()
    runtime_adapters.validate_profile(settings, root)
    role = nodes.role_for_id(settings["node_id"], root)
    if role != "primary":
        raise ValueError("Run the installation check on the model's own node")
    checks = []
    for field in ("runtime_path", "model_path", "mmproj_path"):
        if settings.get(field):
            path = root / settings[field]
            checks.append({"check": field, "ok": path.is_file()})
    runtime = root / settings["runtime_path"]
    manifest = runtime.with_name("capabilities.json")
    if manifest.is_file():
        capabilities = json.loads(manifest.read_text(encoding="utf-8"))
        if capabilities.get("production_core", {}).get("upstream_chat_required"):
            checks.append({"check": "upstream_chat_helper", "ok": runtime.with_name("atrium-llama-chat.exe").is_file()})
    if all(row["ok"] for row in checks):
        environment = os.environ.copy()
        windows = Path(environment.get("SystemRoot", "C:/Windows"))
        # Intentionally exclude development PATH and Python module search paths.
        environment["PATH"] = os.pathsep.join(map(str, (runtime.parent, windows / "System32", windows)))
        environment.pop("PYTHONPATH", None)
        environment.pop("PYTHONHOME", None)
        try:
            result = subprocess.run([str(runtime), "--help"], cwd=runtime.parent, env=environment,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            checks.append({"check": "standalone_startup", "ok": result.returncode == 0,
                           "exit_code": result.returncode})
        except (OSError, subprocess.TimeoutExpired) as error:
            checks.append({"check": "standalone_startup", "ok": False, "error": type(error).__name__})
    return {"ok": all(row["ok"] for row in checks), "runtime": runtime_adapters.for_settings(settings).name,
            "node_id": settings["node_id"], "checks": checks,
            "qualification": "installation only; no model load, memory-fit or inference-quality validation"}
