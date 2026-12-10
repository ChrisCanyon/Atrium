"""Load estimates follow the deployment's exact saved profile."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway import load_times


class LoadTimeTests(unittest.TestCase):
    def test_measured_median_and_profile_change_invalidation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            profiles = root / "profiles"
            profiles.mkdir()
            profile = profiles / "model.json"
            profile.write_text('{"context_size": 8192}', encoding="utf-8")
            row = {"node": "secondary", "model": "test", "context": 8192,
                   "manager": "secondary-local", "profile": "profiles/model.json"}
            with patch.object(load_times.registry, "ROOT", root), \
                 patch.object(load_times.registry, "DATABASE", root / "control.sqlite3"):
                self.assertEqual(load_times.summaries({"test": row})["test"]["load_time_samples"], 0)
                for seconds in (40.0, 60.0, 50.0):
                    load_times.record("test", row, seconds)
                measured = load_times.summaries({"test": row})["test"]
                self.assertEqual(measured["estimated_load_seconds"], 50.0)
                self.assertEqual(measured["last_load_seconds"], 50.0)
                self.assertEqual(measured["load_time_samples"], 3)
                profile.write_text('{"context_size": 16384}', encoding="utf-8")
                self.assertEqual(load_times.summaries({"test": row})["test"]["load_time_samples"], 0)

    def test_history_is_bounded(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            row = {"node": "primary", "model": "test", "context": 8192,
                   "manager": "local"}
            with patch.object(load_times.registry, "ROOT", root), \
                 patch.object(load_times.registry, "DATABASE", root / "control.sqlite3"):
                for seconds in range(12):
                    load_times.record("test", row, float(seconds))
                measured = load_times.summaries({"test": row})["test"]
                self.assertEqual(measured["load_time_samples"], 8)
                self.assertEqual(measured["estimated_load_seconds"], 7.5)
