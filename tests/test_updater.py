"""Auto-updater manifest verification, streaming download + SHA-256, and swap script tests."""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_windows  # noqa: E402
import gm_build_config  # noqa: E402
import gm_updater  # noqa: E402


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _manifest_resp(version, download_url, sha256, notes='', mandatory=False):
    payload = json.dumps({
        'version': version,
        'download_url': download_url,
        'sha256': sha256,
        'notes': notes,
        'mandatory': mandatory,
        'published_at': 1700000000,
    }).encode('utf-8')
    return {'ok': True, 'available': True, 'payload': _b64url(payload), 'sig': _b64url(b'0' * 64)}


class UpdaterUnit(unittest.TestCase):
    def test_version_comparison(self):
        self.assertEqual(gm_updater.parse_version('v1.2.3'), (1, 2, 3))
        self.assertTrue(gm_updater.is_newer('1.0.1', '1.0.0'))
        self.assertTrue(gm_updater.is_newer('1.10.0', '1.2.9'))
        self.assertFalse(gm_updater.is_newer('1.0.0', '1.0.0'))
        self.assertFalse(gm_updater.is_newer('0.9.9', '1.0.0'))
        with self.assertRaises(ValueError):
            gm_updater.parse_version('1.2')

    def test_verify_manifest_validation_and_fail_closed(self):
        sha = 'a' * 64
        self.assertIsNone(gm_updater.verify_manifest({'ok': True, 'available': False}, public_key=''))

        good = _manifest_resp('1.2.0', 'https://cdn.example.com/app.exe', sha, 'New stuff', True)
        m = gm_updater.verify_manifest(good, public_key='')
        self.assertEqual(m['version'], '1.2.0')
        self.assertTrue(m['mandatory'])

        # Fail closed when LICENSE_REQUIRED is True and public key is missing
        with mock.patch.object(gm_build_config, 'LICENSE_REQUIRED', True):
            with self.assertRaises(gm_updater.UpdateError):
                gm_updater.verify_manifest(good, public_key='')
            # Non-HTTPS URL rejected when required
            http_bad = _manifest_resp('1.2.0', 'http://cdn.example.com/app.exe', sha)
            with mock.patch('gm_license.verify_ed25519'):
                with self.assertRaises(gm_updater.UpdateError):
                    gm_updater.verify_manifest(http_bad, public_key='FAKEPUB')

        # Bad sha256 or bad version rejected
        with self.assertRaises(gm_updater.UpdateError):
            gm_updater.verify_manifest(_manifest_resp('1.2.0', 'https://x.test/a.exe', 'bad'), public_key='')
        with self.assertRaises(gm_updater.UpdateError):
            gm_updater.verify_manifest(_manifest_resp('nope', 'https://x.test/a.exe', sha), public_key='')

    def test_render_windows_swap_script_escapes_percent_and_restarts(self):
        script = gm_updater.render_windows_swap_script(
            4321, r'C:\Users\100%Test\updates\new.exe', r'C:\Program Files\GridmereFisher.exe'
        )
        self.assertIn('set "PID=4321"', script)
        self.assertIn(r'C:\Users\100%%Test\updates\new.exe', script)
        self.assertIn('move /Y "%STAGED%" "%TARGET%"', script)
        self.assertIn('start "" "%TARGET%"', script)
        self.assertIn('del /F /Q "%~f0"', script)

    def test_cleanup_old_updates_removes_stale_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ('old.exe', 'partial.part', 'apply_update.cmd', 'keep.txt'):
                (folder / name).write_bytes(b'x')
            gm_updater.cleanup_old_updates(folder)
            self.assertFalse((folder / 'old.exe').exists())
            self.assertFalse((folder / 'partial.part').exists())
            self.assertFalse((folder / 'apply_update.cmd').exists())
            self.assertTrue((folder / 'keep.txt').exists())

    def test_build_windows_renders_version(self):
        rendered = build_windows.render_build_config(True, 'https://w.example.com', 'PUB', version='2.3.4')
        self.assertIn("APP_VERSION = '2.3.4'", rendered)


class UpdaterHttpFlow(unittest.TestCase):
    def setUp(self):
        self.binary = b'MZ' + (b'GRIDMERE_UPDATE_PAYLOAD' * 4096)
        self.sha = hashlib.sha256(self.binary).hexdigest()
        self.serve_corrupt = False
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == '/api/update':
                    dl_url = f'http://127.0.0.1:{self.server.server_port}/files/app.exe'
                    body = json.dumps(_manifest_resp('1.2.0', dl_url, parent.sha, 'Improved solver')).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == '/files/app.exe':
                    data = (b'CORRUPTED' + parent.binary[9:]) if parent.serve_corrupt else parent.binary
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/octet-stream')
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_response(404)
                self.end_headers()

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_check_download_verify_and_reject_corrupt(self):
        # Already up to date -> None
        self.assertIsNone(gm_updater.check_for_update(api_url=self.url, public_key='', current='1.2.0'))

        # Older version -> returns manifest
        manifest = gm_updater.check_for_update(api_url=self.url, public_key='', current='1.0.0')
        self.assertIsNotNone(manifest)
        self.assertEqual(manifest['version'], '1.2.0')

        # Download succeeds and verifies SHA-256
        progress = []
        with tempfile.TemporaryDirectory() as tmp:
            staged = gm_updater.download_update(
                manifest, dest_dir=tmp, on_progress=lambda d, t: progress.append((d, t))
            )
            self.assertTrue(staged.is_file())
            self.assertEqual(staged.read_bytes(), self.binary)
            self.assertEqual(progress[-1], (len(self.binary), len(self.binary)))

            # Tampered binary fails SHA-256 and leaves no .part file
            self.serve_corrupt = True
            with self.assertRaises(gm_updater.UpdateError) as ctx:
                gm_updater.download_update(manifest, dest_dir=tmp)
            self.assertIn('SHA-256', str(ctx.exception))
            self.assertFalse((Path(tmp) / 'GridmereFisher-1.2.0.exe.part').exists())

            # Cancellation cleans up partial file
            self.serve_corrupt = False
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(gm_updater.UpdateError):
                gm_updater.download_update(manifest, dest_dir=tmp, cancel=cancel)
            self.assertFalse((Path(tmp) / 'GridmereFisher-1.2.0.exe.part').exists())


if __name__ == '__main__':
    unittest.main()
