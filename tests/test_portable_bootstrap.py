"""Real PowerShell verify-only tests; no model loads or network downloads."""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

@unittest.skipUnless(shutil.which('powershell.exe'), 'Windows PowerShell required')
class AssetBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='node bootstrap with spaces ')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root/'scripts').mkdir()
        (self.root/'manifests').mkdir()
        self.script = self.root/'scripts/install-node-assets.ps1'
        shutil.copyfile(ROOT/'scripts/install-node-assets.ps1', self.script)
        self.manifest = json.loads((ROOT/'manifests/rtx2060-starter.json').read_text())
        self.files = []
        for asset in self.manifest['sources'] + [self.manifest['model']]:
            data = b'cached verified test bytes'
            asset['size_bytes'] = len(data)
            asset['sha256'] = hashlib.sha256(data).hexdigest()
            directory = self.root/'runtime-2060/downloads' if asset.get('kind') else self.root/'models'
            directory.mkdir(parents=True, exist_ok=True)
            path = directory/asset['filename']
            path.write_bytes(data)
            self.files.append(path)

    def run_script(self, *extra):
        (self.root/'manifests/rtx2060-starter.json').write_text(json.dumps(self.manifest))
        env=os.environ.copy(); env.pop('PSModulePath',None)
        return subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','RemoteSigned','-File',str(self.script),'-VerifyOnly',*extra], capture_output=True, text=True, timeout=30, env=env)

    def test_all_cached_assets_verified_without_changes(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root/'runtime-2060/llama-server.exe').exists())
        self.assertFalse(list(self.root.rglob('*.partial')))
        self.assertTrue(all(p.read_bytes()==b'cached verified test bytes' for p in self.files))

    def test_second_runtime_zip_corruption_rejected(self):
        self.files[1].write_bytes(b'corrupt')
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Size mismatch', result.stderr)

    def test_missing_asset_does_not_download(self):
        self.files[2].unlink()
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Missing asset', result.stderr)
        self.assertFalse(self.files[2].exists())
        self.assertFalse(list(self.root.rglob('*.partial')))

    def test_same_length_bad_hash_rejected(self):
        self.files[0].write_bytes(b'x'*self.manifest['sources'][0]['size_bytes'])
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SHA256 mismatch', result.stderr)

    def test_traversal_and_lookalike_hosts_rejected(self):
        original = self.manifest['sources'][0].copy()
        self.manifest['sources'][0]['filename']='../escape.zip'
        self.assertNotEqual(self.run_script().returncode, 0)
        self.assertFalse((self.root.parent/'escape.zip').exists())
        self.manifest['sources'][0]=original
        self.manifest['sources'][0]['url']=original['url'].replace('github.com','github.com.attacker.invalid')
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Invalid runtime source',result.stderr)


    def test_model_only_ignores_missing_runtime_archives(self):
        for path in self.files[:2]:path.unlink()
        result=self.run_script('-ModelOnly')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertFalse((self.root/'runtime-2060/llama-server.exe').exists())
        self.assertEqual(self.files[2].read_bytes(),b'cached verified test bytes')



@unittest.skipUnless(shutil.which('powershell.exe'), 'Windows PowerShell required')
class MediaIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='media integrity ')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'scripts').mkdir()
        (self.root / 'models').mkdir()
        (self.root / 'manifests').mkdir()
        shutil.copyfile(ROOT / 'scripts/setup-media-services.ps1', self.root / 'scripts/setup-media-services.ps1')
        data = b'synthetic asset'
        self.asset = {'filename': 'example.gguf', 'size_bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                      'url': 'https://huggingface.co/example/model/resolve/' + 'a'*40 + '/example.gguf'}
        (self.root / 'models/example.gguf').write_bytes(data)

    def run_verify(self):
        (self.root / 'manifests/media-assets.json').write_text(json.dumps({'schema_version': 1, 'assets': [self.asset]}))
        return subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File',
                               str(self.root / 'scripts/setup-media-services.ps1'), '-VerifyOnly'], capture_output=True, text=True, timeout=20)

    def test_verified_cache_needs_no_installer_or_network(self):
        result = self.run_verify()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / 'runtime').exists())
        self.assertFalse(list(self.root.rglob('*.partial')))

    def test_same_size_corruption_is_rejected_and_preserved(self):
        path = self.root / 'models/example.gguf'
        path.write_bytes(b'x' * self.asset['size_bytes'])
        result = self.run_verify()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SHA256 mismatch', result.stderr)
        self.assertEqual(path.read_bytes(), b'x' * self.asset['size_bytes'])

    def test_missing_asset_does_not_download(self):
        (self.root / 'models/example.gguf').unlink()
        self.assertNotEqual(self.run_verify().returncode, 0)
        self.assertFalse(list(self.root.rglob('*.partial')))

    def test_unpinned_or_traversal_metadata_fails_before_writes(self):
        self.asset['url'] = self.asset['url'].replace('a'*40, 'main')
        self.assertNotEqual(self.run_verify().returncode, 0)
        self.asset['url'] = self.asset['url'].replace('main', 'a'*40)
        self.asset['filename'] = '../outside.gguf'
        self.assertNotEqual(self.run_verify().returncode, 0)
        self.assertFalse((self.root / 'outside.gguf').exists())


if __name__ == '__main__':
    unittest.main()
