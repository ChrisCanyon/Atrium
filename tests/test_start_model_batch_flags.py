"""Exercise the Windows model launcher without starting a model process."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(os.name == "nt", "start-model.ps1 runs on Windows")
class StartModelBatchFlags(unittest.TestCase):
    def test_optional_batch_flags_reach_llama_command(self):
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            self.skipTest("PowerShell is unavailable")
        source = Path(__file__).resolve().parents[1] / "scripts/start-model.ps1"
        for batch_settings in ({}, {"batch_size": 512, "ubatch_size": 256},
                               {"batch_size": 1024, "ubatch_size": 512, "load_mode": "mmap",
                                "mmap_prefetch": False, "working_set_limit_mib": 1024},
                               {"batch_size": 512, "ubatch_size": 256, "lazy_mode": "on",
                                "moe_cache_mib": 1024, "cpu_tensor_patterns": ["per_layer_token_embd"]}):
            with self.subTest(batch_settings=batch_settings), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "scripts").mkdir()
                (root / "runtime").mkdir()
                (root / "models").mkdir()
                shutil.copyfile(source, root / "scripts/start-model.ps1")
                (root / "scripts/python-common.ps1").write_text(
                    "function Get-ProjectPython { param($Root) Join-Path $Root 'fake-python.cmd' }\n",
                    encoding="utf-8",
                )
                (root / "fake-python.cmd").write_text("@echo off\r\necho 100000\r\n", encoding="utf-8")
                (root / "runtime/server.exe").touch()
                (root / "models/model.gguf").touch()
                settings = {
                    "host": "127.0.0.1", "port": 8456, "model_path": "models/model.gguf",
                    "runtime_path": "runtime/server.exe", "context_size": 4096, "gpu_layers": 0,
                    "parallel": 1, "threads": 4, "min_available_ram_mb": 1,
                    **batch_settings,
                }
                (root / "config.json").write_text(json.dumps(settings), encoding="utf-8")
                harness = root / "capture.ps1"
                harness.write_text(
                    "function Start-Process {\n"
                    "  param($FilePath, $ArgumentList, $WorkingDirectory, $WindowStyle, "
                    "[switch]$PassThru, $RedirectStandardOutput, $RedirectStandardError)\n"
                    "  $global:captured = @($ArgumentList)\n"
                    "  $global:prefetch = $env:LLAMA_MMAP_NO_PREFETCH\n"
                    "  [pscustomobject]@{ Id = 12345 }\n"
                    "}\n"
                    "function Get-Process { param($Id, $ErrorAction)\n"
                    "  [pscustomobject]@{ Path = (Join-Path $PSScriptRoot 'runtime/server.exe'); HasExited = $false }\n"
                    "}\n"
                    "& (Join-Path $PSScriptRoot 'scripts/start-model.ps1')\n"
                    "Write-Output ('CAPTURE=' + (ConvertTo-Json -InputObject $global:captured -Compress))\n"
                    "Write-Output ('PREFETCH=' + $global:prefetch)\n",
                    encoding="utf-8",
                )
                run = subprocess.run(
                    [shell, "-NoProfile", "-File", str(harness)],
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                capture = next(line.removeprefix("CAPTURE=") for line in run.stdout.splitlines()
                               if line.startswith("CAPTURE="))
                args = json.loads(capture)
                if batch_settings:
                    self.assertEqual(str(args[args.index("--batch-size") + 1]), str(batch_settings["batch_size"]))
                    self.assertEqual(str(args[args.index("--ubatch-size") + 1]), str(batch_settings["ubatch_size"]))
                    if "mmap_prefetch" in batch_settings:
                        self.assertIn("PREFETCH=1", run.stdout)
                    if "lazy_mode" in batch_settings:
                        from gateway.runtime_adapters import llama_cache_args
                        extra = llama_cache_args(batch_settings)
                        for flag, value in zip(extra[::2], extra[1::2]):
                            self.assertEqual(str(args[args.index(flag) + 1]), value)
                else:
                    self.assertNotIn("--batch-size", args)
                    self.assertNotIn("--ubatch-size", args)


if __name__ == "__main__":
    unittest.main()
