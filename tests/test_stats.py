"""Reading the coin counters from the HUD (needs tesseract; skipped without it)."""
import shutil
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gridmere_fisher import stats as game_stats  # noqa: E402

FIX = ROOT / 'tests' / 'fixtures'


def hud_frame(name):
    """Place a saved wallet crop back at its spot in a 1080p frame."""
    frame = np.zeros((1080, 1920, 3), np.uint8)
    picture = cv2.imread(str(FIX / name))
    frame[172:172 + picture.shape[0], 0:picture.shape[1]] = picture
    return frame


@unittest.skipUnless(shutil.which('tesseract'), 'tesseract not installed')
class ReadCoins(unittest.TestCase):
    def test_tightly_spaced_ones(self):
        frame = hud_frame('hud_1665_11100.png')
        self.assertEqual(game_stats.read_number(game_stats.hud_crop(frame, 'gold')), 1665)
        self.assertEqual(game_stats.read_number(game_stats.hud_crop(frame, 'blue')), 11100)

    def test_recorded_frame(self):
        frame = cv2.imread(str(FIX / 'idle.jpg'))
        self.assertEqual(game_stats.read_number(game_stats.hud_crop(frame, 'gold')), 1662)
        self.assertEqual(game_stats.read_number(game_stats.hud_crop(frame, 'blue')), 440)

    def test_enlarged_hud_on_same_resolution(self):
        original = hud_frame('hud_1665_11100.png')
        frame = np.zeros_like(original)
        picture = cv2.resize(original[:272, :330], None, fx=1.25, fy=1.25,
                             interpolation=cv2.INTER_NEAREST)
        frame[:picture.shape[0], :picture.shape[1]] = picture
        self.assertEqual(game_stats.read_number(game_stats.hud_crop(frame, 'gold')), 1665)
        self.assertEqual(game_stats.read_number(game_stats.hud_crop(frame, 'blue')), 11100)

    def test_shifted_hud_below_top_bar(self):
        idle = cv2.imread(str(FIX / 'idle.jpg'))
        shifted = np.full_like(idle, (48, 58, 75))
        shifted[42:, 10:] = idle[:-42, :-10]
        self.assertEqual(game_stats.read_number(game_stats.hud_crop(shifted, 'gold')), 1662)
        self.assertEqual(game_stats.read_number(game_stats.hud_crop(shifted, 'blue')), 440)

    def test_enlarged_hud_shifted_below_top_bar(self):
        original = hud_frame('hud_1665_11100.png')
        for factor in (1.25, 2.0):
            with self.subTest(scale=factor):
                frame = np.full_like(original, (48, 58, 75))
                picture = cv2.resize(original[:272, :330], None, fx=factor, fy=factor,
                                     interpolation=cv2.INTER_NEAREST)
                h, w = picture.shape[:2]
                frame[42:42 + h, :w] = picture
                self.assertEqual(game_stats.read_number(game_stats.hud_crop(frame, 'gold')), 1665)
                self.assertEqual(game_stats.read_number(game_stats.hud_crop(frame, 'blue')), 11100)

    def test_dimmed_counter_reads_nothing(self):
        # A dialog dims the whole scene, including the HUD digits.
        frame = cv2.imread(str(FIX / 'caught.jpg'))
        self.assertIsNone(game_stats.read_number(game_stats.hud_crop(frame, 'blue')))

    def test_reads_digits_with_overlapping_nametag_or_white_background(self):
        frame = hud_frame('hud_1665_11100.png')
        # Paint a solid white background behind the HUD while keeping its black outline intact,
        # plus add smaller outlined nametag-like text right beside the blue coin number.
        crop_area = frame[172:272, 66:330]
        bg = (crop_area.max(axis=2) == 0)
        # Keep a 2px black border around existing non-black pixels (HUD digits & outlines).
        fg = (crop_area.max(axis=2) > 0).astype(np.uint8)
        keep_outline = cv2.dilate(fg, np.ones((5, 5), np.uint8)) > 0
        crop_area[bg & ~keep_outline] = (255, 255, 255)
        cv2.putText(frame, 'Zena', (198, 258), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 0, 0), 4)
        cv2.putText(frame, 'Zena', (198, 258), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2)
        self.assertEqual(game_stats.read_number(game_stats.hud_crop(frame, 'gold')), 1665)
        self.assertEqual(game_stats.read_number(game_stats.hud_crop(frame, 'blue')), 11100)

    def test_reads_coins_when_yellow_overlaps_gold_coin(self):
        frame = hud_frame('hud_1665_11100.png')
        # Flood the area around the gold coin with yellow so the gold coin merges with it;
        # the blue coin fallback must still recover the HUD layout.
        frame[150:224, :70] = (20, 200, 240)
        self.assertEqual(game_stats.read_number(game_stats.hud_crop(frame, 'gold')), 1665)
        self.assertEqual(game_stats.read_number(game_stats.hud_crop(frame, 'blue')), 11100)

    def test_session_reuses_last_hud_layout_when_both_coins_occluded(self):
        clean = hud_frame('hud_1665_11100.png')
        enlarged = np.zeros_like(clean)
        pic = cv2.resize(clean[:272, :330], None, fx=1.25, fy=1.25, interpolation=cv2.INTER_NEAREST)
        enlarged[42:42 + pic.shape[0], :pic.shape[1]] = pic
        occluded = enlarged.copy()
        occluded[:, :80] = (120, 120, 120)  # hide both coin icons while digits remain visible
        with patch('gridmere_fisher.stats.time.monotonic', return_value=10.0):
            session = game_stats.Session()
        session.read_coins(enlarged, 10.0)
        session.read_coins(occluded, 10.25)
        self.assertEqual(session.coins['gold'].value, 1665)
        self.assertEqual(session.coins['blue'].value, 11100)

    def test_session_uses_starting_balance_and_refreshes_after_collection(self):
        before = cv2.imread(str(FIX / 'idle.jpg'))
        after = hud_frame('hud_1665_11100.png')
        brain = SimpleNamespace(mode='wait', catches=1, items=0, losses=0, sold=1, kept=0)
        with patch('gridmere_fisher.stats.time.monotonic', return_value=100.0):
            session = game_stats.Session()
            fresh_session = game_stats.Session()
        session.read_coins(before, 100.0)
        session.read_coins(before, 100.25)
        self.assertEqual(session.snapshot(brain, 100.25)['blue_earned'], 0)
        session.refresh_wallet(101.0)
        session.read_coins(after, 101.0)
        self.assertEqual(session.snapshot(brain, 101.0)['blue'], 440)
        session.read_coins(after, 101.25)
        self.assertEqual(session.snapshot(brain, 101.25)['blue_earned'], 10660)
        self.assertIsNone(fresh_session.snapshot(brain, 101.25)['blue_earned'])


class SessionTelemetry(unittest.TestCase):
    def test_snapshot_includes_solver_and_timeout_counts(self):
        counts = dict(checks_solved=4, checks_retried=3, checks_failed=2, consecutive_no_bites=1)
        brain = SimpleNamespace(mode='wait', catches=0, items=0, losses=0, sold=0, kept=0, **counts)
        snapshot = game_stats.Session().snapshot(brain)
        for key, value in counts.items():
            self.assertEqual(snapshot[key], value)


class Counter(unittest.TestCase):
    def test_needs_two_matching_readings(self):
        c = game_stats.Counter()
        for reading in (11100, None, 11100, 11260, 11260):
            c.feed(reading)
        self.assertEqual((c.first, c.value, c.earned), (11100, 11260, 160))

    def test_active_time_excludes_pauses(self):
        with patch('gridmere_fisher.stats.time.monotonic', return_value=10.0):
            session = game_stats.Session()
        session.set_paused(True, 20.0)
        self.assertEqual(session.active_time(50.0) - session.started, 10.0)
        session.set_paused(False, 50.0)
        self.assertEqual(session.active_time(55.0) - session.started, 15.0)


if __name__ == '__main__':
    unittest.main()
