"""The secondary launcher update accepts only reviewed file bytes."""
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway import registry, remote


class SecondaryLauncherUpdate(unittest.TestCase):
    def test_reviewed_crlf_launcher_updates_and_unknown_bytes_are_rejected(self):
        source = (registry.ROOT / "scripts/start-model.ps1").read_text(encoding="utf-8")
        begin = source.index("$cacheArgs = @()")
        end = source.index("if ($config.host", begin)
        source = (source[:begin] + source[end:]).replace("$argsList += $cacheArgs\n", "")
        # Reconstruct the reviewed historical tail, not a second maintained launcher.
        # Both mmap controls and private logging were added after this known hash.
        source = source.split("if ($null -ne $config.mmap_prefetch) {")[0] + (
            "$process = Start-Process -FilePath $exe -ArgumentList $argsList -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logDir 'model.stdout.log') -RedirectStandardError (Join-Path $logDir 'model.stderr.log')\n"
            "$process.Id | Set-Content $pidFile\n"
            'Write-Output "Model process $($process.Id) started; health: http://127.0.0.1:$($config.port)/health"\n')
        batch_bytes = source.replace("\n", "\r\n").encode("utf-8")
        self.assertEqual(hashlib.sha256(batch_bytes).hexdigest(),
                         "bab0888f2211d8420fda3ffec546feae7e6c2685e46f0ecdc89c73088840f5c2")
        self.assertIn(hashlib.sha256(batch_bytes).hexdigest(), remote.LEGACY_LAUNCHERS["scripts/start-model.ps1"])
        legacy = "\n".join(
            line for line in source.splitlines()
            if not line.startswith("if ($null -ne $config.batch_size)")
            and not line.startswith("if ($null -ne $config.ubatch_size)")
        ) + "\n"
        legacy_bytes = legacy.replace("\n", "\r\n").encode("utf-8")
        digest = hashlib.sha256(legacy_bytes).hexdigest()
        self.assertEqual(digest, "00b97364ffb4d25654ec10cb1658616a6ceca33e17cf60db1971e56a37c025df")
        self.assertIn(digest, remote.LEGACY_LAUNCHERS["scripts/start-model.ps1"])

        with tempfile.TemporaryDirectory() as folder:
            node_root = Path(folder)
            (node_root / "scripts").mkdir()
            start = node_root / "scripts/start-model.ps1"
            start.write_bytes(legacy_bytes)
            stop = node_root / "scripts/stop-model.ps1"
            stop.write_bytes((registry.ROOT / "scripts/stop-model.ps1").read_bytes())

            def local_ssh_command(_node):
                code = ("import base64,os,sys,zlib;"
                        f"os.chdir({str(node_root)!r});"
                        "exec(zlib.decompress(base64.b64decode(sys.stdin.read())))")
                return [sys.executable, "-c", code]

            with patch.object(remote, "node", return_value={}), \
                    patch("cluster_observer.ssh_command", side_effect=local_ssh_command):
                remote.ensure_launcher_support()
                self.assertEqual(start.read_bytes(), (registry.ROOT / "scripts/start-model.ps1").read_bytes())
                backups = list((node_root / "state/launcher-backups").iterdir())
                self.assertEqual(len(backups), 1)
                self.assertEqual(backups[0].read_bytes(), legacy_bytes)

                remote.ensure_launcher_support()
                self.assertEqual(len(list((node_root / "state/launcher-backups").iterdir())), 1)

                start.write_bytes(batch_bytes)
                remote.ensure_launcher_support()
                self.assertEqual(start.read_bytes(), (registry.ROOT / "scripts/start-model.ps1").read_bytes())
                self.assertEqual(len(list((node_root / "state/launcher-backups").iterdir())), 2)

                unexpected = legacy_bytes + b"\r\n# unreviewed change\r\n"
                start.write_bytes(unexpected)
                with self.assertRaisesRegex(RuntimeError, "launcher setup failed"):
                    remote.ensure_launcher_support()
                self.assertEqual(start.read_bytes(), unexpected)
                self.assertEqual(len(list((node_root / "state/launcher-backups").iterdir())), 2)


if __name__ == "__main__":
    unittest.main()
