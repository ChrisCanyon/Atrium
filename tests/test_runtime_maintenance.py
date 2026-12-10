"""Checks for maintenance boundaries and reproducible upstream reuse."""
import importlib.util
import io
from pathlib import Path
import tarfile
import tempfile
import unittest

from runtime_maintenance.catalog import classify
from runtime_maintenance.__main__ import validate_layout
import json

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('llama_chat_build',ROOT/'integrations/llama-chat/build.py')
build=importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)

class MaintenanceTests(unittest.TestCase):
    def test_production_layout_rejects_retired_source_and_unlisted_core(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name);(root/'core').mkdir();(root/'server').mkdir()
            (root/'core/runtime.cpp').write_text('')
            (root/'core/runtime.h').write_text('')
            (root/'server/main.cpp').write_text('')
            (root/'CMakeLists.txt').write_text('add_library(questwend_core STATIC core/runtime.cpp)')
            (root/'production-layout.json').write_text(json.dumps({
                'retired_sources':['core/old_parser.h'],'core_sources':['core/runtime.cpp']}))
            self.assertEqual(validate_layout(root)['errors'],[])
            (root/'core/old_parser.h').write_text('obsolete code')
            (root/'core/new_experiment.cpp').write_text('unlisted code')
            errors=validate_layout(root)['errors']
            self.assertTrue(any('Retired source reappeared' in error for error in errors))
            self.assertTrue(any('Core source files differ' in error for error in errors))
    def test_unknown_native_file_is_not_silently_owned(self):
        self.assertEqual(classify('core/new_scheduler.cpp')['category'],'unclassified')
        self.assertEqual(classify('core/runtime.cpp')['category'],'mixed')
        self.assertEqual(classify('third_party/ggml/src/ggml-rpc/ggml-rpc.cpp')['category'],'experiment')

    def test_reused_source_cache_is_verified_not_just_its_receipt(self):
        payload=b'upstream source\n'
        archive=io.BytesIO()
        with tarfile.open(fileobj=archive,mode='w') as output:
            entry=tarfile.TarInfo('source.cpp');entry.size=len(payload)
            output.addfile(entry,io.BytesIO(payload))
        with tempfile.TemporaryDirectory() as name:
            cache=Path(name);path=cache/'source.cpp';path.write_bytes(payload)
            build.verify_source(cache,archive.getvalue())
            path.write_text('local modification')
            with self.assertRaisesRegex(RuntimeError,'Modified dependency'):
                build.verify_source(cache,archive.getvalue())
            path.write_bytes(payload)
            (cache/'injected.cpp').write_text('unexpected file')
            with self.assertRaisesRegex(RuntimeError,'Unexpected files'):
                build.verify_source(cache,archive.getvalue())

if __name__=='__main__':unittest.main()
