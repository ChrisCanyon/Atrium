"""Reviewed source executed over authenticated SSH for a secondary CPU deployment."""

import json
import re
import socket
import subprocess
import tempfile
from pathlib import Path

import psutil

ROOT = Path.cwd().resolve()
NAME = re.compile(r"[a-z][a-z0-9-]{1,63}\Z")


def checked_profile(name, profile, node_id):
    if not NAME.fullmatch(name) or not isinstance(profile, dict):
        raise ValueError("Invalid remote deployment")
    if (profile.get("node_id") != node_id or profile.get("host") != "127.0.0.1" or
            profile.get("backend", "gpu") not in ("cpu", "gpu") or
            (profile.get("backend") == "cpu" and profile.get("gpu_layers") != 0)):
        raise ValueError("Remote profile identity or backend mismatch")
    for field in ("runtime_path", "model_path"):
        value = profile.get(field)
        if not isinstance(value, str):
            raise ValueError("Missing remote asset")
        asset = (ROOT / value).resolve()
        if not asset.is_relative_to(ROOT) or not asset.is_file():
            raise ValueError("Remote asset unavailable")
    port = profile.get("port")
    if type(port) is not int or not 1024 <= port <= 65535 or port == 8011:
        raise ValueError("Remote CPU service needs its own loopback port")
    return ROOT / "profiles/custom" / (name + ".json")


def instance(name, profile):
    pid_file = ROOT / "state/deployments" / name / "model.pid"
    if not pid_file.is_file():
        return None
    try:
        process = psutil.Process(int(pid_file.read_text(encoding="ascii")))
        if Path(process.exe()).resolve() != (ROOT / profile["runtime_path"]).resolve():
            return None
        args = process.cmdline()
        if str(profile["port"]) not in args or str(profile["model"]) not in args:
            return None
        return {"pid": process.pid, "started": process.create_time()}
    except (OSError, ValueError, psutil.Error):
        return None


def run(action, name, profile, node_id):
    path = checked_profile(name, profile, node_id)
    active = instance(name, profile)
    if action == "status":
        return {"instance": active}
    if action == "start":
        if active:
            return {"instance": active, "already_running": True}
        with socket.socket() as probe:
            probe.settimeout(1)
            if probe.connect_ex(("127.0.0.1", profile["port"])) == 0:
                raise RuntimeError("Remote CPU loopback port is already occupied")
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".deployment.tmp")
        with temp.open("x", encoding="utf-8") as stream:
            json.dump(profile, stream, indent=2)
        temp.replace(path)
        command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File",
                   str(ROOT / "scripts/start-model.ps1"), "-ConfigFile", str(path.relative_to(ROOT)),
                   "-DeploymentId", name]
        # llama-server can inherit pipe handles from Start-Process; file-backed
        # capture lets the launcher return without waiting for the model's exit.
        with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as output:
            result = subprocess.run(command, cwd=ROOT, stdout=output, stderr=output, timeout=120,
                                    creationflags=getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0))
            output.seek(0)
            detail = output.read()
        if result.returncode:
            raise RuntimeError("Remote CPU start failed: " + detail[-400:])
        active = instance(name, profile)
        if not active:
            pid_file = ROOT / "state/deployments" / name / "model.pid"
            raise RuntimeError("Remote CPU process identity was not verified; launcher: " + detail[-500:] +
                               "; deployment PID: " + (pid_file.read_text(encoding="utf-8", errors="replace").strip()
                                                       if pid_file.exists() else "missing"))
        return {"instance": active, "already_running": False}
    if action == "stop":
        if not active:
            raise RuntimeError("Remote CPU process identity was not verified; refusing stop")
        command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File",
                   str(ROOT / "scripts/stop-model.ps1"), "-ConfigFile", str(path.relative_to(ROOT)),
                   "-DeploymentId", name]
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise RuntimeError("Remote CPU stop failed: " + (result.stderr or result.stdout)[-400:])
        return {"stopped": True}
    raise ValueError("Unknown remote deployment action")
