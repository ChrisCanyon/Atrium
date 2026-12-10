"""Dashboard actions must affect only the node whose card was selected."""
import unittest
from unittest.mock import patch

from gateway import manager


class NodeModelControls(unittest.TestCase):
    def setUp(self):
        self.routes = {'aliases': {'chat': {'deployment': 'local', 'alternates': ['remote']}},
                       'deployments': {'local': {'node': 'primary', 'manager': 'local', 'resource_group': 'local-gpu'},
                                       'remote': {'node': 'secondary', 'manager': 'secondary-local', 'resource_group': 'remote-gpu'}}}

    def test_loading_primary_does_not_reuse_loaded_secondary(self):
        with patch.object(manager, 'ready', side_effect=lambda row: row['node']=='secondary'), \
                patch.object(manager.admission, 'check'), \
                patch.object(manager.admission, 'available_mb', return_value=10000), \
                patch.object(manager, 'ensure') as ensure:
            self.assertEqual(manager.select_alias('chat', self.routes, node='primary'), 'local')
        ensure.assert_called_once_with('local', self.routes)

    def test_unloading_one_node_keeps_other_replica_loaded(self):
        with patch.object(manager, 'ready', return_value=True), \
                patch.object(manager, 'unload', return_value={'unloaded': True}) as unload:
            self.assertEqual(manager.unload_alias('chat', self.routes, node='secondary'),
                             {'unloaded': True, 'deployments': ['remote']})
        unload.assert_called_once_with('remote', self.routes)

    def test_legacy_unload_without_node_still_unloads_all_replicas(self):
        with patch.object(manager, 'ready', return_value=True), \
                patch.object(manager, 'unload', return_value={'unloaded': True}) as unload:
            result = manager.unload_alias('chat', self.routes)
        self.assertEqual(result['deployments'], ['local','remote'])
        self.assertEqual(unload.call_count, 2)

    def test_unknown_node_is_rejected_without_side_effects(self):
        with patch.object(manager, 'ensure') as ensure, patch.object(manager, 'unload') as unload:
            for action in (manager.select_alias, manager.unload_alias):
                with self.subTest(action=action), self.assertRaisesRegex(ValueError, 'selected node'):
                    action('chat', self.routes, node='missing')
        ensure.assert_not_called()
        unload.assert_not_called()
