"""Checks for the script copied to the secondary node over SSH."""

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "remote-model-profile.py"
SPEC = importlib.util.spec_from_file_location("remote_model_profile", SOURCE)
profile = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(profile)


class RemoteModelProfileTests(unittest.TestCase):
    def test_ram_failure_includes_measured_headroom_and_phase(self):
        with patch.object(profile.psutil, "virtual_memory", return_value=SimpleNamespace(
                available=int(1.04 * 1024 ** 3))):
            with self.assertRaisesRegex(RuntimeError,
                                        r"1\.04 GiB is below 2 GiB after activation"):
                profile.require_ram_headroom("after activation")

    def test_ram_at_floor_is_allowed(self):
        with patch.object(profile.psutil, "virtual_memory", return_value=SimpleNamespace(
                available=2 * 1024 ** 3)):
            profile.require_ram_headroom("after activation")
