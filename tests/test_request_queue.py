"""Admission fairness and named credential boundaries without model hardware."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from gateway import client_keys, request_queue, server


class QueueTests(unittest.TestCase):
    def test_hundred_request_backlog_does_not_starve_other_clients(self):
        a = [request_queue.Ticket('synthetic-gpu', 'a') for _ in range(100)]
        b = [request_queue.Ticket('synthetic-gpu', 'b') for _ in range(2)]
        c = [request_queue.Ticket('synthetic-gpu', 'c') for _ in range(2)]
        self.addCleanup(lambda: [ticket.close() for ticket in a + b + c])
        for ticket in (a[0], b[0], c[0], a[1], b[1], c[1], *a[2:]):
            self.assertTrue(ticket.ready())
            ticket.close(admitted=True)
        self.assertNotIn('synthetic-gpu', [row['resource_group'] for row in request_queue.snapshot()])

    def test_cancelled_head_and_client_are_removed_without_skipping_others(self):
        a1 = request_queue.Ticket('cancel-gpu', 'a')
        a2 = request_queue.Ticket('cancel-gpu', 'a')
        b = request_queue.Ticket('cancel-gpu', 'b')
        self.addCleanup(lambda: [ticket.close() for ticket in (a1, a2, b)])
        a1.close()
        self.assertTrue(a2.ready())
        a2.close()
        self.assertTrue(b.ready())
        self.assertFalse(a1.ready())

    def test_independent_resource_groups_can_admit_in_parallel(self):
        a = request_queue.Ticket('first-gpu', 'a')
        b = request_queue.Ticket('second-gpu', 'b')
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        self.assertTrue(a.ready())
        self.assertTrue(b.ready())


class KeyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_sqlite_has_hash_only_listing_has_no_hash_and_revoke_is_immediate(self):
        issued = client_keys.issue(self.root, 'world-builder')
        token = issued['key']
        self.assertEqual(client_keys.authenticate(self.root, token), 'world-builder')
        data = (self.root / 'state/control.sqlite3').read_bytes()
        self.assertNotIn(token.encode(), data)
        listing = client_keys.listing(self.root)
        self.assertNotIn(token, repr(listing))
        self.assertNotIn('sha256', repr(listing))
        client_keys.revoke(self.root, 'world-builder')
        self.assertIsNone(client_keys.authenticate(self.root, token))
        second = client_keys.issue(self.root, 'world-builder')
        self.assertNotEqual(second['key'], token)
        self.assertIsNone(client_keys.authenticate(self.root, token))
        self.assertEqual(client_keys.authenticate(self.root, second['key']), 'world-builder')

    def test_invalid_names_and_accidental_rotation_are_rejected(self):
        for name in (None, '', 'a', '../secret', 'gateway-internal', 'a'*65):
            with self.subTest(name=name), self.assertRaises(ValueError):
                client_keys.issue(self.root, name)
        client_keys.issue(self.root, 'web-app')
        with self.assertRaisesRegex(ValueError, 'revoke'):
            client_keys.issue(self.root, 'web-app')

    def test_http_identity_comes_from_key_not_spoofed_header(self):
        token = client_keys.issue(self.root, 'world-builder')['key']
        app = server.GatewayHTTPServer(('127.0.0.1', 0), server.Handler)
        thread = threading.Thread(target=app.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(app.server_close)
        self.addCleanup(app.shutdown)
        with patch.object(server.manager, 'ROOT', self.root), patch.object(server.manager, 'key', return_value='internal-test-key'):
            for key, status, expected in ((token, 200, 'world-builder'), ('bad-key', 401, None)):
                connection = http.client.HTTPConnection(*app.server_address, timeout=3)
                connection.request('GET', '/v1/client', headers={'Authorization': 'Bearer '+key,
                                   'X-Atrium-Client': 'pretend-to-be-someone-else'})
                response = connection.getresponse()
                body = json.loads(response.read())
                connection.close()
                self.assertEqual(response.status, status)
                if expected:
                    self.assertEqual(body['name'], expected)
                    self.assertIsNone(body['queue_timeout_seconds'])
            connection = http.client.HTTPConnection(*app.server_address, timeout=3)
            connection.request('GET', '/internal/control/clients', headers={'Authorization': 'Bearer '+token})
            response = connection.getresponse()
            self.assertEqual(response.status, 401)
            response.read()
            connection.close()
