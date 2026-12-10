"""Background benchmark scheduling with gateway-owned node reservations."""

import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gateway import manager, registry, service_ports
from . import benchmark, store

POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="chat-lab")
EVENTS = {}
EVENT_LOCK = threading.RLock()


def running_on(node):
    with EVENT_LOCK:
        return any(active_node == node for _, active_node in EVENTS.values())


def gateway(path, body):
    url = service_ports.url("gateway") + "/internal/control/" + path
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": "Bearer " + manager.key(manager.ADMIN_KEY),
                 "Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=900) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        try:
            message = json.load(error)["error"]["message"]
        except (ValueError, KeyError):
            message = error.reason
        raise RuntimeError(str(message)) from error


def _remote_run(settings, kind, options, checkpoint):
    from cluster_observer import ssh_command, ssh_payload
    from gateway import remote
    source = (Path(__file__).with_name("benchmark.py")).read_text(encoding="utf-8")
    run_id = options["run_id"]
    code = ("__name__='remote_benchmark'\n" + source +
            "\nfrom pathlib import Path\nimport json\n"
            "settings=" + repr(settings) + "\nkind=" + repr(kind) +
            "\noptions=" + repr(options) + "\n"
            f"cancel_file=Path('state/lab-cancel-{run_id}')\n"
            "def emit(value): print('LAB_EVENT:'+json.dumps(value),flush=True)\n"
            "try:\n result=execute(settings,kind,options,emit,cancel_file.exists,Path.cwd())\n"
            "finally:\n cancel_file.unlink(missing_ok=True)\n"
            "print('LAB_DONE:'+json.dumps(result),flush=True)\n")
    process = subprocess.Popen(ssh_command(remote.node()),
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, encoding="utf-8",
                               errors="replace",
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    process.stdin.write(ssh_payload(code))
    process.stdin.close()
    final = None
    for line in process.stdout:
        if line.startswith("LAB_EVENT:"):
            checkpoint(json.loads(line[len("LAB_EVENT:"):]))
        elif line.startswith("LAB_DONE:"):
            final = json.loads(line[len("LAB_DONE:"):])
    error = process.stderr.read()
    if process.wait() or final is None:
        raise RuntimeError("Secondary benchmark failed: " + error[-1600:])
    return final


def _remote_cancel(run_id):
    from cluster_observer import ssh_command, ssh_payload
    from gateway import remote
    code = (f"from pathlib import Path\nPath('state/lab-cancel-{run_id}').touch()\n"
            "print('ok')\n")
    result = subprocess.run(ssh_command(remote.node()), input=ssh_payload(code),
                            capture_output=True, text=True, timeout=20,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode or "ok" not in result.stdout.splitlines():
        raise RuntimeError("Cancellation signal did not reach the secondary machine")


def start(config_id, kind, options):
    if kind not in ("fit", "curve", "full", "parallel"):
        raise ValueError("Unknown benchmark kind")
    config = store.configuration(registry.DATABASE, config_id)
    options = dict(options)
    if kind == "fit" and "max_context" not in options and config["model_sha256"]:
        model = next((row for row in store.list_models(registry.DATABASE)
                      if row["sha256"] == config["model_sha256"] and row["node"] == config["node"]), None)
        if model and model["metadata"].get("advertised_context"):
            options["max_context"] = model["metadata"]["advertised_context"]
    with EVENT_LOCK:
        from . import image_jobs
        if running_on(config["node"]) or image_jobs.running_on(config["node"]):
            raise RuntimeError("A test is already running on this machine")
        run_id = store.create_run(registry.DATABASE, config_id, kind, options)
        options = dict(options, run_id=run_id)
        event = threading.Event()
        EVENTS[run_id] = (event, config["node"])
    POOL.submit(_run, run_id, config, kind, options, event)
    return store.run(registry.DATABASE, run_id)


def _run(run_id, config, kind, options, event):
    node = config["node"]
    result = {"kind": kind, "steps": []}
    reserved = False
    displaced = []
    reservation_seconds = None
    failure = None
    try:
        store.update_run(registry.DATABASE, run_id, state="reserving", result=result)
        reservation_started = time.monotonic()
        acquired = gateway("lab-acquire", {"node": node})
        reservation_seconds = round(time.monotonic() - reservation_started, 2)
        reserved = True
        displaced = acquired.get("unloaded", [])
        if event.is_set():
            raise InterruptedError("Benchmark cancelled before launch")
        store.update_run(registry.DATABASE, run_id, state="running", result=result)

        def checkpoint(value):
            nonlocal result
            result = value
            store.update_run(registry.DATABASE, run_id,
                             state="cancelling" if event.is_set() else "running", result=result)

        if node == "primary":
            result = benchmark.execute(config["settings"], kind, options, checkpoint,
                                       event.is_set, registry.ROOT)
        else:
            if event.is_set():
                _remote_cancel(run_id)
            result = _remote_run(config["settings"], kind, options, checkpoint)
    except InterruptedError as error:
        failure = str(error)
    except BaseException as error:
        failure = "Benchmark cancelled" if event.is_set() else str(error)
    finally:
        if reserved:
            try:
                result["displaced_deployments"] = displaced
                result["reservation_seconds"] = reservation_seconds
                store.update_run(registry.DATABASE, run_id, state="releasing", result=result)
                release_started = time.monotonic()
                released = gateway("lab-release", {"node": node})
                result["release_seconds"] = round(time.monotonic() - release_started, 2)
                result["restored_deployments"] = released.get("restored", [])
                result["left_unloaded_deployments"] = released.get("left_unloaded", displaced)
            except BaseException as error:
                failure = ((failure + "; ") if failure else "") + "Release failed: " + str(error)
        state = ("failed" if failure and "Release failed:" in failure else
                 "cancelled" if event.is_set() else
                 "failed" if failure else "done")
        store.update_run(registry.DATABASE, run_id, state=state, result=result, error=failure)
        if state == "failed":
            print(json.dumps({"event": "benchmark_failed", "run_id": run_id, "kind": kind, "node": node,
                              "error": failure}), file=sys.stderr, flush=True)
        with EVENT_LOCK:
            EVENTS.pop(run_id, None)


def cancel(run_id):
    row = store.run(registry.DATABASE, run_id)
    if row["state"] in ("done", "failed", "cancelled"):
        return row
    with EVENT_LOCK:
        item = EVENTS.get(run_id)
    if item:
        event, node = item
        event.set()
    store.update_run(registry.DATABASE, run_id, state="cancelling")
    if item and node == "secondary" and row["state"] in ("running", "cancelling"):
        _remote_cancel(run_id)
    return store.run(registry.DATABASE, run_id)
