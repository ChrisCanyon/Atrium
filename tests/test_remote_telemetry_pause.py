from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from dashboard import hardware
from cluster_observer import ssh_command


class RemotePauseTests(unittest.TestCase):
    def test_paused_remote_poller_never_calls_ssh(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "state").mkdir()
            (root / "state/remote-observer.paused").touch()
            with patch.object(hardware, "ROOT", root), patch("cluster_observer.collect") as collect, patch.object(hardware.time, "sleep", side_effect=StopIteration):
                with self.assertRaises(StopIteration):
                    hardware._poll({"id": "synthetic-remote", "ssh": {}})
                collect.assert_not_called()
            hardware._CACHE.pop("synthetic-remote", None)

    def test_remote_command_is_noninteractive_and_hidden(self):
        command = ssh_command({"ssh": {"host": "example.invalid", "user": "user", "root": "C:/example", "key": "example.key"}})
        self.assertIn("-T", command)
        self.assertIn("-NonInteractive -WindowStyle Hidden", command[-1])
