"""Fresh public history must omit deleted private data and reject unsafe HEAD."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("public_export", ROOT / "scripts/export-public.py")
export = importlib.util.module_from_spec(spec)
spec.loader.exec_module(export)


class ExportTests(unittest.TestCase):
    def test_deleted_private_history_is_not_exported(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "private"
            source.mkdir()
            export.git(source, "init")
            (source / "private.json").write_text("192" + ".168.44.55")
            export.git(source, "add", ".")
            export.commit(source)
            export.git(source, "rm", "private.json")
            (source / "README.md").write_text("Synthetic public source")
            export.git(source, "add", ".")
            export.commit(source)
            target = Path(folder) / "public"
            export.snapshot(source, target, "master")
            export.commit(target)
            self.assertEqual(export.git(target, "rev-list", "--count", "--all").strip(), b"1")
            self.assertNotIn(b"private.json", export.git(target, "rev-list", "--objects", "--all"))
            self.assertEqual(export.git(source, "rev-list", "--count", "HEAD").strip(), b"2")

    def test_unsafe_head_is_rejected_before_creating_candidate(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "private"
            source.mkdir()
            export.git(source, "init")
            (source / "config.json").write_text("{}")
            export.git(source, "add", ".")
            export.commit(source)
            target = Path(folder) / "public"
            with self.assertRaisesRegex(ValueError, "disclosure"):
                export.snapshot(source, target, "master")
            self.assertFalse(target.exists())
