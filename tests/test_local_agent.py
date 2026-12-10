import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def script(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), ROOT / 'scripts' / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


agent = script('local-agent.py')


class LocalAgentTests(unittest.TestCase):
    def test_remote_switch_reports_ram_failure_before_powershell_progress(self):
        stderr = ("Traceback (most recent call last):\n"
                  "RuntimeError: Remote RAM headroom 1.04 GiB is below 2 GiB "
                  "after activation; model cannot remain loaded\n"
                  "#< CLIXML\n" + "progress" * 400)
        with patch.object(agent, 'ssh_command', return_value=['ssh']), \
             patch.object(agent, 'ssh_payload', return_value='payload'), \
             patch('gateway.remote.ensure_launcher_support'), \
             patch.object(agent.subprocess, 'run', return_value=SimpleNamespace(
                 returncode=1, stderr=stderr, stdout='')):
            with self.assertRaisesRegex(RuntimeError, '1.04 GiB is below 2 GiB'):
                agent.remote_switch({'config': 'profile.json'}, {}, {})

    def test_primary_and_secondary_reasoning_route_to_distinct_loaded_profiles(self):
        secondary_reasoning = {'weight_file': 'Qwen_Qwen3.6-35B-A3B-Q4_K_M.gguf',
                  'alias': 'Qwen_Qwen3.6-35B-A3B-Q4_K_M'}
        deep_reasoning = {'weight_file': 'Qwen_Qwen3.6-35B-A3B-Q6_K.gguf',
                  'alias': 'Qwen_Qwen3.6-35B-A3B-Q6_K'}
        routes={'secondary-reasoning':{'model':secondary_reasoning['alias']},
                'deep-reasoning':{'model':deep_reasoning['alias']}}
        with patch.object(agent,'route',side_effect=lambda name: routes[name]):
            self.assertTrue(agent.matches('secondary-reasoning', secondary_reasoning))
            self.assertFalse(agent.matches('deep-reasoning', secondary_reasoning))
            self.assertTrue(agent.matches('deep-reasoning', deep_reasoning))
            self.assertFalse(agent.matches('secondary-reasoning', deep_reasoning))

    def test_close_large_remote_session_history(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            session_dir = root / 'state' / 'local-agent-sessions'
            session_dir.mkdir(parents=True)
            sid = 'c' * 32
            record = {'id': sid, 'node': 'remote', 'status': 'open',
                      'instance': 'remote:123:1',
                      'messages': [{'role': 'user', 'content': 'x' * 600000}]}
            path = session_dir / (sid + '.json')
            path.write_text(json.dumps(record))
            (session_dir / 'node-remote.lease').write_text(sid)
            deployment = {'state': 'idle', 'instance_id': 'remote:123:1'}
            with patch.object(agent, 'S', session_dir), \
                 patch.object(agent, 'node_by_id', return_value={'id': 'remote', 'ssh': 'host'}), \
                 patch.object(agent, 'loaded', return_value=[deployment]), \
                 patch.object(agent, 'remote_unload') as unload:
                agent.close(SimpleNamespace(session=sid))
            unload.assert_called_once()
            self.assertEqual(json.loads(path.read_text())['status'], 'closed')
            self.assertFalse((session_dir / 'node-remote.lease').exists())

    def test_remote_fast_chat_preset_selects_measured_contexts(self):
        original = {'node_id': 'secondary', 'host': '127.0.0.1', 'port': 8011,
                    'runtime_path': 'runtime/llama-server.exe'}
        selected = agent.remote_fast_chat_preset(original, 4096)
        self.assertEqual(selected['context_size'], 65536)
        self.assertEqual(selected['parallel'], 16)
        self.assertEqual(selected['model_path'], 'models/Qwen3.5-4B-Q4_K_M-starter.gguf')
        self.assertEqual(selected['gpu_layers'], 99)
        self.assertFalse(selected['kv_use_unified'])
        self.assertTrue(selected['kv_offload'])
        self.assertEqual(selected['cache_ram_mb'], 0)
        self.assertEqual(agent.required_slot_context('fast-chat', 4096), 4096)
        self.assertEqual(original['runtime_path'], selected['runtime_path'])
        medium = agent.remote_fast_chat_preset(original, 4097)
        self.assertEqual(medium['context_size'], 16384 * 5)
        self.assertEqual(medium['parallel'], 5)
        with self.assertRaisesRegex(ValueError, '32,768'):
            agent.remote_fast_chat_preset(original, 32769)

    def test_secondary_presets_do_not_inherit_other_models_cache_flags(self):
        previous = {'node_id': 'secondary', 'host': '127.0.0.1', 'port': 8011,
                    'runtime_path': 'runtime/llama-server.exe', 'parallel': 4,
                    'kv_use_unified': False, 'kv_offload': False, 'kv_cache_type': 'f16',
                    'n_cpu_moe': 40}
        fast_chat = agent.remote_fast_chat_preset(previous, 4096)
        secondary_reasoning = agent.remote_secondary_reasoning_preset(previous, 98304)
        self.assertNotIn('n_cpu_moe', fast_chat)
        self.assertNotIn('kv_cache_type', fast_chat)
        self.assertEqual(secondary_reasoning['parallel'], 1)
        self.assertEqual(secondary_reasoning['reasoning_budget'], -1)
        for profile in (fast_chat, secondary_reasoning):
            self.assertTrue(profile['kv_offload'])
            self.assertFalse(profile['kv_use_unified'])
            self.assertNotIn('kv_cache_type', profile)

    def test_remote_secondary_reasoning_preset_uses_verified_2060_profile(self):
        original = {'node_id': 'secondary', 'host': '127.0.0.1', 'port': 8011,
                    'runtime_path': 'runtime/llama-server.exe'}
        selected = agent.remote_secondary_reasoning_preset(original, 131072)
        self.assertEqual(selected['context_size'], 131072)
        self.assertEqual(selected['model_path'], 'models/Qwen_Qwen3.6-35B-A3B-Q4_K_M.gguf')
        self.assertEqual(selected['n_cpu_moe'], 40)
        self.assertEqual(selected['gpu_layers'], 99)
        self.assertEqual(selected['runtime_path'], original['runtime_path'])
        with self.assertRaisesRegex(ValueError, '131,072'):
            agent.remote_secondary_reasoning_preset(original, 131073)

    def test_stale_request_lock_only_clears_when_worker_idle(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ('a' * 32 + '.json')
            lock = path.with_suffix('.request-lock')
            lock.write_text(json.dumps({'pid': 99999999, 'created': 0}))
            with patch.object(agent, 'loaded', return_value=[{'state': 'processing'}]):
                with self.assertRaisesRegex(RuntimeError, 'not confirmed idle'):
                    agent.clear_stale_request_lock(path, {'id': 'node'})
            self.assertTrue(lock.exists())
            with patch.object(agent, 'loaded', return_value=[{'state': 'idle'}]):
                agent.clear_stale_request_lock(path, {'id': 'node'})
            self.assertFalse(lock.exists())

    def test_live_request_lock_cannot_be_stolen(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ('a' * 32 + '.json')
            lock = path.with_suffix('.request-lock')
            lock.write_text(json.dumps({'pid': os.getpid(), 'created': agent.psutil.Process().create_time()}))
            with patch.object(agent, 'loaded') as loaded:
                with self.assertRaisesRegex(RuntimeError, 'request active'):
                    agent.clear_stale_request_lock(path, {'id': 'node'})
                loaded.assert_not_called()

    def test_close_recovers_when_original_profile_already_running(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            session_dir = root / 'state' / 'local-agent-sessions'
            session_dir.mkdir(parents=True)
            sid = 'a' * 32
            original = {'model_path': 'models/original.gguf', 'context_size': 4096}
            (root / 'config.json').write_text(json.dumps(original))
            (session_dir / (sid + '.json')).write_text(json.dumps({
                'id': sid, 'node': 'node', 'status': 'restore-required', 'original': original,
                'config': 'config.json', 'instance': 'node:old:1'}))
            (session_dir / 'node-node.lease').write_text(sid)
            deployment = {'state': 'idle', 'healthy': True, 'weight_file': 'original.gguf',
                          'configured_context': 4096, 'instance_id': 'node:new:2'}
            with patch.object(agent, 'R', root), patch.object(agent, 'S', session_dir), \
                 patch.object(agent, 'node_by_id', return_value={'id': 'node', 'config': 'config.json'}), \
                 patch.object(agent, 'loaded', return_value=[deployment]), \
                 patch.object(agent, 'shell_script') as shell:
                agent.close(SimpleNamespace(session=sid))
            shell.assert_not_called()
            self.assertFalse((session_dir / 'node-node.lease').exists())
            self.assertEqual(json.loads((session_dir / (sid + '.json')).read_text())['status'], 'closed')

    def test_busy_worker_refuses_activation_without_restart(self):
        node = {'id': 'node', 'config': 'config.json'}
        args = SimpleNamespace(agent='deep-reasoning', context='64k', node=None, activate=True,
                               project='project', parent=None)
        with patch.object(agent, 'nodes', return_value=[node]), \
             patch.object(agent, 'loaded', return_value=[{'state': 'processing'}]), \
             patch.object(agent, 'shell_script') as shell:
            with self.assertRaisesRegex(RuntimeError, 'busy'):
                agent.open_session(args)
        shell.assert_not_called()

    def test_close_restores_changed_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            session_dir = root / 'state' / 'local-agent-sessions'
            session_dir.mkdir(parents=True)
            sid = 'b' * 32
            original = {'model_path': 'models/original.gguf', 'context_size': 4096}
            (root / 'config.json').write_text(json.dumps({'model_path': 'models/activated.gguf',
                                                           'context_size': 65536}))
            (session_dir / (sid + '.json')).write_text(json.dumps({
                'id': sid, 'node': 'node', 'status': 'open', 'original': original,
                'config': 'config.json', 'instance': 'node:active:1'}))
            (session_dir / 'node-node.lease').write_text(sid)
            deployment = {'state': 'idle', 'healthy': True, 'weight_file': 'activated.gguf',
                          'configured_context': 65536, 'instance_id': 'node:active:1'}
            with patch.object(agent, 'R', root), patch.object(agent, 'S', session_dir), \
                 patch.object(agent, 'node_by_id', return_value={'id': 'node', 'config': 'config.json'}), \
                 patch.object(agent, 'loaded', return_value=[deployment]), \
                 patch.object(agent, 'shell_script') as shell, patch.object(agent, 'wait_ready') as ready:
                agent.close(SimpleNamespace(session=sid))
            self.assertEqual([call.args[0] for call in shell.call_args_list],
                             ['stop-model.ps1', 'start-model.ps1'])
            ready.assert_called_once()
            self.assertEqual(json.loads((root / 'config.json').read_text()), original)
            self.assertFalse((session_dir / 'node-node.lease').exists())

    def test_failed_activation_attempts_original_profile_recovery(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'profiles' / 'rtx3090').mkdir(parents=True)
            (root / 'models').mkdir()
            (root / 'runtime').mkdir()
            (root / 'models' / 'new.gguf').touch()
            (root / 'runtime' / 'llama-server.exe').touch()
            original = {'model_path': 'models/old.gguf', 'context_size': 4096}
            preset = {'node_id': 'node', 'host': '127.0.0.1', 'model_path': 'models/new.gguf',
                      'runtime_path': 'runtime/llama-server.exe', 'context_size': 65536}
            (root / 'config.json').write_text(json.dumps(original))
            (root / 'profiles' / 'rtx3090' / 'qwen36-64k.json').write_text(json.dumps(preset))
            args = SimpleNamespace(agent='deep-reasoning', context='64k', node=None, activate=True,
                                   project='project', parent=None)
            node = {'id': 'node', 'config': 'config.json'}
            active = {'state': 'idle', 'instance_id': 'node:1:2', 'deployment_id': 'node:gpu-llama'}
            with patch.object(agent, 'R', root), patch.object(agent, 'S', root / 'state' / 'local-agent-sessions'), \
                 patch.object(agent, 'route', return_value={'profile': 'profiles/rtx3090/qwen36-64k.json', 'model': 'new'}), \
                 patch.object(agent, 'nodes', return_value=[node]), patch.object(agent, 'loaded', return_value=[active]), \
                 patch.object(agent, 'shell_script'), patch.object(agent, 'wait_ready', side_effect=TimeoutError('load failed')), \
                 patch.object(agent, 'close') as close:
                with self.assertRaisesRegex(RuntimeError, 'Original profile restored'):
                    agent.open_session(args)
                close.assert_called_once()
                sid = close.call_args.args[0].session
                record = json.loads((root / 'state' / 'local-agent-sessions' / (sid + '.json')).read_text())
                self.assertEqual(record['status'], 'restore-required')
                self.assertEqual(record['original'], original)

    def test_denied_config_write_does_not_stop_worker(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'profiles' / 'rtx3090').mkdir(parents=True)
            (root / 'models').mkdir()
            (root / 'runtime').mkdir()
            (root / 'models' / 'new.gguf').touch()
            (root / 'runtime' / 'llama-server.exe').touch()
            original = {'model_path': 'models/old.gguf', 'context_size': 4096}
            preset = {'node_id': 'node', 'host': '127.0.0.1', 'model_path': 'models/new.gguf',
                      'runtime_path': 'runtime/llama-server.exe', 'context_size': 65536}
            (root / 'config.json').write_text(json.dumps(original))
            (root / 'profiles' / 'rtx3090' / 'qwen36-64k.json').write_text(json.dumps(preset))
            args = SimpleNamespace(agent='deep-reasoning', context='64k', node=None, activate=True,
                                   project='project', parent=None)
            node = {'id': 'node', 'config': 'config.json'}
            active = {'state': 'idle', 'instance_id': 'node:1:2', 'deployment_id': 'node:gpu-llama'}
            with patch.object(agent, 'R', root), patch.object(agent, 'S', root / 'state' / 'local-agent-sessions'), \
                 patch.object(agent, 'route', return_value={'profile': 'profiles/rtx3090/qwen36-64k.json', 'model': 'new'}), \
                 patch.object(agent, 'nodes', return_value=[node]), patch.object(agent, 'loaded', return_value=[active]), \
                 patch.object(agent, 'preflight_config_write', side_effect=PermissionError('denied')), \
                 patch.object(agent, 'shell_script') as shell, patch.object(agent, 'close') as close:
                with self.assertRaisesRegex(RuntimeError, 'Original profile restored'):
                    agent.open_session(args)
            shell.assert_not_called()
            close.assert_called_once()
            self.assertEqual(json.loads((root / 'config.json').read_text()), original)

    def test_close_keep_loaded_skips_stop_start_and_leaves_config(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            session_dir = root / 'state' / 'local-agent-sessions'
            session_dir.mkdir(parents=True)
            sid = 'a' * 32
            original = {'model_path': 'models/original.gguf', 'context_size': 36864}
            activated = {'model_path': 'models/qwen36-256k.gguf', 'context_size': 262144}
            (root / 'config.json').write_text(json.dumps(activated))
            (session_dir / (sid + '.json')).write_text(json.dumps({
                'id': sid, 'node': 'node', 'status': 'open', 'original': original,
                'config': 'config.json', 'instance': 'node:active:1',
                'activated': str(root / 'profiles/rtx3090/qwen36-256k.json')}))
            (session_dir / 'node-node.lease').write_text(sid)
            deployment = {'state': 'idle', 'healthy': True, 'weight_file': 'qwen36-256k.gguf',
                          'configured_context': 262144, 'instance_id': 'node:active:1'}
            with patch.object(agent, 'R', root), patch.object(agent, 'S', session_dir), \
                 patch.object(agent, 'node_by_id', return_value={'id': 'node', 'config': 'config.json'}), \
                 patch.object(agent, 'loaded', return_value=[deployment]), \
                 patch.object(agent, 'shell_script') as shell, \
                 patch.object(agent, 'wait_ready') as ready:
                agent.close(SimpleNamespace(session=sid, keep_loaded=True))
            shell.assert_not_called()
            ready.assert_not_called()
            self.assertEqual(json.loads((root / 'config.json').read_text()), activated)
            self.assertFalse((session_dir / 'node-node.lease').exists())
            self.assertEqual(json.loads((session_dir / (sid + '.json')).read_text())['status'], 'closed')

    def test_close_keep_loaded_rejects_restore_required(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            session_dir = root / 'state' / 'local-agent-sessions'
            session_dir.mkdir(parents=True)
            sid = 'b' * 32
            original = {'model_path': 'models/original.gguf', 'context_size': 36864}
            changed = {'model_path': 'models/changed.gguf', 'context_size': 65536}
            (root / 'config.json').write_text(json.dumps(changed))
            (session_dir / (sid + '.json')).write_text(json.dumps({
                'id': sid, 'node': 'node', 'status': 'restore-required', 'original': original,
                'config': 'config.json', 'instance': 'node:old:1'}))
            (session_dir / 'node-node.lease').write_text(sid)
            deployment = {'state': 'idle', 'healthy': True, 'weight_file': 'changed.gguf',
                          'configured_context': 65536, 'instance_id': 'node:changed:2'}
            with patch.object(agent, 'R', root), patch.object(agent, 'S', session_dir), \
                 patch.object(agent, 'node_by_id', return_value={'id': 'node', 'config': 'config.json'}), \
                 patch.object(agent, 'loaded', return_value=[deployment]), \
                 patch.object(agent, 'shell_script') as shell, \
                 patch.object(agent, 'wait_ready') as ready:
                with self.assertRaisesRegex(RuntimeError, 'only valid for an open primary session'):
                    agent.close(SimpleNamespace(session=sid, keep_loaded=True))
            shell.assert_not_called()
            ready.assert_not_called()
            self.assertEqual(json.loads((root / 'config.json').read_text()), changed)
            self.assertEqual(json.loads((session_dir / (sid + '.json')).read_text())['status'], 'restore-required')

    def test_close_keep_loaded_skips_remote_unload(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            session_dir = root / 'state' / 'local-agent-sessions'
            session_dir.mkdir(parents=True)
            sid = 'c' * 32
            original = {'model_path': 'models/remote.gguf', 'context_size': 8192}
            (session_dir / (sid + '.json')).write_text(json.dumps({
                'id': sid, 'node': 'secondary', 'status': 'open', 'original': original,
                'config': 'remote.json', 'instance': 'node:old:1',
                'activated': 'secondary-fast-chat'}))
            (session_dir / 'node-secondary.lease').write_text(sid)
            deployment = {'state': 'idle', 'healthy': True, 'weight_file': 'fast-chat-64k.gguf',
                          'configured_context': 69632, 'instance_id': 'node:fast-chat:3'}
            with patch.object(agent, 'R', root), patch.object(agent, 'S', session_dir), \
                 patch.object(agent, 'node_by_id', return_value={'id': 'secondary', 'ssh': {'host': 'remote'}, 'config': 'remote.json'}), \
                 patch.object(agent, 'loaded', return_value=[deployment]), \
                 patch.object(agent, 'remote_unload') as unload:
                with self.assertRaisesRegex(RuntimeError, 'only valid for an open primary session'):
                    agent.close(SimpleNamespace(session=sid, keep_loaded=True))
            unload.assert_not_called()
            self.assertTrue((session_dir / 'node-secondary.lease').exists())
            self.assertEqual(json.loads((session_dir / (sid + '.json')).read_text())['status'], 'open')


if __name__ == '__main__':
    unittest.main()
