"""Real loopback sockets reproduce abandoned prefills without a GPU."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import select
import socket
import threading
import time
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from gateway import manager, registry, request_lifecycle, request_queue, client_keys, server


class Backend(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        value = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.received.append(value['messages'][0]['content'])
        self.server.entered.set()
        if self.server.disconnect:
            return
        if self.server.streaming:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
        if self.server.heartbeats:
            try:
                while True:
                    if select.select([self.connection], [], [], .03)[0] and self.connection.recv(1) == b'':
                        self.server.cancelled.set()
                        return
                    self.wfile.write(b'data: {"choices":[{"delta":{}}]}\n\n')
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                self.server.cancelled.set()
                return
        if value['messages'][0]['content'] == 'a0' and getattr(self.server, 'hold_first', None):
            self.server.hold_first.wait(5)
        if self.server.delay:
            time.sleep(self.server.delay)
            body = b'{"choices":[{"message":{"content":"ok"}}]}'
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.connection.settimeout(3)
            if self.connection.recv(1) == b'':
                self.server.cancelled.set()


class CancellationTests(unittest.TestCase):
    def setUp(self):
        self.backend = ThreadingHTTPServer(('127.0.0.1', 0), Backend)
        self.backend.entered = threading.Event()
        self.backend.cancelled = threading.Event()
        self.backend.delay = 0
        self.backend.streaming = False
        self.backend.heartbeats = False
        self.backend.disconnect = False
        self.backend.received = []
        self.gateway = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        for httpd in (self.gateway, self.backend):
            httpd.daemon_threads = True
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            self.addCleanup(httpd.server_close)
            self.addCleanup(httpd.shutdown)
        self.name = 'cancellation-test-worker'
        self.routes = {'aliases': {'chat': {'deployment': self.name}}, 'deployments': {
            self.name: {'node': 'primary', 'manager': 'local', 'model': 'synthetic',
                        'resource_group': 'cancellation-test-group',
                        'base_url': f'http://127.0.0.1:{self.backend.server_port}'}}}
        manager.ACTIVE[self.name] = 0
        self.addCleanup(manager.ACTIVE.pop, self.name, None)
        for mock in (patch.object(manager, 'key', return_value='test-key'),
                     patch.object(registry, 'load', return_value=self.routes),
                     patch.object(manager, 'ready', return_value=True),
                     patch.object(manager.admission, 'available_mb', return_value=4096),
                     patch.object(manager, 'ensure', return_value={'ready': True})):
            mock.start()
            self.addCleanup(mock.stop)

    def connect(self, stream=False, *, key='test-key', content='synthetic'):
        client = http.client.HTTPConnection('127.0.0.1', self.gateway.server_port, timeout=3)
        self.addCleanup(client.close)
        client.request('POST', '/v1/chat/completions',
                       json.dumps({'model': 'chat', 'stream': stream, 'messages': [{'role': 'user', 'content': content}]}),
                       {'Authorization': 'Bearer '+key, 'Content-Type': 'application/json'})
        return client

    def wait_released(self):
        deadline = time.monotonic() + 2
        while manager.ACTIVE[self.name] and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertEqual(manager.ACTIVE[self.name], 0)

    def test_disconnect_during_silent_prefill_cancels_backend_and_releases_claim(self):
        client = self.connect()
        self.assertTrue(self.backend.entered.wait(2))
        self.assertEqual(manager.ACTIVE[self.name], 1)
        client.close()
        self.assertTrue(self.backend.cancelled.wait(2), 'Backend was left doing abandoned work')
        self.wait_released()

    def test_connected_client_can_wait_for_prefill_without_losing_work(self):
        self.backend.delay = .4
        client = self.connect()
        response = client.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.read())['choices'][0]['message']['content'], 'ok')
        self.assertFalse(self.backend.cancelled.is_set())
        self.wait_released()

    def test_disconnect_during_silent_stream_cancels_backend(self):
        self.backend.streaming = True
        client = self.connect(stream=True)
        response = client.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(manager.ACTIVE[self.name], 1)
        response.close()
        client.close()
        self.assertTrue(self.backend.cancelled.wait(2))
        self.wait_released()

    def test_resource_lock_wait_does_not_expire_a_valid_queued_request(self):
        self.backend.delay = .1
        settings = {'inference_stall_seconds': .2, 'progress_poll_seconds': .02}
        lock = manager._group('cancellation-test-group')
        with patch.object(request_lifecycle, 'limits', return_value=settings):
            with lock:
                client = self.connect()
                time.sleep(.5)
                self.assertFalse(self.backend.entered.is_set())
            response = client.getresponse()
            self.assertEqual(response.status, 200)
            response.read()
        self.wait_released()

    def test_disconnect_while_waiting_for_lock_never_starts_backend(self):
        lock = manager._group('cancellation-test-group')
        with lock:
            client = self.connect()
            time.sleep(.15)
            client.close()
            time.sleep(.25)
        time.sleep(.2)
        self.assertFalse(self.backend.entered.is_set())
        self.wait_released()

    def test_stalled_prefill_returns_504_and_releases_resources(self):
        settings = {'inference_stall_seconds': .2, 'progress_poll_seconds': .02}
        with patch.object(request_lifecycle, 'limits', return_value=settings):
            client = self.connect()
            response = client.getresponse()
            self.assertEqual(response.status, 504)
            self.assertEqual(response.getheader('Retry-After'), '10')
            self.assertEqual(json.loads(response.read())['error']['code'], 'inference_stalled')
        self.assertTrue(self.backend.cancelled.wait(2))
        self.wait_released()

    def test_empty_stream_keepalives_do_not_hide_a_stall(self):
        self.backend.streaming = self.backend.heartbeats = True
        settings = {'inference_stall_seconds': .25, 'progress_poll_seconds': .02}
        with patch.object(request_lifecycle, 'limits', return_value=settings):
            response = self.connect(stream=True).getresponse()
            self.assertEqual(response.status, 200)
            body = response.read().decode()
            events = [json.loads(line[6:]) for line in body.splitlines()
                      if line.startswith('data: ') and line != 'data: [DONE]']
            errors = [event['error'] for event in events if 'error' in event]
            self.assertEqual(errors[0]['code'], 'inference_stalled')
            self.assertIn('data: [DONE]', body)
        self.wait_released()

    def test_prefill_progress_allows_a_request_longer_than_stall_limit(self):
        self.backend.delay = .6
        settings = {'inference_stall_seconds': .2, 'progress_poll_seconds': .02}
        with patch.object(request_lifecycle, 'limits', return_value=settings), \
             patch('gateway.runtime_adapters.LlamaRuntime.progress', side_effect=lambda *_: int(time.monotonic() * 20)):
            response = self.connect().getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read())['choices'][0]['message']['content'], 'ok')
        self.wait_released()

    def test_known_gpu_shortage_returns_structured_503(self):
        error = request_lifecycle.ResourceWaitTimeout('GPU needs 8,000 MiB; close other applications', code='insufficient_vram')
        with patch.object(manager, 'ensure', side_effect=error):
            response = self.connect().getresponse()
            self.assertEqual(response.status, 503)
            self.assertEqual(json.loads(response.read())['error']['code'], 'insufficient_vram')
        self.assertFalse(self.backend.entered.is_set())
        self.wait_released()

    def test_dashboard_error_history_never_keeps_exception_content(self):
        with patch.object(request_lifecycle, '_ERRORS', __import__('collections').deque(maxlen=32)):
            for _ in range(40):
                request_lifecycle.record_error('chat', request_lifecycle.ResourceWaitTimeout('PRIVATE PROMPT OR KEY'))
            report = request_lifecycle.snapshot()
            self.assertEqual(len(report['recent_errors']), 32)
            self.assertNotIn('PRIVATE', json.dumps(report))
            self.assertEqual(report['recent_errors'][0]['code'], 'resource_busy')

    def test_full_slot_waits_past_watchdog_then_runs_without_503(self):
        self.backend.delay = .5
        settings = {'inference_stall_seconds': .2, 'progress_poll_seconds': .02}
        with patch('gateway.runtime_adapters.LlamaRuntime.capacity', return_value=1), \
             patch.object(request_lifecycle, 'limits', return_value=settings), \
             patch('gateway.runtime_adapters.LlamaRuntime.progress', side_effect=lambda *_: int(time.monotonic()*20)):
            first = self.connect()
            self.assertTrue(self.backend.entered.wait(2))
            second = self.connect()
            time.sleep(.3)
            self.assertEqual(manager.ACTIVE[self.name], 1)
            for client in (first, second):
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                response.read()
        self.wait_released()

    def test_worker_disconnect_is_reported_instead_of_mistaken_for_client_cancellation(self):
        self.backend.disconnect = True
        response = self.connect().getresponse()
        self.assertEqual(response.status, 502)
        self.assertEqual(json.loads(response.read())['error']['code'], 'backend_unavailable')
        self.wait_released()

    def test_named_clients_rotate_through_one_real_http_slot(self):
        self.backend.delay = .1
        self.backend.hold_first = threading.Event()
        self.addCleanup(self.backend.hold_first.set)
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(manager, 'ROOT', Path(folder)), \
             patch('gateway.runtime_adapters.LlamaRuntime.capacity', return_value=1):
            a = client_keys.issue(Path(folder), 'world-builder')['key']
            b = client_keys.issue(Path(folder), 'other-app')['key']
            requests = [self.connect(key=a, content='a0')]
            self.assertTrue(self.backend.entered.wait(2))
            # Socket send order is not server admission order. Observe each ticket
            # while the first response is held, then verify FIFO and rotation.
            for n, (key, content) in enumerate([(a, 'a1'), (a, 'a2'), (a, 'a3'),
                                               (b, 'b0'), (b, 'b1')], 1):
                requests.append(self.connect(key=key, content=content))
                deadline = time.monotonic() + 2
                while sum(row['queued_requests'] for row in request_queue.snapshot()) < n and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertEqual(sum(row['queued_requests'] for row in request_queue.snapshot()), n)
            self.backend.hold_first.set()
            for client in requests:
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                response.read()
        self.assertLessEqual(self.backend.received.index('b0'), 2)
        self.assertLessEqual(self.backend.received.index('b1'), 4)
        self.assertEqual([row for row in self.backend.received if row.startswith('a')], ['a0','a1','a2','a3'])
        self.wait_released()

    def test_cancelled_queued_request_removes_its_ticket_without_starting(self):
        lock = manager._group('cancellation-test-group')
        with lock:
            client = self.connect()
            time.sleep(.15)
            client.close()
            time.sleep(.25)
        time.sleep(.2)
        self.assertFalse(self.backend.entered.is_set())
        self.assertNotIn('cancellation-test-group', [row['resource_group'] for row in request_queue.snapshot()])
