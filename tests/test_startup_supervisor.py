"""Exercise Windows startup recovery without touching real services or tasks."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/watch-atrium.ps1"


@unittest.skipUnless(os.name == "nt", "Windows service startup")
class StartupSupervisorTests(unittest.TestCase):
    def run_shell(self, body):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "logs").mkdir()
            source = (
                "$ErrorActionPreference='Stop'\n"
                f". '{str(SCRIPT).replace(chr(39), chr(39)*2)}'\n"
                f"$root='{str(root).replace(chr(39), chr(39)*2)}'\n"
                + body
            )
            fixture = root / "check.ps1"
            fixture.write_text(source, encoding="utf-8")
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(fixture)],
                capture_output=True, text=True, timeout=25,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return result.stdout

    def test_failure_does_not_skip_other_services_and_is_retried(self):
        self.run_shell(r"""
$script:started=@(); $script:ready=@{}
function Test-ServiceReady($Service) { return $script:ready.ContainsKey($Service.Name) }
function Get-ServiceListener($Service) { return $null }
function Invoke-ServiceLauncher($Service) {
    $script:started += $Service.Name
    if ($Service.Name -eq 'broken') { throw 'synthetic startup failure' }
    $script:ready[$Service.Name]=$true
}
$services=@(@{Name='broken'}, @{Name='healthy'})
Repair-Services $services
Repair-Services $services
if (($script:started -join ',') -ne 'broken,healthy,broken') { throw 'Recovery/retry order failed' }
if (-not (Select-String -Quiet -Path "$root/logs/startup-supervisor.log" -Pattern 'synthetic startup failure')) { throw 'Failure not recorded' }
""")

    def test_existing_unready_listener_is_not_restarted(self):
        self.run_shell(r"""
function Test-ServiceReady($Service) { return $false }
function Get-ServiceListener($Service) { return @{OwningProcess=123} }
function Invoke-ServiceLauncher($Service) { throw 'Must not launch a duplicate' }
Repair-Services @(@{Name='initializing'})
if (-not (Select-String -Quiet -Path "$root/logs/startup-supervisor.log" -Pattern 'leaving it running')) { throw 'Missing listener protection' }
""")

    def test_launcher_exit_is_contained_and_nonzero_is_reported(self):
        self.run_shell(r"""
$launcher=Join-Path $root 'child.ps1'
Set-Content -LiteralPath $launcher -Value 'exit 0'
Invoke-ServiceLauncher @{Name='success'; Launcher=$launcher}
Set-Content -LiteralPath $launcher -Value 'exit 7'
$failed=$false
try { Invoke-ServiceLauncher @{Name='failed'; Launcher=$launcher} }
catch { $failed=$_.Exception.Message -like '*code 7*' }
if (-not $failed) { throw 'Nonzero exit was swallowed' }
""")

    def test_openchamber_requires_backend_readiness(self):
        self.run_shell(r"""
$script:backendReady=$false
function Invoke-WebRequest { return @{StatusCode=200; Content=('{"isOpenCodeReady":' + "$script:backendReady".ToLower() + '}')} }
$service=@{Url='http://example.invalid/health'; ReadyProperty='isOpenCodeReady'}
if (Test-ServiceReady $service) { throw 'Frontend alone is not ready' }
$script:backendReady=$true
if (-not (Test-ServiceReady $service)) { throw 'Ready backend was rejected' }
""")
