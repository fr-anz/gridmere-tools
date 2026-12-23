"""Detector checks against real 1920x1080 frames recorded from the Wine client."""
import sys
import unittest
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gridmere_fisher import vision as v  # noqa: E402

FIX = ROOT / 'tests' / 'fixtures'


def frame(name):
    image = cv2.imread(str(FIX / name))
    assert image is not None, name
    return image


class Classify(unittest.TestCase):
    def test_states(self):
        expected = {
            'idle.jpg': 'idle', 'terminal_overlay.jpg': 'idle', 'bite.jpg': 'bite',
            'minigame_in_box.jpg': 'minigame', 'minigame_outside.jpg': 'minigame',
            'minigame_full.jpg': 'minigame', 'caught.jpg': 'caught', 'quick_check.jpg': 'quick_check',
        }
        for name, state in expected.items():
            with self.subTest(name):
                self.assertEqual(v.analyse(frame(name))[0], state)

    def test_bite_below_top_bar(self):
        image = frame('bite.jpg')
        shifted = image.copy()
        shifted[:42] = (48, 58, 75)  # desktop top bar above a non-fullscreen game window
        shifted[42:] = image[:-42]
        self.assertEqual(v.analyse(shifted)[0], 'bite')

    def test_bite_above_bottom_bar(self):
        image = frame('bite.jpg')
        shifted = image.copy()
        shifted[:-42] = image[42:]
        shifted[-42:] = (48, 58, 75)
        self.assertEqual(v.analyse(shifted)[0], 'bite')

    def test_all_black_frame_is_not_a_bite(self):
        black = frame('bite.jpg').copy()
        black[:] = 0
        self.assertFalse(v.bite(black))


class Minigame(unittest.TestCase):
    def test_scaled_deadband(self):
        self.assertEqual(v.scaled_deadband(6, 806), 6)
        self.assertEqual(v.scaled_deadband(6, 1612), 12)
        self.assertAlmostEqual(v.scaled_deadband(6, 537), 4, delta=0.01)
        self.assertEqual(v.scaled_deadband(0, 806), 0)
        self.assertEqual(v.scaled_deadband(-1, 806), 0)
        self.assertEqual(v.scaled_deadband(6, 100), 3)
        self.assertEqual(v.scaled_deadband(6, 3000), 15)

    def test_scaled_track_positions(self):
        for name in ('minigame_in_box.jpg', 'minigame_outside.jpg', 'minigame_full.jpg'):
            image = frame(name)
            original = v.minigame(image)
            self.assertEqual(original.width, 806)
            for scale in (2 / 3, 4 / 3, 2):
                with self.subTest(name=name, scale=scale):
                    game = v.minigame(cv2.resize(image, None, fx=scale, fy=scale))
                    self.assertAlmostEqual(game.fish, original.fish * scale, delta=2)
                    self.assertAlmostEqual(game.box_centre, original.box_centre * scale, delta=2)
                    self.assertEqual(game.fish_in_box, original.fish_in_box)
                    self.assertAlmostEqual(game.progress, original.progress, delta=0.01)

    def test_fish_inside_box(self):
        game = v.minigame(frame('minigame_in_box.jpg'))
        self.assertEqual((game.left, game.right), (557, 1363))
        self.assertTrue(game.fish_in_box)
        self.assertLess(game.box[0], game.fish)
        self.assertLess(game.fish, game.box[1])
        self.assertAlmostEqual(game.progress, 0.33, delta=0.03)

    def test_fish_outside_box(self):
        game = v.minigame(frame('minigame_outside.jpg'))
        self.assertFalse(game.fish_in_box)
        self.assertGreater(game.fish, game.box[1])

    def test_small_green_artifact_does_not_hide_blue_fish(self):
        image = frame('minigame_outside.jpg')
        original = v.minigame(image)
        x, y = original.left + 50, original.top + 10
        image[y:y + 6, x:x + 20] = v.FISH_IN_BOX[::-1]
        game = v.minigame(image)
        self.assertEqual(game.fish, original.fish)
        self.assertFalse(game.fish_in_box)

    def test_fish_split_between_colours_keeps_its_position(self):
        image = frame('minigame_outside.jpg')
        original = v.minigame(image)
        inner = image[original.top:original.bottom, original.left:int(original.fish)]
        inner[v.mask(inner, v.FISH_OUTSIDE, 8)] = v.FISH_IN_BOX[::-1]
        game = v.minigame(image)
        self.assertEqual(game.fish, original.fish)
        self.assertTrue(game.fish_in_box)

    def test_full_bar(self):
        self.assertGreaterEqual(v.minigame(frame('minigame_full.jpg')).progress, 0.98)

    def test_enlarged_track_with_unrelated_blue_band(self):
        image = frame('minigame_outside.jpg')
        original = v.minigame(image)
        patch = cv2.resize(image[86:186, 550:1370], None, fx=1.25, fy=1.25)
        image[:] = 0
        x, y = 447, 108
        image[y:y + patch.shape[0], x:x + patch.shape[1]] = patch
        image[y + 40:y + 44, :430] = v.TRACK_BORDER[::-1]
        state, game = v.analyse(image)
        self.assertEqual(state, 'minigame')
        self.assertAlmostEqual(game.fish, x + (original.fish - 550) * 1.25, delta=2)
        self.assertGreater(game.fish, game.box[1])
        self.assertAlmostEqual(game.progress, original.progress, delta=0.02)

    def test_200_percent_track_against_blue_sky(self):
        crop = frame('minigame_200_percent.png')
        image = cv2.copyMakeBorder(crop, 0, 829, 0, 0, cv2.BORDER_REPLICATE)
        state, game = v.analyse(image)
        self.assertEqual(state, 'minigame')
        self.assertEqual(game.width, 1014)
        self.assertAlmostEqual(game.fish, 1002, delta=5)
        self.assertTrue(game.fish_in_box)
        self.assertAlmostEqual(game.box_centre, 1015, delta=5)
        self.assertAlmostEqual(game.progress, 0.67, delta=0.02)

    def test_daytime_blue_sky_is_not_a_minigame(self):
        image = frame('idle.jpg').copy()
        image[:450] = (255, 173, 0)  # daytime blue sky within TRACK_BORDER tol=12
        image[18:205, 420:1500] = (210, 150, 40)  # tiles/HUD breaking sky into two bands
        self.assertEqual(v.analyse(image)[0], 'idle')


class Dialogs(unittest.TestCase):
    def test_known_frames_are_not_blocking_modals(self):
        for path in sorted(FIX.iterdir()):
            if path.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp'):
                with self.subTest(name=path.name):
                    self.assertIsNone(v.blocking_modal(frame(path.name)))

    def test_blocking_modal(self):
        image = frame('idle.jpg')
        image[:] = (60, 60, 60)
        image[420:660, 720:1200] = v.DIALOG_BG[::-1]
        self.assertIsNone(v.blocking_modal(image))
        for colour in (v.BUTTON_BLUE, (235, 60, 45), (255, 174, 0)):
            with self.subTest(colour=colour):
                image[580:624, 880:1040] = colour[::-1]
                self.assertEqual(v.blocking_modal(image), (720, 420, 480, 240))
        image[580:624, 740:860] = v.BUTTON_BLUE[::-1]
        self.assertIsNone(v.blocking_modal(image))

    def test_small_framed_modal(self):
        image = frame('idle.jpg')
        image[:] = (60, 60, 60)
        image[456:624, 796:1124] = v.CHALLENGE_FRAME[::-1]
        image[460:620, 800:1120] = v.DIALOG_BG[::-1]
        self.assertEqual(v.blocking_modal(image), (800, 460, 320, 160))

    def test_sell_keep(self):
        sell, keep = v.fish_caught(frame('caught.jpg'))
        self.assertLess(sell.centre[0], keep.centre[0])
        self.assertTrue(700 <= sell.centre[1] <= 745)

    def test_item_dialog(self):
        image = cv2.imread(str(FIX / 'item_crop.png'))
        self.assertEqual(v.analyse(image)[0], 'item')
        self.assertEqual(v.item_found(image).centre, (216, 312))

    def test_item_at_200_percent_with_green_scenery(self):
        state, nice = v.analyse(frame('item_200_percent.jpg'))
        self.assertEqual(state, 'item')
        self.assertAlmostEqual(nice.centre[0], 450, delta=4)
        self.assertAlmostEqual(nice.centre[1], 318, delta=5)

    def test_catch_buttons_with_confetti(self):
        state, buttons = v.analyse(frame('caught_confetti.jpg'))
        self.assertEqual(state, 'caught')
        sell, keep = buttons
        self.assertAlmostEqual(sell.centre[0], 241, delta=5)
        self.assertAlmostEqual(keep.centre[0], 548, delta=6)

    def test_item_detector_ignores_other_dialogs(self):
        for name in ('caught.jpg', 'quick_check.jpg', 'idle.jpg', 'minigame_full.jpg'):
            with self.subTest(name):
                self.assertIsNone(v.item_found(frame(name)))

    def test_hovered_sell_is_not_an_item_dialog(self):
        # Hovering lightens the Sell button so fish_caught() misses it; the Keep
        # button beside it must still not be taken for an item dialog's Nice.
        image = frame('caught.jpg').copy()
        sell, _ = v.fish_caught(image)
        region = image[sell.y:sell.y + 45, sell.x:sell.x + sell.w]
        region[v.mask(region, v.SELL_GREEN, 40)] = (120, 255, 140)  # BGR, lighter green
        self.assertIsNone(v.fish_caught(image))
        self.assertIsNone(v.item_found(image))

    def test_picture_challenge(self):
        image = cv2.imread(str(FIX / 'challenge_crop.png'))  # "TAP THE SMALLEST FISH"
        self.assertEqual(v.analyse(image)[0], 'quick_check')

    def test_challenge_detector_ignores_other_screens(self):
        for name in ('caught.jpg', 'idle.jpg', 'minigame_in_box.jpg', 'minigame_full.jpg', 'bite.jpg'):
            with self.subTest(name):
                self.assertIsNone(v.challenge_panel(frame(name)))

    def test_quick_check(self):
        answer, submit = v.quick_check(frame('quick_check.jpg'))
        self.assertLess(answer.y, submit.y)

    def test_grid_check_detected(self):
        image = cv2.imread(str(FIX / 'captcha' / 'new.png'))
        self.assertIsNotNone(image)
        for factor in (1.0, 1.25):
            with self.subTest(scale=factor):
                scaled = image if factor == 1.0 else cv2.resize(image, None, fx=factor, fy=factor)
                state, data = v.analyse(scaled)
                self.assertEqual(state, 'quick_check')
                self.assertIsInstance(data, v.GridCheck)
                self.assertEqual(len(data.buttons), 6)
                # Row 0 buttons above row 1, left-to-right within each row.
                self.assertLess(data.buttons[0].x, data.buttons[1].x)
                self.assertLess(data.buttons[1].x, data.buttons[2].x)
                self.assertLess(data.buttons[0].y, data.buttons[3].y)

    def test_grid_check_ignores_other_screens(self):
        for name in ('caught.jpg', 'idle.jpg', 'quick_check.jpg', 'minigame_in_box.jpg',
                     'bite.jpg', 'challenge_crop.png'):
            with self.subTest(name):
                self.assertIsNone(v.grid_check(frame(name)))

    def test_quick_check_header_multiscale(self):
        enlarged = cv2.resize(frame('quick_check.jpg'), None, fx=1.25, fy=1.25)
        self.assertIsNotNone(v.quick_check_header(enlarged))
        canvas = frame('idle.jpg').copy()
        dialog = cv2.imread(str(FIX / 'captcha' / 'new.png'))
        nh, nw = dialog.shape[:2]
        canvas[280:280 + nh, 570:570 + nw] = dialog
        self.assertIsNotNone(v.quick_check_header(canvas))


if __name__ == '__main__':
    unittest.main()
