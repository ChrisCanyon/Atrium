"""Dispatch a saved image-process profile to the selected cluster node."""

import json
import subprocess
import sys

from . import registry, remote, nodes


def profile(row):
    return json.loads((registry.ROOT / row["profile"]).read_text(encoding="utf-8-sig"))


def action(command, name, row):
    source = (registry.ROOT / "scripts/managed-image-service.py").read_text(encoding="utf-8")
    node_id = nodes.identity(row["node"], registry.ROOT)
    code = ("__name__='managed_image_service'\n" + source +
            "\nprint(json.dumps(run(" + repr(command) + "," + repr(name) + "," +
            repr(profile(row)) + "," + repr(node_id) + ")),flush=True)\n")
    if row["node"] == "secondary":
        from cluster_observer import ssh_command, ssh_payload
        result = subprocess.run(ssh_command(remote.node()), input=ssh_payload(code), capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=45,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        result = subprocess.run([sys.executable, "-c", code], cwd=registry.ROOT, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=45,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError("Image service control failed: " + (result.stderr or result.stdout)[-1200:])
    rows = [line for line in result.stdout.splitlines() if line.startswith("{")]
    if not rows:
        raise RuntimeError("Image service control returned no result")
    return json.loads(rows[-1])
