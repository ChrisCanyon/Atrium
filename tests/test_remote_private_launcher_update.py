"""Upgrade the known private launcher without trusting arbitrary node changes."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from gateway import registry, remote


class PrivateLauncherMigration(unittest.TestCase):
    def test_reviewed_private_launcher_upgrades_with_backup_and_rejects_unknown_bytes(self):
        current = (registry.ROOT / "scripts/start-model.ps1").read_text(encoding="utf-8")
        # Native cache flags arrived later and are not part of this old fixture.
        start = current.index("$cacheArgs = @()")
        end = current.index("if ($config.host", start)
        current = (current[:start] + current[end:]).replace("$argsList += $cacheArgs\n", "")
        # Reconstruct the historical revision by removing just the newer controls.
        old = current.split("if ($null -ne $config.mmap_prefetch) {")[0]
        tail = "if ($config.no_content_logging) {" + current.split("if ($config.no_content_logging) {", 1)[1]
        old += tail.split("if ($null -ne $config.working_set_limit_mib) {")[0]
        old += "$modelProcessId | Set-Content $pidFile" + tail.split("$modelProcessId | Set-Content $pidFile", 1)[1]
        for ending, expected in (("\n", "ad541f3a75e20d751709af0f20e97ba62f623d9b706807af698b7b0e6582f502"),
                                 ("\r\n", "1f70ef50f2902abf2eba2972274abee3070266fabd6db46efc2a4ea875216d92")):
            with self.subTest(ending=repr(ending)), tempfile.TemporaryDirectory() as folder:
                historical = old.replace("\n", ending).encode()
                self.assertEqual(hashlib.sha256(historical).hexdigest(), expected)
                node_root = Path(folder)
                (node_root / "scripts").mkdir()
                launcher = node_root / "scripts/start-model.ps1"
                launcher.write_bytes(historical)
                (node_root / "scripts/stop-model.ps1").write_bytes((registry.ROOT / "scripts/stop-model.ps1").read_bytes())
                def local_ssh(_node):
                    code = ("import base64,os,sys,zlib;" + f"os.chdir({str(node_root)!r});" +
                            "exec(zlib.decompress(base64.b64decode(sys.stdin.read())))")
                    return [sys.executable, "-c", code]
                with patch.object(remote, "node", return_value={}), \
                        patch("cluster_observer.ssh_command", side_effect=local_ssh):
                    remote.ensure_launcher_support()
                    self.assertEqual(launcher.read_bytes(), (registry.ROOT / "scripts/start-model.ps1").read_bytes())
                    backups = list((node_root / "state/launcher-backups").iterdir())
                    self.assertEqual([p.read_bytes() for p in backups], [historical])
                    remote.ensure_launcher_support()
                    self.assertEqual(len(list((node_root / "state/launcher-backups").iterdir())), 1)
                    unknown = historical + b"\n# unreviewed modification\n"
                    launcher.write_bytes(unknown)
                    with self.assertRaisesRegex(RuntimeError, "launcher setup failed"):
                        remote.ensure_launcher_support()
                    self.assertEqual(launcher.read_bytes(), unknown)
