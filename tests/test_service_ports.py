"""Service ports come from one validated per-installation setting."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from gateway import openchamber_config, service_ports


ROOT = Path(__file__).resolve().parents[1]


class ServicePortTests(unittest.TestCase):
    def install(self, settings):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        if settings is not None:
            (root / "config.json").write_text(json.dumps(settings), encoding="utf-8")
        return root

    def test_defaults_apply_without_config_or_override(self):
        self.assertEqual(service_ports.load(self.install(None)), service_ports.DEFAULTS)
        self.assertEqual(service_ports.load(self.install({"node_id": "a"})), service_ports.DEFAULTS)

    def test_partial_override_keeps_other_defaults(self):
        root = self.install({"service_ports": {"gateway": 9121}})
        self.assertEqual(service_ports.load(root), {"dashboard": 8020, "gateway": 9121, "control": 8022,
                                                   "model_base": 8200})
        self.assertEqual(service_ports.url("gateway", root), "http://127.0.0.1:9121")

    def test_invalid_settings_fail_closed(self):
        for value in ({"gateway": "9121"}, {"gateway": True}, {"gateway": 80}, {"gateway": 70000},
                      {"gatway": 9121}, {"gateway": 8020}, ["gateway"]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                service_ports.load(self.install({"service_ports": value}))

    def test_cli_prints_ports_for_powershell(self):
        ports = {"dashboard": 9120, "gateway": 9121, "control": 9122, "model_base": 9200}
        root = self.install({"service_ports": ports})
        result = subprocess.run([sys.executable, str(ROOT / "gateway/service_ports.py"), str(root)],
                                capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), ports)

    def test_cli_rejects_invalid_ports_with_nonzero_exit(self):
        root = self.install({"service_ports": {"gateway": 8022}})
        result = subprocess.run([sys.executable, str(ROOT / "gateway/service_ports.py"), str(root)],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("distinct", result.stderr)

    def test_openchamber_points_at_configured_gateway(self):
        routes = {"aliases": {"chat": {"deployment": "d", "default": True}},
                  "deployments": {"d": {"kind": "chat", "context": 4096, "manager": "external"}}}
        with patch.object(service_ports, "url", return_value="http://127.0.0.1:9121"):
            config = openchamber_config.render(routes)
        self.assertEqual(config["provider"]["atrium"]["options"]["baseURL"], "http://127.0.0.1:9121/v1")


class ModelPortTests(unittest.TestCase):
    def profile(self, ports, configuration_id=1, **settings):
        from control import server
        configuration = {"id": configuration_id, "node": "primary",
                         "settings": {"model_path": "models/test.gguf", "runtime_path": "runtime/llama-server.exe", **settings}}
        with patch.object(service_ports, "load", return_value=ports), \
             patch.object(server.nodes, "identity", return_value="node"):
            return server._profile(configuration)[1]

    def test_model_port_follows_installation_base(self):
        ports = dict(service_ports.DEFAULTS, model_base=9200)
        self.assertEqual(self.profile(ports, 3)["port"], 9203)

    def test_model_port_ignores_requested_port_in_settings(self):
        self.assertEqual(self.profile(service_ports.DEFAULTS, 1, port=9011)["port"], 8201)

    def test_model_port_refuses_service_port_collision(self):
        ports = dict(service_ports.DEFAULTS, model_base=8000)
        with self.assertRaisesRegex(ValueError, "model_base"):
            self.profile(ports, 21)


class ModelStartPortTests(unittest.TestCase):
    def start(self, port):
        """Start a local deployment whose saved profile uses this port; return the launcher mock."""
        from gateway import deployment_adapters
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "profile.json").write_text(json.dumps({"model": "test", "port": port}), encoding="utf-8")
        launcher = Mock()
        context = deployment_adapters.Context(root, launcher, Mock(return_value="profile.json"),
                                              Mock(), Mock(return_value={}))
        self.launcher = launcher
        deployment_adapters.LocalProcess().start("test", {"manager": "local", "model": "test"}, context)

    def test_occupied_model_port_is_refused_before_launch(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            with self.assertRaisesRegex(RuntimeError, f"Model port {port} is already in use by PID {os.getpid()}"):
                self.start(port)
        self.launcher.assert_not_called()

    def test_free_model_port_reaches_the_launcher(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with self.assertRaisesRegex(RuntimeError, "without a running process"):
            self.start(port)
        self.launcher.assert_called_once()


@unittest.skipUnless(os.name == "nt", "Windows launcher helper")
class PowerShellServicePortTests(unittest.TestCase):
    def run_helper(self, root):
        helper = str(ROOT / "scripts/python-common.ps1").replace("'", "''")
        command = (f". '{helper}'; $ports = Get-ServicePorts -Root '{str(root).replace(chr(39), chr(39) * 2)}' "
                   f"-Python '{sys.executable}'; $ports.gateway; $ports.control")
        return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                              capture_output=True, text=True, timeout=60)

    def test_helper_reads_installation_ports(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "config.json").write_text(json.dumps({"service_ports": {"gateway": 9121}}))
            result = self.run_helper(folder)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ["9121", "8022"])

    def test_helper_refuses_invalid_ports(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "config.json").write_text(json.dumps({"service_ports": {"gateway": "x"}}))
            result = self.run_helper(folder)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Invalid service_ports", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
