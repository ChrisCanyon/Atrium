"""Bounded lifecycle bridge for OpenCode's 2060 subagents.

The model selects only a named worker. Existing local-agent reservations,
profile switching, RAM checks, and authenticated endpoints remain authoritative.
"""

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gateway import registry, worker_profiles
STATE = ROOT / "state" / "opencode-worker.json"
LOCK = ROOT / "state" / "opencode-worker.lock"
HELPER = ROOT / "scripts" / "local-agent.py"
def worker_route(agent):
    """Resolve the active deployment, including dashboard edits, at use time."""
    routes = registry.load()["deployments"]
    matches = [row for row in routes.values() if row.get("manager") == "secondary-" + agent]
    if len(matches) != 1:
        raise ValueError("Expected one deployment for " + agent)
    return matches[0]


def worker_target(agent):
    row = worker_route(agent)
    return str(row["context"]), row["model"]


def worker_port(agent):
    return urlsplit(worker_route(agent)["base_url"]).port


def worker_key(agent):
    return ROOT / worker_route(agent)["key_file"]


@contextmanager
def locked():
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    with LOCK.open("a+b") as handle:
        if not LOCK.stat().st_size:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def read(path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def save(value):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    temp = STATE.with_suffix(".tmp")
    temp.write_text(json.dumps(value, indent=2), encoding="utf-8")
    temp.replace(STATE)


def node():
    rows = read(ROOT / "state" / "cluster-observer-config.json", {}).get("nodes", [])
    remote = [row for row in rows if "ssh" in row]
    if len(remote) != 1:
        raise RuntimeError("Expected exactly one configured secondary node")
    return remote[0]


def helper(*args, timeout=800):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    result = subprocess.run([sys.executable, str(HELPER), *args], cwd=ROOT,
                            text=True, capture_output=True, timeout=timeout,
                            creationflags=flags)
    if result.returncode:
        errors = [line for line in result.stderr.splitlines() if line.startswith('{')]
        if errors:
            try:
                message = json.loads(errors[-1]).get('error')
                if isinstance(message, str) and message:
                    raise RuntimeError(message)
            except json.JSONDecodeError:
                pass
        raise RuntimeError((result.stderr.strip() or result.stdout.strip() or
                            "Local worker command failed")[-1000:])
    for line in reversed(result.stdout.splitlines()):
        if line.startswith("{"):
            return json.loads(line)
    return {"message": result.stdout.strip()}


def session_record(sid):
    if not isinstance(sid, str) or len(sid) != 32 or any(c not in "0123456789abcdef" for c in sid):
        return None
    return read(ROOT / "state" / "local-agent-sessions" / (sid + ".json"))


def probe(agent):
    key = worker_key(agent)
    if not key.is_file():
        raise RuntimeError("Secondary API key is missing")
    token = key.read_text(encoding="utf-8").strip()
    request = urllib.request.Request(
        f"http://127.0.0.1:{worker_port(agent)}/v1/models",
        headers={"Authorization": "Bearer " + token},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        models = json.load(response)
    return {row.get("id") for row in models.get("data", [])}


def idle_slots(agent):
    token = worker_key(agent).read_text(encoding="utf-8").strip()
    request = urllib.request.Request(f"http://127.0.0.1:{worker_port(agent)}/slots",
                                     headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(request, timeout=5) as response:
        slots = json.load(response)
    return isinstance(slots, list) and not any(row.get("is_processing") for row in slots)


def tunnel(agent):
    port = worker_port(agent)
    try:
        return probe(agent)
    except Exception:
        pass
    with socket.socket() as sock:
        sock.settimeout(1)
        if sock.connect_ex(("127.0.0.1", port)) == 0:
            raise RuntimeError(f"Port {port} is occupied by a nonworking tunnel or service")
    ssh = node()["ssh"]
    identity = Path(ssh["key"])
    if not identity.is_file():
        raise RuntimeError("Configured secondary SSH identity is missing")
    LOG = ROOT / "logs" / "opencode-worker-tunnel.log"
    LOG.parent.mkdir(parents=True, exist_ok=True)
    command = ["ssh", "-N", "-T", "-i", str(identity), "-o", "IdentitiesOnly=yes",
               "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30",
               "-o", "ServerAliveCountMax=3", "-L",
               f"127.0.0.1:{port}:127.0.0.1:{worker_route(agent)['remote_port']}",
               f"{ssh['user']}@{ssh['host']}"]
    flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0) |
             getattr(subprocess, "DETACHED_PROCESS", 0) |
             getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    with LOG.open("ab") as output:
        process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=subprocess.STDOUT,
                                   creationflags=flags)
    for _ in range(30):
        if process.poll() is not None:
            raise RuntimeError("Secondary SSH tunnel exited before becoming ready")
        try:
            return probe(agent)
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("Secondary SSH tunnel did not become ready")


def valid_owner(owner):
    if owner is not None and (not isinstance(owner, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", owner)):
        raise ValueError("Invalid OpenCode session owner")


def fast_chat_target(requested):
    if requested is None:
        return worker_target("fast-chat")
    if not re.fullmatch(r"\d+[kK]?", requested):
        raise ValueError("Context must be a positive integer or 64k")
    minimum = int(requested.rstrip("kK")) * (1024 if requested[-1] in "kK" else 1)
    profile = worker_profiles.build("fast-chat", minimum)
    return (str(profile["context_size"] // profile["parallel"]), profile["model"])


def ensure(agent, project, owner=None, context=None):
    if agent not in ("fast-chat", "secondary-reasoning"):
        raise ValueError("Worker must be fast-chat or secondary-reasoning")
    valid_owner(owner)
    desired_context, expected = fast_chat_target(context) if agent == "fast-chat" else worker_target(agent)
    with locked():
        opened_here = False
        current = read(STATE)
        if current:
            session = session_record(current.get("session"))
            if not session:
                raise RuntimeError("Managed worker session record missing; inspect before recovery")
            if session.get("status") == "closed":
                STATE.unlink(missing_ok=True)
                current = None
            elif session.get("status") != "open":
                raise RuntimeError("Managed worker has incomplete cleanup; inspect its session")
        if current and current.get("owner") != owner:
            raise RuntimeError("Managed worker belongs to another OpenCode session")
        if current and (current["agent"] != agent or current.get("model") != expected or
                        current.get("context") != desired_context):
            helper("close", current["session"])
            STATE.unlink(missing_ok=True)
            current = None
        if not current:
            arguments = ["open", agent, desired_context, "--node", node()["id"],
                         "--activate", "--project", project,
                         "--parent", "opencode-worker-lifecycle"]
            opened = helper(*arguments)
            current = {"agent": agent, "model": expected, "context": desired_context,
                       "session": opened["session"],
                       "node": node()["id"], "owner": owner,
                       "opened_at": time.time()}
            save(current)
            opened_here = True
        try:
            models = tunnel(agent)
            if expected not in models:
                raise RuntimeError(f"Expected {agent} model is not served by the secondary")
        except Exception:
            # Never lose a lease if cleanup fails; a later release can recover it.
            if opened_here and session_record(current["session"]):
                try:
                    helper("close", current["session"])
                    STATE.unlink(missing_ok=True)
                except Exception:
                    pass
            raise
        return {"ready": True, "agent": agent, "model": expected,
                "node": current["node"], "session": current["session"]}


def release(owner=None, force=False):
    valid_owner(owner)
    with locked():
        current = read(STATE)
        if not current:
            return {"released": False}
        if current.get("owner") != owner and not force:
            raise RuntimeError("Managed worker belongs to another OpenCode session")
        session = session_record(current.get("session"))
        if not session:
            raise RuntimeError("Managed worker session record missing; inspect before recovery")
        if session and session.get("status") != "closed":
            helper("close", current["session"])
        STATE.unlink(missing_ok=True)
        return {"released": True, "agent": current["agent"]}


def transfer(from_owner, owner):
    valid_owner(from_owner)
    valid_owner(owner)
    with locked():
        current = read(STATE)
        if not current or current.get("owner") != from_owner or not from_owner.startswith("gateway-"):
            raise RuntimeError("Gateway worker lease is unavailable")
        session = session_record(current.get("session"))
        if not session or session.get("status") != "open" or not idle_slots(current["agent"]):
            raise RuntimeError("Gateway worker is busy or its reservation is invalid")
        current["owner"] = owner
        save(current)
        return {"transferred": True, "agent": current["agent"], "session": current["session"]}


def status():
    with locked():
        current = read(STATE)
        if not current:
            return {"managed": False}
        session = session_record(current.get("session"))
        return {"managed": True, "agent": current["agent"],
                "owner": current.get("owner"),
                "session_status": session.get("status") if session else "missing",
                "session": current["session"]}


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("ensure")
    start.add_argument("agent", choices=("fast-chat", "secondary-reasoning"))
    start.add_argument("--project", default=str(ROOT))
    start.add_argument("--owner")
    start.add_argument("--context", help="Per-slot context for a saved Fast chat profile")
    stop = sub.add_parser("release")
    stop.add_argument("--owner")
    stop.add_argument("--force", action="store_true", help="Operator recovery for a lost OpenCode session")
    claim = sub.add_parser("transfer")
    claim.add_argument("--from-owner", required=True)
    claim.add_argument("--owner", required=True)
    sub.add_parser("status")
    args = parser.parse_args()
    try:
        result = ensure(args.agent, args.project, args.owner, args.context) if args.command == "ensure" else (
            release(args.owner, args.force) if args.command == "release" else (
                transfer(args.from_owner, args.owner) if args.command == "transfer" else status()))
        print(json.dumps(result))
    except Exception as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()

