import http.client
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

from dashboard import inventory, server
from gateway import request_lifecycle, runtime_adapters

ROOT = Path(__file__).resolve().parents[1]


class ReportingTests(unittest.TestCase):
    def test_operator_cli_uses_authenticated_control_route(self):
        spec = importlib.util.spec_from_file_location('contention_cli', ROOT / 'scripts/cluster-admin.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        with patch.object(cli, 'request', return_value={'active': [], 'recent_errors': []}) as call, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(['request-status']), 0)
        call.assert_called_once_with('/control/request-status')

    def test_dashboard_status_endpoint_carries_operational_error(self):
        value = {'available': True, 'active': [], 'recent_errors': [
            {'alias': 'chat', 'code': 'insufficient_vram', 'message': 'Close other GPU applications'}]}
        app = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        thread = threading.Thread(target=app.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(inventory, 'request_status', return_value=value):
                connection = http.client.HTTPConnection(*app.server_address, timeout=2)
                connection.request('GET', '/api/request-status', headers={'Host': '127.0.0.1:8020'})
                reply = connection.getresponse()
                self.assertEqual(reply.status, 200)
                self.assertEqual(json.loads(reply.read()), value)
                connection.close()
        finally:
            app.shutdown()
            app.server_close()
            thread.join(timeout=2)

    def test_status_reads_are_coalesced_and_outages_are_explicit(self):
        opener = SimpleNamespace(open=lambda *_args, **_kwargs: io.BytesIO(b'{"active":[],"recent_errors":[]}'))
        with patch.object(inventory, '_STATUS_CACHE', {'until': 0, 'value': None}), \
             patch.object(inventory.manager, 'key', return_value='synthetic'), \
             patch.object(inventory.urllib.request, 'build_opener', return_value=opener) as build:
            self.assertTrue(inventory.request_status()['available'])
            self.assertTrue(inventory.request_status()['available'])
            self.assertEqual(build.call_count, 1)
        with patch.object(inventory, '_STATUS_CACHE', {'until': 0, 'value': None}), \
             patch.object(inventory.manager, 'key', return_value='synthetic'), \
             patch.object(inventory.urllib.request, 'build_opener', side_effect=OSError('offline')):
            self.assertFalse(inventory.request_status()['available'])

    def test_progress_contains_counters_not_prompt_text(self):
        slots = [{'id': 0, 'id_task': 1, 'is_processing': True,
                  'n_prompt_tokens_processed': 128, 'prompt': 'PRIVATE',
                  'next_token': [{'n_decoded': 2, 'text': 'PRIVATE'}]}]
        io_adapter = SimpleNamespace(request=lambda *_args, **_kwargs: slots)
        runtime = runtime_adapters.LlamaRuntime()
        first = runtime.progress({}, io_adapter)
        self.assertNotIn('PRIVATE', repr(first))
        slots[0]['n_prompt_tokens_processed'] = 256
        self.assertNotEqual(first, runtime.progress({}, io_adapter))

    def test_questwend_health_logging_does_not_count_as_progress(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / 'logs/deployments/test/model.stderr.log'
            log.parent.mkdir(parents=True)
            log.write_text('[12:00:00] prefill 10/100 (10%) 4 tok/s\n')
            runtime = runtime_adapters.QuestWendRuntime()
            row = {'node': 'primary', 'deployment_id': 'test'}
            io_adapter = SimpleNamespace(root=Path(folder))
            first = runtime.progress(row, io_adapter)
            with log.open('a') as stream:
                stream.write('GET /health 200\n')
            self.assertEqual(first, runtime.progress(row, io_adapter))
            with log.open('a') as stream:
                stream.write('[12:00:10] prefill 20/100 (20%) 4 tok/s\n')
            self.assertNotEqual(first, runtime.progress(row, io_adapter))

    def test_limits_are_installation_settings_and_can_disable_watchdog(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'state').mkdir()
            (root / 'state/request-limits.json').write_text('{"inference_stall_seconds":0}')
            self.assertEqual(request_lifecycle.limits(root)['inference_stall_seconds'], 0)
            (root / 'state/request-limits.json').write_text('{"inference_stall_seconds":true}')
            with self.assertRaises(ValueError):
                request_lifecycle.limits(root)

    @unittest.skipUnless(shutil.which('node'), 'Node needed for browser renderer contract')
    def test_browser_warns_and_clears_without_inserting_html(self):
        source = (ROOT / 'web/dashboard.js').read_text(encoding='utf-8')
        renderer = source[source.index('function renderRequestStatus('):source.index('let requestStatusPending=')]
        script = r'''
const assert=require('node:assert/strict');
const box={children:[],hidden:true,replaceChildren(){this.children=[]},append(...items){this.children.push(...items)}};
const $=()=>box,when=()=>"now",el=(tag,style,text)=>({tag,text});
'''+renderer+r'''
renderRequestStatus({available:true,recent_errors:[{alias:'<img onerror=alert(1)>',message:'Close other GPU applications',code:'insufficient_vram',at_ms:1}]});
assert.equal(box.hidden,false);assert.ok(box.children.some(node=>node.text.includes('Close other GPU')));
assert.ok(box.children.every(node=>['p','strong'].includes(node.tag)));
renderRequestStatus({available:true,active:[],recent_errors:[]});assert.equal(box.hidden,true);
renderRequestStatus({available:true,active:[{alias:'chat',client:'world-builder',phase:'waiting_for_slot',elapsed_seconds:400,no_progress_seconds:400}]});
assert.equal(box.hidden,false);assert.ok(box.children.some(node=>node.text.includes('no queue timeout')));
assert.ok(!box.children.some(node=>node.text.includes('without observable progress')));
renderRequestStatus({available:false});assert.equal(box.hidden,false);assert.match(box.children[0].text,/unavailable/);
'''
        result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
