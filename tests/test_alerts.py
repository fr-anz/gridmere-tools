import json
import random
import socket
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from gridmere_fisher.alerts import (SafetyWatchdog, format_webhook_request, notify_webhook_async,
                       send_webhook)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.received = self.headers, self.rfile.read(int(self.headers['Content-Length']))
        self.send_response(403 if self.path == '/fail' else 204)
        self.end_headers()

    def log_message(self, *args):
        pass


class WebhookTests(unittest.TestCase):
    def test_delivery(self):
        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            local = f'http://127.0.0.1:{server.server_port}'
            worker = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
            worker.start()
            try:
                def loopback(request, timeout):
                    request.full_url = local + request.selector
                    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                        request, timeout=timeout)

                with patch('urllib.request.urlopen', side_effect=loopback):
                    for host in ('discord.com', 'discordapp.com'):
                        url = f'https://{host}/api/webhooks/123/token'
                        self.assertTrue(send_webhook(url, 'Fish', 'Bite')[0])
                        headers, body = server.received
                        self.assertEqual(headers['Content-Type'], 'application/json')
                        self.assertEqual(json.loads(body), {'content': '**Fish**\nBite'})
                    for url in ('https://ntfy.sh/topic', local + '/ntfy/topic', 'ntfy://example.org/topic'):
                        self.assertTrue(send_webhook(url, 'Fish', '🐟')[0])
                        headers, body = server.received
                        self.assertEqual(headers['Title'], 'Fish')
                        self.assertEqual(headers['Priority'], 'high')
                        self.assertEqual(body.decode(), '🐟')
                    self.assertTrue(send_webhook(local, 'Fish', 'Done', 'info')[0])
                    headers, body = server.received
                    self.assertEqual(headers['Content-Type'], 'application/json')
                    self.assertEqual(json.loads(body), dict(title='Fish', message='Done', level='info'))
                    self.assertEqual(send_webhook(local + '/fail', 'Fish', 'Done'), (False, 'HTTP 403'))
            finally:
                server.shutdown()
                worker.join()

    def test_explicit_ntfy(self):
        req = format_webhook_request('https://example.org/topic', 'Fish', 'Done',
                                     'info', webhook_kind='ntfy')
        self.assertEqual(req.data, b'Done')
        self.assertFalse(req.has_header('Priority'))
        self.assertEqual(format_webhook_request('ntfy://example.org/topic', '', '').type, 'https')

    def test_failure(self):
        for url in ('file:///tmp/test', 'invalid', 'https://'):
            with self.assertRaises(ValueError):
                format_webhook_request(url, 'Fish', 'Done')
            self.assertFalse(send_webhook(url, 'Fish', 'Done')[0])
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            url = f'http://127.0.0.1:{sock.getsockname()[1]}'
            self.assertFalse(send_webhook(url, 'Fish', 'Done', timeout=1)[0])

    def test_async_failure(self):
        logged = threading.Event()
        messages = []

        def log(message):
            messages.append(message)
            logged.set()

        notify_webhook_async('invalid', 'Fish', 'Done', log=log)
        self.assertTrue(logged.wait(2))
        self.assertIn('failed', messages[0])


class WatchdogTests(unittest.TestCase):
    def test_disabled(self):
        for cfg in ({}, {'break_every_minutes': 1}, {'break_duration_minutes': 1}):
            dog = SafetyWatchdog(cfg)
            self.assertIsNone(dog.check_stop(99999, 99999, 99999, 99999))
            self.assertIsNone(dog.check_break(99999, 99999))
            self.assertFalse(dog.on_break)

    def test_limits(self):
        for key, limit, reason in [('max_no_bite_timeouts', 3, 'no-bite'),
                                   ('max_session_minutes', 1.5, 'time limit'),
                                   ('max_session_catches', 5, 'catch'),
                                   ('max_session_coins', 10, 'coin')]:
            with self.subTest(key=key):
                dog = SafetyWatchdog({key: limit})
                self.assertIsNone(dog.check_stop(89, 4, 9, 2))
                self.assertIn(reason, dog.check_stop(90, 5, 10, 3))

    def test_break_cycle(self):
        dog = SafetyWatchdog({'break_every_minutes': 10, 'break_duration_minutes': 2},
                             random.Random(0))
        rng = random.Random(0)
        start = 600 * rng.uniform(.8, 1.2)
        self.assertIsNone(dog.check_break(start - 1, 999))
        dur = 2 * rng.uniform(.8, 1.2)
        self.assertEqual(dog.check_break(start, 1000), ('pause', f'Taking a {dur:.1f} min break.'))
        self.assertTrue(dog.on_break)
        end = 1000 + dur * 60
        self.assertIsNone(dog.check_break(start, end - 1))
        self.assertEqual(dog.check_break(start, end), ('resume', 'Auto-break finished - resuming.'))
        self.assertFalse(dog.on_break)
        self.assertAlmostEqual(dog.next_break_at, start + 600 * rng.uniform(.8, 1.2))
        self.assertIsNone(dog.check_break(start, end + 1))
