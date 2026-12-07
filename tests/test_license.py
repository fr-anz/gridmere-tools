"""Client-side licensing, HWID, frozen packaging, and build script tests."""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_windows  # noqa: E402
import gm_build_config  # noqa: E402
import gm_config  # noqa: E402
import gm_license  # noqa: E402


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _signed_resp(key_hash, hwid, nonce, exp=None, iat=None, sig=b'0' * 64):
    now = int(time.time())
    payload = json.dumps({
        'key_hash': key_hash,
        'hwid': hwid,
        'nonce': nonce,
        'iat': now if iat is None else iat,
        'exp': (now + 3600) if exp is None else exp,
    }).encode('utf-8')
    return {'ok': True, 'payload': _b64url(payload), 'sig': _b64url(sig)}


class LicenseHelpers(unittest.TestCase):
    def test_machine_id_is_stable_sha256(self):
        a = gm_license.machine_id()
        b = gm_license.machine_id()
        self.assertEqual(a, b)
        self.assertEqual(len(a), 64)
        int(a, 16)

    def test_normalize_and_hash(self):
        self.assertEqual(gm_license.normalize_key(' gmf-ab23-cd45-ef67 '), 'GMF-AB23-CD45-EF67')
        self.assertEqual(gm_license.key_hash('gmf-ab23-cd45-ef67'), gm_license.key_hash('GMF-AB23-CD45-EF67'))

    def test_verify_signed_response_checks_claims_and_fails_closed(self):
        kh = gm_license.key_hash('GMF-TEST-1234-5678')
        hwid = 'a' * 64
        nonce = 'n' * 32
        good = _signed_resp(kh, hwid, nonce)

        # Valid when public key check is explicitly bypassed in unit test (non-required build)
        claims = gm_license.verify_signed_response(good, kh, hwid, nonce, public_key='')
        self.assertEqual(claims['hwid'], hwid)

        # Fail closed if LICENSE_REQUIRED is True and public_key is empty
        with mock.patch.object(gm_build_config, 'LICENSE_REQUIRED', True):
            with self.assertRaises(gm_license.LicenseError):
                gm_license.verify_signed_response(good, kh, hwid, nonce, public_key='')

        # Reject wrong HWID, wrong nonce, wrong key_hash, expired token, future iat
        for bad in (
            _signed_resp(kh, 'b' * 64, nonce),
            _signed_resp(kh, hwid, 'x' * 32),
            _signed_resp('c' * 64, hwid, nonce),
            _signed_resp(kh, hwid, nonce, exp=int(time.time()) - 10),
            _signed_resp(kh, hwid, nonce, iat=int(time.time()) + 600),
        ):
            with self.assertRaises(gm_license.LicenseError):
                gm_license.verify_signed_response(bad, kh, hwid, nonce, public_key='')


class LicenseHttpFlow(unittest.TestCase):
    def setUp(self):
        self.state = {
            'key': 'GMF-2345-6789-ABCD',
            'status': 'unused',
            'hwid': None,
        }
        state = self.state

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get('content-length', '0'))
                body = json.loads(self.rfile.read(length).decode('utf-8'))
                key = gm_license.normalize_key(body.get('key'))
                hwid = body.get('hwid')
                nonce = body.get('nonce')
                if key != state['key']:
                    self._reply(404, {'ok': False, 'error': 'Invalid license key.'})
                    return
                if state['status'] == 'revoked':
                    self._reply(403, {'ok': False, 'error': 'This license key has been revoked.'})
                    return
                if self.path == '/api/activate':
                    if state['status'] == 'unused':
                        state['status'] = 'redeemed'
                        state['hwid'] = hwid
                    elif state['hwid'] != hwid:
                        self._reply(403, {'ok': False, 'error': 'Already redeemed on another machine.'})
                        return
                    self._reply(200, _signed_resp(gm_license.key_hash(key), hwid, nonce))
                    return
                if self.path == '/api/verify':
                    if state['status'] != 'redeemed' or state['hwid'] != hwid:
                        self._reply(403, {'ok': False, 'error': 'Bound to another machine.'})
                        return
                    self._reply(200, _signed_resp(gm_license.key_hash(key), hwid, nonce))
                    return
                self._reply(404, {'ok': False, 'error': 'Not found.'})

            def _reply(self, code, obj):
                raw = json.dumps(obj).encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_activate_verify_second_machine_and_revoke(self):
        hwid_a, hwid_b = '1' * 64, '2' * 64
        with tempfile.TemporaryDirectory() as tmp:
            lic_path = Path(tmp) / 'license.json'

            # Activate on PC A
            claims = gm_license.activate(self.state['key'], api_url=self.url, public_key='',
                                         path=lic_path, hwid=hwid_a)
            self.assertEqual(claims['hwid'], hwid_a)
            self.assertEqual(gm_license.load_saved_key(lic_path), self.state['key'])

            # Verify saved key on PC A passes
            ok, _ = gm_license.verify_saved(api_url=self.url, public_key='', path=lic_path, hwid=hwid_a)
            self.assertTrue(ok)

            # Second PC cannot redeem the same key
            with self.assertRaises(gm_license.LicenseError) as ctx:
                gm_license.activate(self.state['key'], api_url=self.url, public_key='',
                                    path=lic_path, hwid=hwid_b)
            self.assertIn('another machine', str(ctx.exception).lower())

            # Revoking key immediately fails verification on PC A
            self.state['status'] = 'revoked'
            ok, msg = gm_license.verify_saved(api_url=self.url, public_key='', path=lic_path, hwid=hwid_a)
            self.assertFalse(ok)
            self.assertIn('revoked', msg.lower())


class PackagingAndFrozenSupport(unittest.TestCase):
    def test_frozen_resource_dir_and_runner_command(self):
        with mock.patch.object(sys, 'frozen', True, create=True), \
             mock.patch.object(sys, '_MEIPASS', '/tmp/bundle', create=True):
            self.assertTrue(gm_config.is_frozen())
            self.assertEqual(gm_config.resource_dir(), Path('/tmp/bundle'))
            self.assertEqual(gm_config.runner_command(), [sys.executable, '--runner'])

    def test_build_windows_command_and_config_rendering(self):
        cmd_nuitka = build_windows.build_command('nuitka', 'dist')
        self.assertIn('--onefile', cmd_nuitka)
        self.assertIn('--windows-console-mode=disable', cmd_nuitka)
        self.assertIn('--include-module=gm_license', cmd_nuitka)
        self.assertIn('--include-data-dir=sprites=sprites', cmd_nuitka)

        cmd_pyi = build_windows.build_command('pyinstaller', 'dist')
        self.assertIn('--onefile', cmd_pyi)
        self.assertIn('--noconsole', cmd_pyi)

        rendered = build_windows.render_build_config(True, 'https://example.workers.dev/', 'PUBKEY123')
        self.assertIn('LICENSE_REQUIRED = True', rendered)
        self.assertIn("LICENSE_API_URL = 'https://example.workers.dev'", rendered)
        self.assertIn("LICENSE_PUBLIC_KEY = 'PUBKEY123'", rendered)

        self.assertEqual(build_windows.main(['--no-license', '--dry-run']), 0)

    def test_runner_blocks_when_licensing_enabled_without_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(**{'XDG_CONFIG_HOME': tmp, 'GMF_LICENSE_API_URL': 'http://127.0.0.1:1'},
                       PATH=subprocess.os.environ.get('PATH', ''))
            proc = subprocess.run(
                [sys.executable, 'gridmere_fisher.py', '--runner'],
                cwd=Path(__file__).resolve().parents[1],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn('License check failed', proc.stdout)


if __name__ == '__main__':
    unittest.main()
