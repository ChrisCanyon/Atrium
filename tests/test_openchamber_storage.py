import os
from pathlib import Path
import subprocess
import tempfile
import unittest
ROOT = Path(__file__).resolve().parents[1]

@unittest.skipUnless(os.name == "nt", "Windows application paths")
class StorageTests(unittest.TestCase):
    def test_resolution_and_independent_lan_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "state").mkdir()
            script = root / "check.ps1"
            script.write_text("\n".join([
                "$ErrorActionPreference='Stop'",
                f". '{ROOT / 'scripts/openchamber-path.ps1'}'",
                f"$root='{root}'",
                "Remove-Item Env:ATRIUM_OPENCHAMBER_HOME -ErrorAction SilentlyContinue",
                "if ((Get-OpenChamberHome $root) -ne (Join-Path $env:LOCALAPPDATA 'Atrium\\OpenChamber')) { throw 'default' }",
                "Set-Content (Join-Path $root 'state/openchamber-config-path.txt') 'C:/app/opencode.json'",
                "if ((Get-OpenChamberHome $root) -ne 'C:\\app') { throw 'record' }",
                "$env:ATRIUM_OPENCHAMBER_HOME='C:/override'",
                "if ((Get-OpenChamberHome $root) -ne 'C:/override') { throw 'override' }",
                "Set-Content (Join-Path $root 'state/lan-workspace-path.txt') 'C:/bridges'",
                "if ((Get-AtriumLanWorkspace $root) -ne 'C:/bridges') { throw 'LAN coupling' }",
            ]), encoding="utf-8")
            result = subprocess.run(["powershell.exe", "-NoProfile", "-File", str(script)], capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
