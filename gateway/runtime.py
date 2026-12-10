"""Shared llama.cpp lifecycle and authenticated health helpers."""

import json
import subprocess
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def shell_script(name, config):
    log = ROOT / "logs" / ("model-" + name + ".log")
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w", encoding="utf-8") as stream:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "RemoteSigned",
             "-File", str(ROOT / "scripts" / name), "-ConfigFile", config],
            cwd=ROOT, stdout=stream, stderr=stream, timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    if result.returncode:
        raise RuntimeError(name + " failed: " + log.read_text(encoding="utf-8", errors="replace")[-1000:])


def api(config, path, body=None, timeout=600):
    key = (ROOT / "state/model-api-key.txt").read_text(encoding="utf-8-sig").strip()
    request = urllib.request.Request(
        f"http://127.0.0.1:{config['port']}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as response:
        return json.load(response)


def wait_ready(config, seconds=180, monitor=None):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if monitor and monitor.error:
            raise RuntimeError(monitor.error)
        try:
            if api(config, "/health", timeout=2).get("status") == "ok":
                return
        except Exception:
            pass
        time.sleep(1)
    raise TimeoutError("Model load timeout")
