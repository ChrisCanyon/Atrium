import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from gateway import registry, remote


class NativeCacheLauncherMigration(unittest.TestCase):
    def test_previous_reviewed_launcher_upgrades_only_by_exact_hash(self):
        current=(registry.ROOT/'scripts/start-model.ps1').read_text(encoding='utf-8')
        begin=current.index('$cacheArgs = @()');end=current.index('if ($config.host',begin)
        previous=(current[:begin]+current[end:]).replace('$argsList += $cacheArgs\n','')
        hashes=['4d1d5a39841bac851ae5f4a6580fa0bc1eeebdaf97725e57a4cd786bc8fcfcb2',
                '9a743dd9919203f6dae25409a8a84050a5a0b54a66de471c76af8d56d0224c1a']
        for newline,expected in zip(['\n','\r\n'],hashes):
            historical=previous.replace('\n',newline).encode()
            self.assertEqual(hashlib.sha256(historical).hexdigest(),expected)
            self.assertIn(expected,remote.LEGACY_LAUNCHERS['scripts/start-model.ps1'])
            with tempfile.TemporaryDirectory() as directory:
                root=Path(directory);(root/'scripts').mkdir()
                launcher=root/'scripts/start-model.ps1';launcher.write_bytes(historical)
                (root/'scripts/stop-model.ps1').write_bytes((registry.ROOT/'scripts/stop-model.ps1').read_bytes())
                def transport(_):
                    code="import base64,os,sys,zlib;os.chdir("+repr(str(root))+");exec(zlib.decompress(base64.b64decode(sys.stdin.read())))"
                    return [sys.executable,'-c',code]
                with patch.object(remote,'node',return_value={}),patch('cluster_observer.ssh_command',side_effect=transport):
                    remote.ensure_launcher_support()
                    self.assertEqual(launcher.read_bytes(),(registry.ROOT/'scripts/start-model.ps1').read_bytes())
                    remote.ensure_launcher_support()
                    self.assertEqual(len(list((root/'state/launcher-backups').iterdir())),1)
                    unknown=historical+b'\n# unknown local edit\n';launcher.write_bytes(unknown)
                    with self.assertRaisesRegex(RuntimeError,'launcher setup failed'):remote.ensure_launcher_support()
                    self.assertEqual(launcher.read_bytes(),unknown)
