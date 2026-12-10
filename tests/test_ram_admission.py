import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gateway import admission, manager, registry
from control import store


class RamAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.patches = [patch.object(registry, 'ROOT', self.root),
                        patch.object(registry, 'DATABASE', self.root / 'control.sqlite3')]
        for item in self.patches:
            item.start()
        self.target = {'node': 'primary', 'manager': 'local', 'profile': 'profile.json',
                       'resource_group': 'gpu', 'base_url': 'http://127.0.0.1:8412'}
        self.data = {'deployments': {'treant': self.target}}

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.folder.cleanup()

    def profile(self, **settings):
        (self.root / 'profile.json').write_text(json.dumps(settings))

    def test_zero_floor_allows_low_ram(self):
        self.profile(min_available_ram_mb=0)
        with patch.object(admission, 'available_mb', return_value=256):
            admission.check('treant', self.data, lambda row: False)

    def test_ordinary_profile_keeps_default_floor(self):
        self.profile()
        with patch.object(admission, 'available_mb', return_value=256):
            with self.assertRaisesRegex(RuntimeError, '2,048 MiB'):
                admission.check('treant', self.data, lambda row: False)

    def test_database_active_profile_takes_precedence(self):
        self.profile(min_available_ram_mb=2048)
        identifier = store.save_configuration(registry.DATABASE,
            {'min_available_ram_mb': 0, 'context_size': 163840}, 'primary', None)
        store.set_deployment_configuration(registry.DATABASE, 'treant', identifier)
        self.assertEqual(admission.minimum_ram_mb('treant', self.target), 0)

    def test_pre_switch_defers_only_capacity(self):
        self.profile(min_available_ram_mb=2048)
        with patch.object(admission, 'available_mb', return_value=256) as memory:
            admission.check('treant', self.data, lambda row: False, check_headroom=False)
            memory.assert_not_called()
            with self.assertRaises(RuntimeError):
                admission.check('treant', self.data, lambda row: False)

    def test_zero_floor_does_not_waive_exclusive_policy(self):
        self.profile(min_available_ram_mb=0)
        self.target['exclusive_node'] = True
        self.data['deployments']['cpu'] = dict(self.target, resource_group='cpu', base_url='other')
        with self.assertRaisesRegex(RuntimeError, 'exclusive'):
            admission.check('treant', self.data, lambda row: row['resource_group'] == 'cpu',
                            check_headroom=False)

    def test_positive_setting_preserves_ordinary_floor(self):
        self.profile(min_available_ram_mb=1024)
        self.assertEqual(admission.minimum_ram_mb('treant', self.target), 2048)
        self.profile(min_available_ram_mb=4096)
        self.assertEqual(admission.minimum_ram_mb('treant', self.target), 4096)

    def test_invalid_floor_rejected(self):
        for value in (-1, True, '0'):
            self.profile(min_available_ram_mb=value)
            with self.assertRaises(ValueError):
                admission.minimum_ram_mb('treant', self.target)

    def test_running_worker_does_not_get_a_ram_rejection(self):
        with patch.object(manager, 'ready', return_value=True), \
             patch.object(manager.admission, 'check') as check:
            self.assertTrue(manager.ensure('treant', self.data)['already_loaded'])
            check.assert_not_called()


if __name__ == '__main__':
    unittest.main()
