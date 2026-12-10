"""Apply generated OpenChamber configuration after active sessions become idle."""

import base64
import json
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path
import psutil

from . import openchamber_config, registry


PENDING = registry.ROOT / "state/openchamber-reload-pending.txt"
ERROR = registry.ROOT / "state/openchamber-reload-error.txt"
SCRIPT = registry.ROOT / "scripts/start-openchamber.ps1"
_LOCK = threading.Lock()
_THREAD = None


def _installed_lab():
    if not openchamber_config.INSTALLED_PATH.is_file():
        return None
    config = Path(openchamber_config.INSTALLED_PATH.read_text(encoding="utf-8-sig").strip())
    if config.name != "opencode.json" or not config.is_file():
        raise ValueError("Recorded OpenChamber config path is invalid")
    return config.parent


def _active_sessions(lab):
    """Return None when state cannot be verified, otherwise whether work is running."""
    password_file = lab / ".openchamber/opencode-password.txt"
    if not password_file.is_file():
        return None
    password = password_file.read_text(encoding="utf-8").strip()
    if not password:
        return None
    credential = base64.b64encode(("opencode:" + password).encode()).decode("ascii")
    request = urllib.request.Request("http://127.0.0.1:4097/api/session/active",
                                     headers={"Authorization": "Basic " + credential})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=5) as response:
            states = json.load(response).get("data")
        if not isinstance(states, dict):
            return None
        return any(not isinstance(state, dict) or state.get("type") != "idle"
                   for state in states.values())
    except (OSError, ValueError, KeyError):
        return None


def _running(lab):
    pid_file = lab / "openchamber-server.pid"
    if not pid_file.is_file():
        return False
    try:
        process = psutil.Process(int(pid_file.read_text(encoding="ascii").strip()))
        return process.is_running() and "openchamber" in " ".join(process.cmdline()).lower()
    except (OSError, ValueError, psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def _restart(lab):
    # The managed OpenChamber child can inherit pipe handles. File-backed
    # capture returns when the launcher exits, without waiting for the service.
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as output, \
         tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as errors:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File",
             str(SCRIPT), "-Restart", "-LabPath", str(lab)],
            cwd=registry.ROOT, stdout=output, stderr=errors, timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        output.seek(0)
        errors.seek(0)
        message = errors.read().strip() or output.read().strip()
    if result.returncode:
        raise RuntimeError((message or "OpenChamber restart failed")[-500:])


def apply_pending():
    """Attempt one refresh; return why it remains queued, or applied."""
    if not PENDING.is_file():
        return "none"
    ticket = PENDING.read_text(encoding="ascii").strip()
    lab = _installed_lab()
    if lab is None or not _running(lab):
        # The next normal launch always regenerates the config from routes.
        if PENDING.is_file() and PENDING.read_text(encoding="ascii").strip() == ticket:
            PENDING.unlink(missing_ok=True)
        return "next-start"
    if _active_sessions(lab) is not False:
        return "waiting-for-idle"
    # A session can start while the first check runs. Recheck immediately before restart.
    if _active_sessions(lab) is not False:
        return "waiting-for-idle"
    _restart(lab)
    ERROR.unlink(missing_ok=True)
    if PENDING.is_file() and PENDING.read_text(encoding="ascii").strip() == ticket:
        PENDING.unlink(missing_ok=True)
    return "restarted"


def _worker():
    delay = 0
    while True:
        with _LOCK:
            if not PENDING.is_file():
                global _THREAD
                _THREAD = None
                return
        if delay:
            time.sleep(delay)
        try:
            result = apply_pending()
            delay = 10 if result == "waiting-for-idle" else 0
        except Exception as error:
            ERROR.write_text(str(error)[-500:], encoding="utf-8")
            delay = 60


def resume_pending():
    global _THREAD
    with _LOCK:
        if PENDING.is_file() and (_THREAD is None or not _THREAD.is_alive()):
            _THREAD = threading.Thread(target=_worker, name="openchamber-reload", daemon=True)
            _THREAD.start()


def schedule():
    """Queue a restart that survives a gateway restart and waits for idle sessions."""
    PENDING.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        temporary = PENDING.with_name(PENDING.name + "." + uuid.uuid4().hex + ".tmp")
        temporary.write_text(uuid.uuid4().hex, encoding="ascii")
        temporary.replace(PENDING)
        ERROR.unlink(missing_ok=True)
    resume_pending()
    return {"pending": True}


def status():
    return {"pending": PENDING.is_file(), "error": ERROR.read_text(encoding="utf-8") if ERROR.is_file() else None}
