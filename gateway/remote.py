"""Authenticated secondary CPU lifecycle and loopback-only SSH tunnel."""

import base64
import json
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import registry, nodes

LEGACY_LAUNCHERS = {
    "scripts/start-model.ps1": (
        # Reviewed 27ab191 private launcher, before optional mmap controls (LF/CRLF).
        "ad541f3a75e20d751709af0f20e97ba62f623d9b706807af698b7b0e6582f502",
        "1f70ef50f2902abf2eba2972274abee3070266fabd6db46efc2a4ea875216d92",
        # Reviewed batch-enabled launcher deployed before private log suppression.
        "bab0888f2211d8420fda3ffec546feae7e6c2685e46f0ecdc89c73088840f5c2",
        # Reviewed 79a1934 launcher with Windows CRLF line endings on the secondary.
        "00b97364ffb4d25654ec10cb1658616a6ceca33e17cf60db1971e56a37c025df",
        "318385d69111765dd7c2106ca7e097b40d5326b99113d9bbdabbc75d3047051a",
        "ea12a6bf362d21ea4bfdf9ac88408c9477aa1229272e33040b1c4f4680422253",
        "e49399b5a546d1e52a30aa6a2a4a4464bf4b8bc8ffa898c3b27206c6b30bc34d",
        # Reviewed d76daf7 launcher before native cache/lazy-table options (LF/CRLF).
        "4d1d5a39841bac851ae5f4a6580fa0bc1eeebdaf97725e57a4cd786bc8fcfcb2",
        "9a743dd9919203f6dae25409a8a84050a5a0b54a66de471c76af8d56d0224c1a",
    ),
    "scripts/stop-model.ps1": (
        "bbfcdecfef593cad69cfbd1b3aeef5bfa6fc84dcc80454530070307189f0a947",
        "f0b60c517252ee63476e5df96163d6d6278dd21e27fcd00e7e5da53fe2a0631c",
    ),
}


def node():
    return nodes.resolve("secondary", registry.ROOT)


def profile(row):
    # Image and speech services use their own process profile, not a Chat Lab
    # configuration that may also be attached to the deployment record.
    if row["manager"] in ("image-process", "service-process"):
        return json.loads((registry.ROOT / row["profile"]).read_text(encoding="utf-8-sig"))
    from control import store
    for name, candidate in registry.load()["deployments"].items():
        if candidate is row or candidate == row:
            saved = store.deployment_configuration(registry.DATABASE, name)
            if saved:
                return dict(saved["settings"], model=Path(saved["settings"]["model_path"]).stem)
    return json.loads((registry.ROOT / row["profile"]).read_text(encoding="utf-8-sig"))


def ensure_launcher_support():
    """Install only the reviewed launcher revision on the known legacy node."""
    from cluster_observer import ssh_command, ssh_payload
    spec = node()
    updates = {name: base64.b64encode((registry.ROOT / name).read_bytes()).decode("ascii")
               for name in LEGACY_LAUNCHERS}
    code = ("import base64,hashlib,json\nfrom pathlib import Path\n"
            "legacy=" + repr(LEGACY_LAUNCHERS) + "\nupdates=" + repr(updates) + "\n"
            "root=Path.cwd().resolve()\n"
            "for name,encoded in updates.items():\n"
            " path=root/name; old=path.read_bytes(); new=base64.b64decode(encoded)\n"
            " digest=hashlib.sha256(old).hexdigest()\n"
            " if digest not in (*legacy[name],hashlib.sha256(new).hexdigest()):\n"
            "  raise RuntimeError('Secondary launcher differs from reviewed version: '+name)\n"
            "for name,encoded in updates.items():\n"
            " path=root/name; old=path.read_bytes(); new=base64.b64decode(encoded)\n"
            " if old==new: continue\n"
            " backup=root/'state/launcher-backups'/(path.name+'.'+hashlib.sha256(old).hexdigest()[:12])\n"
            " backup.parent.mkdir(parents=True,exist_ok=True)\n"
            " with backup.open('xb') as stream: stream.write(old)\n"
            " temp=path.with_suffix('.cpu-setup.tmp')\n"
            " with temp.open('xb') as stream: stream.write(new)\n"
            " temp.replace(path)\n"
            "print(json.dumps({'launchers':'current'}),flush=True)\n")
    result = subprocess.run(ssh_command(spec), input=ssh_payload(code), capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=30,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode or not any(line == '{"launchers": "current"}' for line in result.stdout.splitlines()):
        raise RuntimeError("Secondary deployment launcher setup failed")


def action(command, name, row):
    from cluster_observer import ssh_command, ssh_payload
    spec = node()
    if command == "start":
        ensure_launcher_support()
    source = (registry.ROOT / "scripts/remote-deployment.py").read_text(encoding="utf-8")
    code = ("__name__='remote_deployment'\n" + source +
            "\nprint(json.dumps(run(" + repr(command) + "," + repr(name) + "," +
            repr(profile(row)) + "," + repr(spec["id"]) + ")),flush=True)\n")
    result = subprocess.run(ssh_command(spec), input=ssh_payload(code), capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=150,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        diagnostic = result.stderr.split("<Objs", 1)[0].strip()
        raise RuntimeError("Secondary CPU control failed: " + diagnostic[-1600:])
    rows = [line for line in result.stdout.splitlines() if line.startswith("{")]
    if not rows:
        raise RuntimeError("Secondary CPU control returned no result")
    return json.loads(rows[-1])


def _tunnel_record(name):
    return registry.ROOT / "state/deployments" / name / "tunnel.json"


def _recorded_tunnel(name, row):
    import psutil
    path = _tunnel_record(name)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        process = psutil.Process(record["pid"])
        forward = f"127.0.0.1:{urlsplit(row['base_url']).port}:127.0.0.1:{profile(row)['port']}"
        return (abs(process.create_time() - record["started"]) < 1 and
                "ssh" in Path(process.exe()).name.lower() and
                forward in process.cmdline())
    except (OSError, ValueError, KeyError, psutil.Error):
        return False


def tunnel(name, row):
    spec = node()["ssh"]
    local_port = urlsplit(row["base_url"]).port
    remote_port = profile(row)["port"]
    with socket.socket() as sock:
        sock.settimeout(1)
        if sock.connect_ex(("127.0.0.1", local_port)) == 0:
            if _recorded_tunnel(name, row):
                return
            # Recover a tunnel launched by the prior service configuration only
            # when its listener and complete SSH target match this deployment.
            import psutil
            forward = f"127.0.0.1:{local_port}:127.0.0.1:{remote_port}"
            listeners = [item for item in psutil.net_connections(kind="tcp")
                         if item.status == psutil.CONN_LISTEN and item.laddr and
                         item.laddr.ip == "127.0.0.1" and item.laddr.port == local_port and item.pid]
            if len(listeners) == 1:
                process = psutil.Process(listeners[0].pid)
                args = process.cmdline()
                if ("ssh" in Path(process.exe()).name.lower() and
                        "-L" in args and forward in args and
                        f"{spec['user']}@{spec['host']}" in args and
                        "-i" in args and Path(args[args.index("-i") + 1]).resolve() == Path(spec["key"]).resolve()):
                    record_path = _tunnel_record(name)
                    record_path.parent.mkdir(parents=True, exist_ok=True)
                    record_path.write_text(json.dumps({"pid": process.pid, "started": process.create_time()}), encoding="utf-8")
                    return
            raise RuntimeError("Secondary CPU tunnel port is already occupied by an unverified service")
    key = Path(spec["key"])
    if not key.is_file():
        raise RuntimeError("Secondary SSH identity unavailable")
    log = registry.ROOT / "logs/secondary-cpu-tunnel.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    args = ["ssh", "-N", "-T", "-i", str(key), "-o", "IdentitiesOnly=yes",
            "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30",
            "-o", "ServerAliveCountMax=3", "-L",
            f"127.0.0.1:{local_port}:127.0.0.1:{remote_port}",
            f"{spec['user']}@{spec['host']}"]
    flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0) |
             getattr(subprocess, "DETACHED_PROCESS", 0) |
             getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    with log.open("ab") as output:
        process = subprocess.Popen(args, cwd=registry.ROOT, stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=subprocess.STDOUT, creationflags=flags)
    record_path = _tunnel_record(name)
    record_path.parent.mkdir(parents=True, exist_ok=True)
    import psutil
    record_path.write_text(json.dumps({"pid": process.pid, "started": psutil.Process(process.pid).create_time()}), encoding="utf-8")
    for _ in range(30):
        if process.poll() is not None:
            raise RuntimeError("Secondary CPU tunnel exited before becoming ready")
        with socket.socket() as sock:
            sock.settimeout(1)
            if sock.connect_ex(("127.0.0.1", local_port)) == 0:
                return
        time.sleep(0.2)
    process.terminate()
    record_path.unlink(missing_ok=True)
    raise RuntimeError("Secondary CPU tunnel did not become ready")


def stop_tunnel(name, row):
    if not _recorded_tunnel(name, row):
        raise RuntimeError("Secondary CPU tunnel identity mismatch; refusing stop")
    import psutil
    path = _tunnel_record(name)
    process = psutil.Process(json.loads(path.read_text(encoding="utf-8"))["pid"])
    process.terminate()
    process.wait(timeout=10)
    path.unlink(missing_ok=True)
