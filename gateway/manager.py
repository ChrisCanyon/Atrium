"""Guarded lifecycle and placement for local inference deployments."""

import json
import logging
import copy
import secrets
import subprocess
import tempfile
import time
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from . import registry, admission, runtime_adapters, deployment_adapters, nodes, activations, load_times
from . import request_lifecycle, request_queue

ROOT = registry.ROOT
STATE = ROOT / "state"
OWNER_FILE = STATE / "gateway-owned.json"
CLIENT_KEY = STATE / "gateway-client-key.txt"
ADMIN_KEY = STATE / "gateway-admin-key.txt"
LOCK = threading.RLock()
GROUP_LOCKS = {}
NODE_LOCKS = {}
ACTIVE = {}
TESTING_NODES = set()
TEST_THREAD = threading.local()
LAB_RESTORES = {}
ACTIVATION_THREAD = threading.local()


def key(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        try:
            with path.open("x", encoding="ascii") as stream:
                stream.write(secrets.token_hex(32))
        except FileExistsError:
            pass
    return path.read_text(encoding="ascii").strip()


def _owned():
    try:
        return json.loads(OWNER_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def owned_deployments():
    """Deployment candidates launched by the gateway; callers verify live health."""
    return set(_owned())


def _set_owned(name, value):
    with LOCK:
        data = _owned()
        if value:
            data[name] = value
        else:
            data.pop(name, None)
        OWNER_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp = OWNER_FILE.with_suffix(".tmp")
        temp.write_text(json.dumps(data), encoding="utf-8")
        temp.replace(OWNER_FILE)


def _adapter_context():
    return deployment_adapters.Context(ROOT, _script, _launch_profile, _secondary_bridge, _owned,
                                       ready, ensure, _owner_name, _set_owned)


def _instance(row):
    return deployment_adapters.for_row(row).instance(row["deployment_id"], row, _adapter_context())


def _is_owned(name, row):
    recorded = _owned().get(name)
    if not isinstance(recorded, dict):
        return False
    try:
        return recorded == _instance(dict(row, deployment_id=name))
    except (OSError, ValueError, RuntimeError):
        return False


def _owner_name(name, row):
    data = registry.load()
    return next((candidate for candidate, other in data["deployments"].items()
                 if other["resource_group"] == row["resource_group"] and
                 other["model"] == row["model"] and other["base_url"] == row["base_url"] and
                 _is_owned(candidate, other)), None)


def _group(name):
    with LOCK:
        return GROUP_LOCKS.setdefault(name, threading.RLock())


def _node(name):
    with LOCK:
        return NODE_LOCKS.setdefault(name, threading.RLock())


def _backend_key(row):
    path = (ROOT / row["key_file"]).resolve()
    if not path.is_relative_to(STATE.resolve()):
        raise RuntimeError("Invalid backend key path")
    return path.read_text(encoding="utf-8").strip()


def request(row, path, payload=None, timeout=4):
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {"Authorization": "Bearer " + _backend_key(row)}
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(row["base_url"] + path, data=body, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as response:
        return json.load(response)


def _local_endpoint_closed(row):
    """Skip HTTP probes when a loopback endpoint has no TCP listener."""
    address = urlsplit(row["base_url"])
    if address.hostname not in ("127.0.0.1", "::1", "localhost") or address.port is None:
        return False
    try:
        import psutil
        return not any(connection.status == psutil.CONN_LISTEN and connection.laddr and
                       connection.laddr.port == address.port
                       for connection in psutil.net_connections(kind="tcp"))
    except (OSError, ValueError, psutil.Error):
        # An unavailable listener inventory must not hide a healthy worker.
        return False


def _backend_io():
    return runtime_adapters.BackendIO(ROOT, request, _local_endpoint_closed, _model_ids)


def _model_ids(row):
    return runtime_adapters.for_row(row, ROOT).model_ids(row, _backend_io())


def ready(row):
    try:
        return runtime_adapters.for_row(row, ROOT).ready(row, _backend_io())
    except (OSError, ValueError, KeyError, urllib.error.URLError):
        return False


def _status_probe(row):
    if registry.kind(row) != "chat":
        return ready(row)
    try:
        return _model_ids(row)
    except (OSError, ValueError, KeyError, urllib.error.URLError):
        return set()


def _busy(row):
    try:
        return runtime_adapters.for_row(row, ROOT).busy(row, _backend_io())
    except (OSError, ValueError, KeyError, urllib.error.URLError) as error:
        raise RuntimeError("Worker activity state unavailable; refusing unload") from error


def _run(*args, timeout=800):
    # PowerShell's Start-Process can keep inherited pipe handles open for the
    # lifetime of llama-server. File-backed capture waits only for the helper.
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as output, \
         tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as errors:
        result = subprocess.run(args, cwd=ROOT, stdout=output, stderr=errors,
                                timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        output.seek(0)
        errors.seek(0)
        stdout, stderr = output.read(), errors.read()
    if result.returncode:
        raise RuntimeError((stderr.strip() or stdout.strip() or "Worker command failed")[-500:])
    return stdout.strip()


def _script(name, *args):
    return _run("powershell.exe", "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File",
                str(ROOT / "scripts" / name), *args)


def _secondary_bridge(command, *args):
    import sys
    output = _run(sys.executable, str(ROOT / "scripts/opencode-worker.py"), command, *args)
    return json.loads(output.splitlines()[-1])


def _node_reserved(row):
    if row["node"] != "primary":
        return False
    from .registry import ROOT
    return (ROOT / "state/local-agent-sessions" / ("node-" + nodes.identity(row["node"], ROOT) + ".lease")).exists()


def _conflicting_worker_running(name, row):
    if ready(row):
        return True
    adapter = deployment_adapters.for_row(row)
    if not adapter.probe_unready:
        return False
    instance = adapter.instance(name, row, _adapter_context())
    if not instance:
        return False
    if _owned().get(name) != instance:
        raise RuntimeError("Conflicting service is not gateway-owned")
    adapter.connect(name, row)
    if not ready(row):
        raise RuntimeError("Conflicting service is running but its endpoint is unavailable")
    return True


def _unload(name, row, explicit=False):
    if row["manager"] == "external":
        raise RuntimeError("This service is managed outside the gateway")
    if not ready(row):
        recorded = _owned().get(name)
        if recorded:
            adapter = deployment_adapters.for_row(row)
            observed = adapter.instance(name, row, _adapter_context())
            if observed:
                if observed != recorded or ACTIVE.get(name, 0) or _node_reserved(row):
                    raise RuntimeError("Worker is busy or not gateway-owned; refusing unload")
                if _busy(row):
                    raise RuntimeError("Worker is busy; refusing unload")
                deployment_adapters.stop_owned(name, row, _adapter_context(), recorded)
                _set_owned(name, False)
                return {"unloaded": True, "deployment": name}
        _set_owned(name, False)
        return {"unloaded": False}
    group = row["resource_group"]
    related = [item for item, candidate in registry.load()["deployments"].items()
               if candidate["resource_group"] == group]
    if any(ACTIVE.get(item, 0) for item in related) or _busy(row) or _node_reserved(row):
        raise RuntimeError("Worker is busy or reserved; refusing unload")
    owner_name = _owner_name(name, row)
    if not owner_name:
        raise RuntimeError("Worker was not loaded by the gateway; refusing unload")
    expected = _owned().get(owner_name)
    deployment_adapters.stop_owned(owner_name, row, _adapter_context(), expected)
    _set_owned(owner_name, False)
    return {"unloaded": True, "deployment": name}


def unload(name, data=None):
    data = data or registry.load()
    row = data["deployments"][name]
    with _group(row["resource_group"]):
        return _unload(name, row, explicit=True)


def lease_secondary(alias, owner):
    """Give a visible OpenCode session a bridge lease resolved from the live alias."""
    if not isinstance(alias, str) or not isinstance(owner, str) or not owner.startswith("ses_") or len(owner) > 128:
        raise ValueError("Invalid alias or OpenCode session owner")
    data = registry.load()
    if alias not in data["aliases"]:
        raise ValueError("Unknown alias")
    name = data["aliases"][alias]["deployment"]
    row = data["deployments"][name]
    claim = getattr(deployment_adapters.for_row(row), "claim_session", None)
    if claim is None:
        raise ValueError("Alias does not use a managed secondary worker")
    with _group(row["resource_group"]):
        if any(ACTIVE.get(item, 0) for item, candidate in data["deployments"].items()
               if candidate["resource_group"] == row["resource_group"]):
            raise RuntimeError("Worker has active gateway requests")
        return claim(alias, owner, name, row, _adapter_context())


def _launch_profile(name, row):
    return deployment_adapters.write_launch_profile(name, row, ROOT, registry.DATABASE)


def ensure(name, data=None):
    if not getattr(ACTIVATION_THREAD, "active", False) and recover_activation(name):
        data = None
    data = data or registry.load()
    row = data["deployments"][name]
    if row["manager"] == "external":
        if ready(row):
            return {"ready": True, "deployment": name, "already_loaded": True}
        raise RuntimeError("External service is unavailable; start it at its configured endpoint")
    with LOCK:
        if row["node"] in TESTING_NODES and not getattr(TEST_THREAD, "active", False):
            raise RuntimeError("Machine is running an isolated profile test")
    if ready(row):
        return {"ready": True, "deployment": name, "already_loaded": True}
    with request_lifecycle.hold(_group(row["resource_group"]), "model resource group"), \
         request_lifecycle.hold(_node(row["node"]), "node lifecycle"):
        if ready(row):
            return {"ready": True, "deployment": name, "already_loaded": True}
        # Validate coexistence before eviction; measure headroom after freeing
        # the idle same-group worker's memory.
        admission.check(name, data, ready, check_headroom=False)
        for other_name, other in data["deployments"].items():
            if other_name == name or other["resource_group"] != row["resource_group"]:
                continue
            if _conflicting_worker_running(other_name, other):
                if deployment_adapters.for_row(row).can_switch_unowned and not _owner_name(other_name, other):
                    # The reviewed secondary bridge can switch an idle, unreserved
                    # external worker. It owns the remote reservation checks.
                    if _busy(other) or any(ACTIVE.get(item, 0) for item, candidate in data["deployments"].items()
                                           if candidate["resource_group"] == row["resource_group"]):
                        raise RuntimeError("Secondary worker is busy; refusing switch")
                else:
                    _unload(other_name, other)
        if _node_reserved(row):
            raise RuntimeError("Primary worker is reserved")
        admission.check(name, data, ready)
        admission.check_gpu(row)
        adapter = deployment_adapters.for_row(row)
        context = _adapter_context()
        started = time.monotonic()
        receipt = adapter.start(name, row, context)
        # Persist ownership before readiness: a gateway restart can recognize a
        # still-loading process instead of launching a duplicate.
        try:
            _set_owned(name, receipt.instance)
            for _ in range(120):
                request_lifecycle.check_cancelled()
                if ready(row):
                    try:
                        load_times.record(name, row, time.monotonic() - started)
                    except Exception:
                        logging.exception("Could not record deployment load time for %s", name)
                    return {"ready": True, "deployment": name, "already_loaded": False}
                time.sleep(1)
            raise RuntimeError("Worker started but model identity was not verified")
        except Exception as error:
            if receipt.created:
                try:
                    deployment_adapters.stop_owned(name, row, context, receipt.instance)
                    _set_owned(name, False)
                except Exception as cleanup_error:
                    raise RuntimeError(str(error) + "; cleanup failed: " + str(cleanup_error)) from error
            raise


def begin(name):
    with LOCK:
        ACTIVE[name] = ACTIVE.get(name, 0) + 1


def end(name):
    with LOCK:
        ACTIVE[name] = max(0, ACTIVE.get(name, 0) - 1)


def lab_acquire(node):
    """Reserve one node for a standalone benchmark and unload its idle workers."""
    if node not in ("primary", "secondary"):
        raise ValueError("Unknown node")
    data = registry.load()
    with _node(node), LOCK:
        if node in TESTING_NODES or node in LAB_RESTORES:
            raise RuntimeError("Node already has an isolated test")
        endpoints = {}
        for name, row in data["deployments"].items():
            if row["node"] == node and ready(row):
                endpoints.setdefault((registry.kind(row), row["base_url"]), (name, row))
        rows = list(endpoints.values())
        if any(ACTIVE.get(name, 0) or _busy(row) or not _owner_name(name, row)
               or _node_reserved(row) for name, row in rows):
            raise RuntimeError("Node has busy, reserved or unowned work")
        TESTING_NODES.add(node)
        stopped = []
        try:
            for name, row in rows:
                _unload(name, row)
                stopped.append(name)
            LAB_RESTORES[node] = stopped
            return {"node": node, "unloaded": stopped}
        except BaseException:
            TESTING_NODES.discard(node)
            raise


def lab_release(node):
    """Release a test reservation, leaving displaced models unloaded."""
    with _node(node), LOCK:
        if node not in LAB_RESTORES:
            raise RuntimeError("No recorded benchmark reservation for node")
        names = LAB_RESTORES.pop(node)
        TESTING_NODES.discard(node)
        return {"restored": [], "left_unloaded": names}


def select_alias(alias, data=None, reserve=False, *, node=None):
    """Load an eligible replica and optionally hold it for a gateway request."""
    data = data or registry.load()
    if alias not in data["aliases"]:
        raise ValueError("Unknown alias")
    names = registry.candidates(data["aliases"][alias])
    if node is not None:
        names = [name for name in names if data["deployments"][name]["node"] == node]
        if not names:
            raise ValueError("Alias is not configured on the selected node")
    available = []
    failures = []
    for name in names:
        request_lifecycle.check_cancelled()
        row = data["deployments"][name]
        try:
            loaded = ready(row)
            if not loaded:
                admission.check(name, data, ready, check_headroom=False)
                if row["manager"] == "service-process":
                    from . import image_process
                    image_process.action("status", name, row)
                conflicts = [other_name for other_name, other in data["deployments"].items()
                             if other_name != name and other["resource_group"] == row["resource_group"] and ready(other)]
                for other_name in conflicts:
                    other = data["deployments"][other_name]
                    if ((not reserve and (ACTIVE.get(other_name, 0) or _busy(other))) or
                            not _owner_name(other_name, other)):
                        raise RuntimeError("Resource group has a busy or unowned deployment")
            else:
                conflicts = []
            free = admission.available_mb(row["node"])
            available.append((name, loaded, len(conflicts), free, row.get("latency_ms")))
        except (OSError, ValueError, RuntimeError) as error:
            failures.append(f"{name}: {error}")
    if not available:
        raise RuntimeError("No eligible deployment for " + alias + "; " + "; ".join(failures))
    loaded = [item for item in available if item[1]]
    pool = loaded or available
    fastest = min((item[4] for item in pool if item[4]), default=None)
    if fastest and any(item[4] and item[4] >= fastest * 2 for item in pool):
        ordered = sorted(pool, key=lambda item: (item[2], item[4] or float("inf"), -item[3]))
    else:
        ordered = sorted(pool, key=lambda item: (item[2], -item[3]))
    if loaded:
        ordered += [item for item in available if item not in loaded]
    resource_error = None
    for name, *_ in ordered:
        row = data["deployments"][name]
        try:
            if reserve:
                return _reserve_queued(name, row, data)
            with request_lifecycle.hold(_group(row["resource_group"]), "model resource group"):
                ensure(name, data)
                request_lifecycle.check_cancelled()
            return name
        except request_lifecycle.ClientDisconnected:
            raise
        except (OSError, ValueError, RuntimeError) as error:
            if isinstance(error, request_lifecycle.ResourceWaitTimeout):
                resource_error = error
            failures.append(f"{name}: {error}")
    if resource_error:
        raise type(resource_error)("No deployment could load for " + alias + "; " + "; ".join(failures), code=resource_error.code)
    raise RuntimeError("No deployment could load for " + alias + "; " + "; ".join(failures))


def _reserve_queued(name, row, data):
    """Wait without a deadline; rotate clients after each successful admission."""
    adapter = runtime_adapters.for_row(row, ROOT)
    capacity = adapter.capacity(row, ROOT) if hasattr(adapter, 'capacity') else None
    ticket = request_queue.Ticket(row['resource_group'], request_lifecycle.client_identity())
    next_probe = 0
    request_lifecycle.set_phase('queued')
    try:
        while True:
            request_lifecycle.check_cancelled()
            if ticket.ready() and time.monotonic() >= next_probe:
                with request_lifecycle.hold(_group(row['resource_group']), 'model resource group'):
                    with LOCK:
                        full = capacity and sum(ACTIVE.get(other, 0) for other, candidate in data['deployments'].items()
                                                if candidate['base_url'] == row['base_url']) >= capacity
                        conflicts = [other for other, candidate in data['deployments'].items()
                                     if candidate['resource_group'] == row['resource_group'] and
                                     candidate['base_url'] != row['base_url']]
                        busy = any(ACTIVE.get(other, 0) for other in conflicts)
                    if full or busy:
                        request_lifecycle.set_phase('waiting_for_slot' if full else 'waiting_for_resources')
                    elif any(ready(data['deployments'][other]) and _busy(data['deployments'][other])
                             for other in conflicts):
                        request_lifecycle.set_phase('waiting_for_resources')
                        next_probe = time.monotonic() + .5
                    else:
                        request_lifecycle.set_phase('loading_model')
                        ensure(name, data)
                        request_lifecycle.check_cancelled()
                        begin(name)
                        ticket.close(admitted=True)
                        return name
            ticket.wait()
    finally:
        ticket.close()


def unload_alias(alias, data=None, *, node=None):
    data = data or registry.load()
    if alias not in data["aliases"]:
        raise ValueError("Unknown alias")
    names = registry.candidates(data["aliases"][alias])
    if node is not None:
        names = [name for name in names if data["deployments"][name]["node"] == node]
        if not names:
            raise ValueError("Alias is not configured on the selected node")
    stopped = []
    for name in names:
        row = data["deployments"][name]
        if ready(row) or _is_owned(name, row):
            result = unload(name, data)
            if result.get("unloaded"):
                stopped.append(name)
    return {"unloaded": bool(stopped), "deployments": stopped}


def status():
    data = registry.load()
    result = registry.public(data)
    deployments = data["deployments"]
    # Several aliases can share one model server. Probe each endpoint once, and
    # check independent endpoints concurrently so a stopped worker costs one
    # timeout rather than one timeout per deployment.
    with ThreadPoolExecutor(max_workers=max(1, min(len(deployments), 8))) as pool:
        probes = {}
        for row in deployments.values():
            endpoint = (registry.kind(row), row["base_url"], row.get("key_file"))
            if endpoint not in probes:
                probes[endpoint] = pool.submit(_status_probe, row)
        for name, row in deployments.items():
            endpoint = (registry.kind(row), row["base_url"], row.get("key_file"))
            observed = probes[endpoint].result()
            is_ready = observed if isinstance(observed, bool) else row["model"] in observed
            result["deployments"][name].update(
                ready=is_ready, active_requests=ACTIVE.get(name, 0),
                gateway_owned=bool(_owner_name(name, row)) if is_ready and row["manager"] != "external" else False)
    from . import openchamber_reload
    result["openchamber_reload"] = openchamber_reload.status()
    result["pending_activations"] = [
        {"deployment": row["deployment"], "created_utc": row["created_utc"]}
        for row in activations.pending(registry.DATABASE)]
    return result


def activate_profile(name, profile_name):
    """Apply a saved preset without changing alias contracts or busy workers."""
    if not registry.NAME.fullmatch(profile_name):
        raise ValueError("Invalid profile name")
    recover_activation(name)
    from control import store
    path = store.materialize_profile(registry.DATABASE, profile_name, ROOT)
    config_id = store.named_profile(registry.DATABASE, profile_name)["id"]
    target = json.loads(path.read_text(encoding="utf-8-sig"))
    target["model"] = Path(target["model_path"]).stem
    data = registry.load()
    if name not in data["deployments"]:
        raise ValueError("Unknown deployment")
    old = data["deployments"][name]
    with LOCK:
        if old["node"] in TESTING_NODES and not getattr(TEST_THREAD, "active", False):
            raise RuntimeError("Machine is running an isolated profile test")
    group = old["resource_group"]
    with _group(group):
        if any(ACTIVE.get(item, 0) for item, candidate in data["deployments"].items()
               if candidate["resource_group"] == group) or _node_reserved(old):
            raise RuntimeError("Worker is busy or reserved")
        was_ready = ready(old)
        if was_ready and (_busy(old) or not _owner_name(name, old)):
            raise RuntimeError("Running worker is busy or not gateway-owned")
        expected_port = deployment_adapters.profile_port(old, ROOT)
        if target.get("host") != "127.0.0.1" or target.get("port") != expected_port:
            raise ValueError("Profile endpoint must match deployment")
        if target.get("node_id") != nodes.identity(old["node"], ROOT):
            raise ValueError("Profile node identity mismatch")
        for field in ("runtime_path", "model_path", "mmproj_path"):
            if field == "mmproj_path" and not target.get(field):
                continue
            asset = (ROOT / target.get(field, "")).resolve()
            if not asset.is_relative_to(ROOT.resolve()):
                raise ValueError("Profile asset escapes repo")
            if old["node"] == "primary" and not asset.is_file():
                raise ValueError("Profile asset is not installed")
        runtime_adapters.validate_profile(target, ROOT)
        new = copy.deepcopy(data)
        new["deployments"][name] = deployment_adapters.profile_update(old, target, path, ROOT)
        registry.validate(new)
        staged = False
        ACTIVATION_THREAD.active = True
        try:
            if was_ready:
                _unload(name, old)
            activations.stage(registry.DATABASE, name, data, new, config_id)
            staged = True
            ensure(name, new)
            activations.finish(registry.DATABASE, name)
            return {"activated": True, "deployment": name, "profile": profile_name}
        except Exception as error:
            try:
                if staged:
                    candidate = new["deployments"][name]
                    if _owned().get(name):
                        _unload(name, candidate)
                    activations.rollback(registry.DATABASE, name, registry.validate)
                if was_ready:
                    ensure(name, registry.load())
            except Exception as restore_error:
                raise RuntimeError("Profile activation failed; recovery required: " + str(restore_error)) from error
            raise
        finally:
            ACTIVATION_THREAD.active = False


def recover_activation(name):
    """Roll back an interrupted activation on first use, protecting busy workers."""
    if not registry.DATABASE.is_file() or not activations.pending(registry.DATABASE, name):
        return False
    data = registry.load()
    row = data["deployments"][name]
    with _group(row["resource_group"]):
        if not activations.pending(registry.DATABASE, name):
            return False
        if any(ACTIVE.get(item, 0) for item, other in data["deployments"].items()
               if other["resource_group"] == row["resource_group"]):
            raise RuntimeError("Activation recovery is waiting for active requests")
        if _owned().get(name):
            _unload(name, row)
        elif deployment_adapters.for_row(row).instance(name, row, _adapter_context()):
            raise RuntimeError("Activation recovery found an unowned worker; refusing replacement")
        activations.rollback(registry.DATABASE, name, registry.validate)
        return True


def url_port(url):
    from urllib.parse import urlsplit
    return urlsplit(url).port


def _secondary_node_id():
    return nodes.identity("secondary", ROOT)


def current_profile(name):
    row = registry.load()["deployments"][name]
    return deployment_adapters.current_profile(name, row, ROOT, registry.DATABASE)
