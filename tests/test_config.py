"""Settings parsing, all-time stats, and X11/niri capture helpers."""
import ctypes
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gridmere_fisher import config  # noqa: E402
from gridmere_fisher import core  # noqa: E402
from gridmere_fisher.platform import niri  # noqa: E402
from gridmere_fisher.platform import x11  # noqa: E402


class Config(unittest.TestCase):
    def test_parse_range(self):
        self.assertEqual(config.parse_range('0.2-0.5', 0, 2), [0.2, 0.5])
        self.assertEqual(config.parse_range(' 1 - 1 ', 0, 2), [1.0, 1.0])
        for bad in ('0.5-0.2', 'abc', '0.1-3', '0.3'):
            with self.subTest(bad), self.assertRaises(ValueError):
                config.parse_range(bad, 0, 2)

    def test_every_setting_has_a_default(self):
        valid_kinds = {'text', 'optional_text', 'bool', 'float', 'range'}
        for key, label, kind, lo, hi, step in config.SETTINGS:
            with self.subTest(key):
                self.assertIn(key, config.APP_DEFAULTS)
                self.assertIn(kind, valid_kinds)
                self.assertTrue(label)
                if kind == 'float':
                    self.assertLessEqual(lo, config.APP_DEFAULTS[key])
                    self.assertLessEqual(config.APP_DEFAULTS[key], hi)
                elif kind == 'bool':
                    self.assertIsInstance(config.APP_DEFAULTS[key], bool)

    def test_lifetime_folds_session_into_saved_totals(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'stats.json'
            life = config.Lifetime(path)
            snap = {'fish': 3, 'items': 1, 'lost': 1, 'sold': 2, 'kept': 1, 'blue_earned': 480, 'elapsed': 90}
            life.update(snap)
            life.update(dict(snap, fish=4))          # later snapshot of the same session
            self.assertEqual(life.totals['fish'], 4)
            life.commit()
            again = config.Lifetime(path)
            again.update(dict(snap, blue_earned=None))
            self.assertEqual((again.totals['fish'], again.totals['blue_earned']), (7, 480))


class CapturePlumbing(unittest.TestCase):
    def test_ximage_to_bgr_handles_bgr_rgb_and_stride(self):
        raw = np.zeros((2, 12), dtype=np.uint8)  # width=2 (8 bytes) + 4 bytes stride padding
        raw[0, :8] = [10, 20, 30, 255, 40, 50, 60, 255]
        raw[1, :8] = [70, 80, 90, 255, 100, 110, 120, 255]
        img = x11._XImage(
            width=2, height=2, bytes_per_line=12, bits_per_pixel=32,
            data=raw.ctypes.data, red_mask=0xff0000, green_mask=0xff00, blue_mask=0xff,
        )
        bgr = x11._ximage_to_bgr(img)
        self.assertEqual(bgr.shape, (2, 2, 3))
        self.assertEqual(bgr[0, 0].tolist(), [10, 20, 30])
        self.assertEqual(bgr[1, 1].tolist(), [100, 110, 120])

        img_rgb = x11._XImage(
            width=2, height=2, bytes_per_line=12, bits_per_pixel=32,
            data=raw.ctypes.data, red_mask=0xff, green_mask=0xff00, blue_mask=0xff0000,
        )
        self.assertEqual(x11._ximage_to_bgr(img_rgb)[0, 0].tolist(), [30, 20, 10])

    def test_locate_game_x11_accepts_hidden_main_screen_workspace(self):
        logs = []
        with mock.patch.object(core, 'IS_WINDOWS', False), \
             mock.patch.object(niri, 'find_game',
                               return_value={'id': 5, 'output': 'DP-1', 'workspace': 2, 'visible': False}):
            out = core.locate_game({'input': 'x11', 'x_display': ':5', 'game_output': 'eDP-1'}, logs.append)
        self.assertEqual(out, 'DP-1')
        self.assertEqual(logs, [])

    def test_send_game_back_skips_monitor_move_when_already_on_main(self):
        actions = []
        with mock.patch.object(niri, '_action', side_effect=lambda *a: actions.append(a)), \
             mock.patch.object(niri, 'request', return_value=[{'id': 5}, {'id': 26}]):
            niri.send_game_back({'id': 5, 'workspace': 2, 'output': 'DP-1', 'focused': 26, 'moved': False})
        self.assertEqual(actions, [('focus-window', '--id', 26)])


if __name__ == '__main__':
    unittest.main()
