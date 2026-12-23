"""Windows backend, cross-platform config, Tesseract discovery, and IPC tests."""
import ctypes
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import build_windows  # noqa: E402
from gridmere_fisher import config  # noqa: E402
from gridmere_fisher import core  # noqa: E402
from gridmere_fisher.platform import win32  # noqa: E402
from gridmere_fisher import __main__ as launcher  # noqa: E402


class WindowsConfig(unittest.TestCase):
    def test_app_dir_for_windows_and_linux(self):
        win_dir = config.app_dir(
            platform='win32',
            env={'APPDATA': r'C:\Users\Alex\AppData\Roaming'},
            home=Path('/home/alex'),
        )
        self.assertEqual(win_dir.name, 'GridmereFisher')
        self.assertIn('Roaming', str(win_dir))

        win_fallback = config.app_dir(platform='win32', env={}, home=Path('/users/alex'))
        self.assertEqual(win_fallback, Path('/users/alex/AppData/Roaming/GridmereFisher'))

        linux_dir = config.app_dir(platform='linux', env={'XDG_CONFIG_HOME': '/xdg'}, home=Path('/home/a'))
        self.assertEqual(linux_dir, Path('/xdg/GridmereFisher'))

    def test_find_tesseract_env_override_and_windows_program_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / 'Tesseract-OCR' / 'tesseract.exe'
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b'MZ')
            with mock.patch('shutil.which', return_value=None):
                self.assertEqual(
                    config.find_tesseract(platform='win32', env={'ProgramFiles': tmp}),
                    str(exe),
                )
                self.assertEqual(
                    config.find_tesseract(platform='win32', env={'TESSERACT_CMD': str(exe)}),
                    str(exe),
                )


class Win32Helpers(unittest.TestCase):
    def test_vk_code_mapping(self):
        self.assertEqual(win32.vk_code('a'), 0x41)
        self.assertEqual(win32.vk_code('D'), 0x44)
        self.assertEqual(win32.vk_code('7'), 0x37)
        self.assertEqual(win32.vk_code('space'), 0x20)
        self.assertEqual(win32.vk_code(' '), 0x20)
        self.assertEqual(win32.vk_code('left'), 0x25)
        self.assertEqual(win32.vk_code('right'), 0x27)
        self.assertEqual(win32.vk_code('enter'), 0x0D)
        self.assertEqual(win32.vk_code('f8'), 0x77)
        with self.assertRaises(ValueError):
            win32.vk_code('nonexistent_key')

    def test_normalize_pointer_single_and_multimonitor(self):
        self.assertEqual(win32.normalize_pointer(0, 0, 0, 0, 1920, 1080), (0, 0))
        self.assertEqual(win32.normalize_pointer(1919, 1079, 0, 0, 1920, 1080), (65535, 65535))
        # Left monitor at x=-1920..0, right monitor at x=0..1920 -> virtual width 3840
        nx, ny = win32.normalize_pointer(-1920, 0, -1920, 0, 3840, 1080)
        self.assertEqual((nx, ny), (0, 0))
        nx_mid, _ = win32.normalize_pointer(0, 540, -1920, 0, 3840, 1080)
        self.assertAlmostEqual(nx_mid, 32776, delta=15)

    def test_score_window_matches_game_and_ignores_fisher_ui(self):
        self.assertEqual(win32.score_window('Gridmere Fisher', r'C:\Python\python.exe'), 0)
        self.assertEqual(win32.score_window('Notepad', r'C:\Windows\notepad.exe'), 0)
        s_title = win32.score_window('Gridmere', r'C:\launcher.exe')
        s_exe = win32.score_window('Gridmere', r'C:\Games\Gridmere\gridmere.exe')
        s_exe_fg = win32.score_window('Gridmere', r'C:\Games\Gridmere\gridmere.exe', is_foreground=True)
        self.assertGreater(s_title, 0)
        self.assertGreater(s_exe, s_title)
        self.assertGreater(s_exe_fg, s_exe)

    def test_dib_to_bgr(self):
        bgra = np.array([
            [[10, 20, 30, 255], [40, 50, 60, 255]],
            [[70, 80, 90, 255], [100, 110, 120, 255]],
        ], dtype=np.uint8)
        bgr = win32.dib_to_bgr(bgra.ctypes.data, 2, 2)
        self.assertEqual(bgr.shape, (2, 2, 3))
        self.assertTrue(bgr.flags['C_CONTIGUOUS'])
        self.assertEqual(bgr[0, 0].tolist(), [10, 20, 30])
        self.assertEqual(bgr[1, 1].tolist(), [100, 110, 120])
        with self.assertRaises(RuntimeError):
            win32.dib_to_bgr(0, 2, 2)

    def test_sendinput_struct_size_matches_win32_abi(self):
        expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
        self.assertEqual(ctypes.sizeof(win32._INPUT), expected)


class WindowsCoreDispatch(unittest.TestCase):
    def test_save_image_handles_unicode_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'café_日本語.png'
            img = np.full((16, 24, 3), 123, dtype=np.uint8)
            self.assertTrue(core.save_image(path, img))
            loaded = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(loaded.shape, (16, 24, 3))
            self.assertEqual(int(loaded[0, 0, 0]), 123)

    def test_windows_core_locate_capture_and_io(self):
        fake_frame = np.zeros((40, 60, 3), dtype=np.uint8)
        calls = []

        class FakeWin32IO:
            def __init__(self, log, hwnd):
                calls.append(('io_init', hwnd))
            def move_to(self, x, y):
                calls.append(('move', x, y))
            def click(self, seconds):
                calls.append(('click', round(seconds, 2)))
            def close(self):
                calls.append(('close',))

        class FakeWin32Capture:
            def __init__(self, hwnd, background=False):
                calls.append(('cap_init', hwnd))
            def __enter__(self):
                return self
            def __exit__(self, *a):
                calls.append(('cap_close',))
            def grab(self):
                return fake_frame

        logs = []
        with mock.patch.object(core, 'IS_WINDOWS', True), \
             mock.patch.object(win32, 'focus_game', return_value={'hwnd': 42, 'title': 'Gridmere', 'output': 'DISPLAY1'}), \
             mock.patch.object(win32, 'Win32IO', FakeWin32IO), \
             mock.patch.object(win32, 'Win32Capture', FakeWin32Capture), \
             mock.patch.object(win32, 'bring_game_to', return_value={'hwnd': 42, 'prev': 99}), \
             mock.patch.object(win32, 'send_game_back') as send_back, \
             mock.patch('time.sleep'):
            self.assertEqual(core.locate_game({}, logs.append), 'DISPLAY1')
            out, frame = core.capture_game({}, logs.append)
            self.assertEqual(out, 'DISPLAY1')
            self.assertEqual(frame.shape, (40, 60, 3))

            io = core.GameIO({'key_hold': [0.05, 0.05], 'park_point': [12, 600]}, 'DISPLAY1', logs.append, hwnd=42)
            io.click_at(100, 200)
            io.present()
            io.restore()
            io.release()
            send_back.assert_called_once()

        self.assertIn(('move', 100, 200), calls)
        self.assertIn(('move', 12, 600), calls)
        self.assertIn(('close',), calls)

    def test_windows_tcp_toggle(self):
        received = []
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(('127.0.0.1', 0))
        server.listen(1)
        port = server.getsockname()[1]

        def accept_one():
            conn, _ = server.accept()
            with conn:
                received.append(conn.recv(16))

        thread = threading.Thread(target=accept_one, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                port_file = Path(tmp) / 'control.port'
                port_file.write_text(str(port), encoding='utf-8')
                with mock.patch.object(launcher, 'IS_WINDOWS', True), \
                     mock.patch.object(launcher, 'CONTROL_PORT_FILE', port_file):
                    self.assertEqual(launcher.send_toggle(), 0)
            thread.join(timeout=2)
            self.assertEqual(received, [b'toggle'])
        finally:
            server.close()


class PackagingAndFrozenSupport(unittest.TestCase):
    def test_source_resources_and_runner(self):
        self.assertEqual(config.resource_dir(), Path(__file__).resolve().parents[1])
        self.assertTrue((config.assets_dir() / 'sprites' / 'palette.json').is_file())
        self.assertTrue((config.assets_dir() / 'quick_check_header.png').is_file())
        with mock.patch.dict('os.environ', GMF_BOT_PYTHON='bot-python'):
            self.assertEqual(config.runner_command(),
                             ['bot-python', '-u', '-m', 'gridmere_fisher.runner'])

    def test_nuitka_resources_and_runner(self):
        with mock.patch.object(config, '__compiled__', True, create=True):
            self.assertEqual(config.assets_dir(), Path(config.__file__).resolve().parents[1] / 'assets')
            self.assertEqual(config.runner_command(), [sys.executable, '--runner'])

    def test_frozen_resource_dir_and_runner_command(self):
        with mock.patch.object(sys, 'frozen', True, create=True), \
             mock.patch.object(sys, '_MEIPASS', '/tmp/bundle', create=True):
            self.assertTrue(config.is_frozen())
            self.assertEqual(config.assets_dir(), Path('/tmp/bundle/assets'))
            self.assertEqual(config.resource_dir(), Path('/tmp/bundle'))
            self.assertEqual(config.runner_command(), [sys.executable, '--runner'])

    def test_build_windows_command_and_dry_run(self):
        cmd_nuitka = build_windows.build_command('nuitka', 'dist')
        self.assertIn('--onefile', cmd_nuitka)
        self.assertIn('--windows-console-mode=disable', cmd_nuitka)
        self.assertIn('--include-data-dir=assets/sprites=assets/sprites', cmd_nuitka)

        self.assertIn('--include-package=gridmere_fisher', cmd_nuitka)
        self.assertIn('--nofollow-import-to=gridmere_fisher.ui.gtk', cmd_nuitka)
        cmd_pyi = build_windows.build_command('pyinstaller', 'dist')
        self.assertIn('--onefile', cmd_pyi)
        self.assertIn('--noconsole', cmd_pyi)
        self.assertIn('gridmere_fisher.ui.tk', cmd_pyi)
        sep = ';' if sys.platform == 'win32' else ':'
        self.assertIn(f'assets/sprites{sep}assets/sprites', cmd_pyi)
        self.assertIn(f'assets/quick_check_header.png{sep}assets', cmd_pyi)

        self.assertEqual(build_windows.main(['--dry-run']), 0)


if __name__ == '__main__':
    unittest.main()
