"""Safety checks for cold-start training data and deterministic ranking."""

import importlib.util
from pathlib import Path
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/benchmarks/questwend-cold-start.py"
SPEC = importlib.util.spec_from_file_location("questwend_cold_start", SCRIPT)
COLD_START = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(COLD_START)


class ColdStartTrainingTests(unittest.TestCase):
    def test_ram_cache_override_changes_only_the_trial_settings(self):
        profile = {"runtime_options": {"expert_ram_cache": "22G", "vram_budget": "22016M"},
                   "runtime_environment": {"QWEN_CACHE_MIN_FREE_MB": "0"}}
        settings = COLD_START.settings_for(profile, Path("qw-server.exe"), "learned",
                                           Path("cold-start.order"), expert_ram_cache="21G")
        self.assertEqual(settings["runtime_options"]["expert_ram_cache"], "21G")
        self.assertEqual(settings["runtime_options"]["vram_budget"], "22016M")
        self.assertEqual(profile["runtime_options"]["expert_ram_cache"], "22G")

    def test_long_prompt_does_not_overrule_an_equal_second_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.tsv"
            second = Path(directory) / "second.tsv"
            first.write_text("QWACTIVATION 1 1 2\n8\n2\n", encoding="ascii")
            second.write_text("QWACTIVATION 1 1 2\n20\n80\n", encoding="ascii")
            # Their normalized popularity ties; the documented deterministic
            # rotation, rather than the longer prompt, resolves the tie.
            self.assertEqual(COLD_START.expert_order([first, second]), [[1, 0]])

    def test_malformed_trace_cannot_produce_a_partial_order(self):
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "partial.tsv"
            trace.write_text("QWACTIVATION 1 2 2\n5\n2\n3\n", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "Incomplete activation trace"):
                COLD_START.expert_order([trace])


if __name__ == "__main__":
    unittest.main()
