"""Run a configured OpenAI-compatible image server with verified process ownership."""

import json
import re
import socket
import subprocess
from pathlib import Path

import psutil

ROOT = Path.cwd().resolve()
NAME = re.compile(r"[a-z][a-z0-9-]{1,63}\Z")


def checked(name, profile, node_id):
    if not isinstance(name, str) or not NAME.fullmatch(name) or not isinstance(profile, dict):
        raise ValueError("Invalid image deployment")
    if profile.get("node_id") != node_id:
        raise ValueError("Image profile node identity mismatch")
    executable, directory, arguments = profile.get("executable"), profile.get("working_directory"), profile.get("arguments")
    if not isinstance(executable, str) or not Path(executable).is_absolute() or not Path(executable).is_file():
        raise ValueError("Image service executable is unavailable")
    if not isinstance(directory, str) or not Path(directory).is_absolute() or not Path(directory).is_dir():
        raise ValueError("Image service working directory is unavailable")
    if not isinstance(arguments, list) or not arguments or any(not isinstance(arg, str) or not arg for arg in arguments):
        raise ValueError("Image service arguments must be a nonempty list of strings")
    port = profile.get("port")
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Invalid image service port")
    return [str(Path(executable).resolve()), *arguments]


def record_path(name):
    return ROOT / "state/deployments" / name / "image-process.json"


def instance(name, profile):
    try:
        record = json.loads(record_path(name).read_text(encoding="utf-8"))
        process = psutil.Process(record["pid"])
        command = checked(name, profile, profile["node_id"])
        if (abs(process.create_time() - record["started"]) >= 1 or
                Path(process.exe()).resolve() != Path(command[0]).resolve() or
                process.cmdline() != command or
                Path(process.cwd()).resolve() != Path(profile["working_directory"]).resolve()):
            return None
        return {"pid": process.pid, "started": process.create_time()}
    except (OSError, ValueError, KeyError, psutil.Error):
        return None


def run(action, name, profile, node_id):
    command = checked(name, profile, node_id)
    current = instance(name, profile)
    if action == "status":
        return {"instance": current}
    if action == "start":
        if current:
            return {"instance": current, "already_running": True}
        with socket.socket() as probe:
            probe.settimeout(1)
            if probe.connect_ex(("127.0.0.1", profile["port"])) == 0:
                raise RuntimeError("Image service port is occupied by an unverified process")
        log = ROOT / "logs" / ("image-" + name + ".log")
        log.parent.mkdir(parents=True, exist_ok=True)
        flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0) |
                 getattr(subprocess, "DETACHED_PROCESS", 0) |
                 getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) |
                 getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0))
        with log.open("ab") as output:
            process = subprocess.Popen(command, cwd=profile["working_directory"], stdin=subprocess.DEVNULL,
                                       stdout=output, stderr=subprocess.STDOUT, creationflags=flags)
        path = record_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"pid": process.pid, "started": psutil.Process(process.pid).create_time()}),
                        encoding="utf-8")
        current = instance(name, profile)
        if not current:
            raise RuntimeError("Image service process identity could not be verified")
        return {"instance": current, "already_running": False}
    if action == "stop":
        if not current:
            raise RuntimeError("Image service is not a verified managed process; refusing stop")
        process = psutil.Process(current["pid"])
        children = process.children(recursive=True)
        for child in children:
            child.terminate()
        process.terminate()
        _, alive = psutil.wait_procs([*children, process], timeout=10)
        if alive:
            raise RuntimeError("Image service did not stop cleanly")
        record_path(name).unlink(missing_ok=True)
        return {"stopped": True}
    raise ValueError("Unknown image service action")
