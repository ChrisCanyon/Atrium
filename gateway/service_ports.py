"""Loopback ports of this installation's services and local model servers."""

import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
# model_base + N is the port of this installation's Nth saved model configuration.
DEFAULTS = {"dashboard": 8020, "gateway": 8021, "control": 8022, "model_base": 8200}


def load(root=ROOT):
    """Return validated ports, applying config.json's optional service_ports overrides."""
    path = Path(root) / "config.json"
    configured = {}
    if path.is_file():
        configured = json.loads(path.read_text(encoding="utf-8-sig")).get("service_ports", {})
    if not isinstance(configured, dict) or set(configured) - set(DEFAULTS):
        raise ValueError("service_ports accepts only dashboard, gateway, control and model_base")
    ports = {**DEFAULTS, **configured}
    for service, port in ports.items():
        # bool is an int subclass; reject it explicitly.
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError(f"service_ports.{service} must be an integer from 1024 to 65535")
    if len(set(ports.values())) != len(ports):
        raise ValueError("service_ports values must be distinct")
    return ports


def url(service, root=ROOT):
    """Return the loopback base URL of one service."""
    return f"http://{HOST}:{load(root)[service]}"


def loopback_hosts(port):
    """Return the Host header values a loopback listener on this port accepts."""
    return {f"127.0.0.1:{port}", f"localhost:{port}"}


if __name__ == "__main__":
    print(json.dumps(load(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT)))
