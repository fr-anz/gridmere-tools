"""Solver checks for the Quick checks, against real frames from the game."""
import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gridmere_fisher import solver as s  # noqa: E402
from gridmere_fisher import vision as v  # noqa: E402

FIX = ROOT / 'tests' / 'fixtures'


def frame(name):
    image = cv2.imread(str(FIX / name))
    assert image is not None, name
    return image


class Typed(unittest.TestCase):
    def test_sums(self):
        self.assertEqual(s._sum_from_text('Still there? What is 12 + 15?'), (12, '+', 15))
        self.assertEqual(s._sum_from_text('Whatis14 +7?'), (14, '+', 7))
        self.assertEqual(s._sum_from_text('what is 9 - 4?'), (9, '-', 4))
        self.assertIsNone(s._sum_from_text('Still there?'))
        # the '?' read as a digit glues onto an operand: not a real sum
        self.assertIsNone(s._sum_from_text('What is 13 + 207?'))
        self.assertIsNone(s._sum_from_text('113+207'))

    def test_reads_the_question(self):
        for name, answer in (('quick_check.jpg', 27), ('typed_crop.jpg', 21)):
            with self.subTest(name):
                image = frame(name)
                box, submit = v.quick_check(image)
                self.assertEqual(s.read_sum(image, box), answer)

    def test_plan(self):
        image = frame('quick_check.jpg')
        state, data = v.analyse(image)
        plan = s.solve(image, state, data)
        self.assertEqual(plan['kind'], 'type')
        self.assertEqual(plan['text'], '27')
        bx, by = plan['box']
        self.assertTrue(data[0].x <= bx <= data[0].x + data[0].w)
        self.assertTrue(data[0].y <= by <= data[0].y + data[0].h)

    def test_recorded_questions(self):
        # Real 1920x1080 checks recorded in play, one per failure the old
        # single-reading OCR used to make: the '?' glued onto the second
        # operand as a 7, the retry line clipped left of the answer box,
        # and a minus whose misread answer went negative.
        for name, answer in (('typed_question_mark.jpg', 33),
                             ('typed_retry.jpg', 31),
                             ('typed_minus.jpg', 10)):
            with self.subTest(name):
                image = frame(name)
                box, submit = v.quick_check(image)
                self.assertEqual(s.read_sum(image, box), answer)


class LetterCheck(unittest.TestCase):
    """Typed picture-letter Quick checks ('Type the letters shown in the picture.')."""

    @staticmethod
    def _make_canvas(word, rng, hollow_flags=None):
        w0, h0 = 250, 120
        bg = rng.integers(192, 224, size=3)
        img = np.clip(bg[None, None, :] + rng.integers(-14, 15, size=(h0, w0, 3)),
                      0, 255).astype(np.uint8)
        palette = ((16, 87, 28), (77, 25, 25), (15, 59, 71),
                   (25, 25, 110), (95, 30, 85), (35, 35, 45))
        step = 34
        x0 = (w0 - len(word) * step) // 2 + 12
        for idx, ch in enumerate(word):
            col = palette[int(rng.integers(0, len(palette)))]
            hollow = hollow_flags[idx] if hollow_flags is not None else False
            tmp = np.zeros((70, 70), np.uint8)
            cv2.putText(tmp, ch, (12, 52), cv2.FONT_HERSHEY_SIMPLEX, 1.25, 255, 5, cv2.LINE_AA)
            tmp = (tmp > 127).astype(np.uint8) * 255
            mat = cv2.getRotationMatrix2D((35, 35), float(rng.uniform(-10, 10)), 1.0)
            tmp = (cv2.warpAffine(tmp, mat, (70, 70), flags=cv2.INTER_NEAREST) > 127).astype(np.uint8)
            draw = (tmp & (1 - cv2.erode(tmp, np.ones((3, 3), np.uint8)))) if hollow else tmp
            cx = x0 + idx * step
            cy = 58 + int(rng.integers(-4, 5))
            ys, xs = np.nonzero(draw)
            ty, tx = ys - 35 + cy, xs - 35 + cx
            ok = (0 <= ty) & (ty < h0) & (0 <= tx) & (tx < w0)
            img[ty[ok], tx[ok]] = col
        wy0 = int(rng.integers(54, 70))
        pts = np.array([[x, int(wy0 + 3.0 * np.sin(x / 18.0))]
                        for x in range(x0 - 14, x0 + len(word) * step + 14)], np.int32)
        cv2.polylines(img, [pts], False, palette[0], 1)
        cv2.line(img, (10, 92), (w0 - 8, 108), palette[-1], 1)
        return cv2.resize(img, (500, 240), interpolation=cv2.INTER_NEAREST)

    def test_solves_recorded_letter_check(self):
        image = frame('typed_letters.jpg')
        for factor in (1.0, 1.25):
            with self.subTest(scale=factor):
                scaled = image if factor == 1.0 else cv2.resize(image, None, fx=factor, fy=factor)
                state, data = v.analyse(scaled)
                self.assertEqual(state, 'quick_check')
                plan = s.solve(scaled, state, data)
                self.assertIsNotNone(plan)
                self.assertEqual(plan['kind'], 'type')
                self.assertEqual(plan['text'], 'UPLC')
                box, submit = data
                bx, by = plan['box']
                sx, sy = plan['submit']
                self.assertTrue(box.x <= bx <= box.x + box.w and box.y <= by <= box.y + box.h)
                self.assertTrue(submit.x <= sx <= submit.x + submit.w
                                and submit.y <= sy <= submit.y + submit.h)

    def test_solves_synthetic_solid_and_hollow_letters(self):
        rng = np.random.default_rng(7)
        cases = (
            ('UPLC', (False, True, False, False)),
            ('ABDO', (True, True, True, True)),
            ('EFGH', (False, False, True, False)),
            ('STVW', (False, True, False, False)),
        )
        for word, flags in cases:
            with self.subTest(word=word):
                pic = self._make_canvas(word, rng, hollow_flags=flags)
                self.assertEqual(s.read_letters_canvas(pic), word)

    def test_refuses_empty_faded_or_non_letter_check(self):
        blank = np.full((240, 500, 3), (205, 214, 202), np.uint8)
        self.assertIsNone(s.read_letters_canvas(blank))
        image = frame('typed_letters.jpg')
        box, _ = v.quick_check(image)
        cx, cy, cw, ch = s._letter_canvas(image, box)
        faded = image[cy:cy + ch, cx:cx + cw].astype(np.float32)
        faded = np.clip(faded * 0.2 + 210 * 0.8, 0, 255).astype(np.uint8)
        self.assertIsNone(s.read_letters_canvas(faded))
        # Yellow prompt asking for something other than letters is refused.
        other = image.copy()
        other[cy - 60:cy, cx:cx + cw * 2] = (110, 58, 22)
        cv2.putText(other, 'SHAPES', (cx + 120, cy - 16),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 230, 255), 3, cv2.LINE_AA)
        self.assertIsNone(s.read_letters(other, (cx, cy, cw, ch)))

    def test_math_fixtures_do_not_trigger_letter_canvas(self):
        for name in ('quick_check.jpg', 'typed_crop.jpg', 'typed_minus.jpg',
                     'typed_question_mark.jpg', 'typed_retry.jpg'):
            with self.subTest(name):
                image = frame(name)
                box, _ = v.quick_check(image)
                self.assertIsNone(s._letter_canvas(image, box))

    def test_solves_recorded_typed_picture_variants(self):
        cases = (
            ('typed_letters_fxyfl.jpg', 'FXYFL'),
            ('typed_number.jpg', '9826'),
            ('typed_largest_number.jpg', '69'),
            ('typed_count_digit.jpg', '2'),
        )
        for name, expected in cases:
            with self.subTest(name=name):
                image = frame(name)
                state, data = v.analyse(image)
                self.assertEqual(state, 'quick_check')
                plan = s.solve(image, state, data)
                self.assertIsNotNone(plan, name)
                self.assertEqual(plan['kind'], 'type')
                self.assertEqual(plan['text'], expected)

    def test_smallest_extreme_number_variant(self):
        image = frame('typed_largest_number.jpg')
        box, _ = v.quick_check(image)
        cx, cy, cw, ch = s._letter_canvas(image, box)
        pic = image[cy:cy + ch, cx:cx + cw]
        self.assertEqual(s.read_extreme_number_canvas(pic, want='smallest'), '12')
        self.assertEqual(s.read_extreme_number_canvas(pic, want='largest'), '69')


class Picture(unittest.TestCase):
    def test_title(self):
        image = frame('picture_small.jpg')
        panel = v.challenge_panel(image)
        title = s.read_title(image, panel)
        self.assertIn('SMALLEST', title)
        self.assertEqual(s.wanted_fish(title), s.SMALLEST)
        self.assertEqual(s.wanted_fish('TAP THE BIGGEST FISH'), s.BIGGEST)
        self.assertIsNone(s.wanted_fish('TAP THE RED FISH'))
        # confetti over the title garbles a letter: still a size check
        self.assertEqual(s.wanted_fish('TAPTHESMALLCSTFISH.'), s.SMALLEST)
        self.assertEqual(s.wanted_fish('TAPTHEBIGESTFISH'), s.BIGGEST)

    def test_fish_found(self):
        image = frame('picture_small.jpg')
        px, py, pw, ph = v.challenge_panel(image)
        fish = s.find_fish(image[py:py + ph, px:px + pw])
        self.assertGreaterEqual(len(fish), 3)
        for x, y, w, h, area, cx, cy in fish:
            self.assertGreaterEqual(area, 120)
            self.assertTrue(0 <= x and x + w <= pw)
            self.assertTrue(0 <= y and y + h <= ph)
            self.assertTrue(x <= cx < x + w and y <= cy < y + h)

    def test_plan_clicks_inside_the_smallest_fish(self):
        for name in ('picture_small.jpg', 'picture_row.jpg', 'challenge_crop.png'):
            with self.subTest(name):
                image = frame(name)
                state, data = v.analyse(image)
                plan = s.solve(image, state, data)
                self.assertEqual(plan['kind'], 'click')
                px, py, pw, ph = data
                x, y = plan['point']
                self.assertTrue(px <= x < px + pw and py <= y < py + ph)

    def test_unreadable_title_is_left_alone(self):
        image = frame('picture_small.jpg')
        panel = v.challenge_panel(image)
        self.assertIsNone(s.wanted_fish(None))
        self.assertIsNone(s.wanted_fish(''))

    def test_title_with_white_clouds_behind_letters(self):
        image = frame('picture_small.jpg').copy()
        px, py, pw, ph = v.challenge_panel(image)
        # Paint bright cloud-like pixels across the header band outside the dark glyph strokes.
        band = image[py:py + int(ph * 0.25), px:px + pw]
        sky = (band[:, :, 0] > 140) & (band[:, :, 2] < 160)
        band[sky] = (235, 232, 225)
        title = s.read_title(image, (px, py, pw, ph))
        self.assertEqual(s.wanted_fish(title), s.SMALLEST)


class GridCheckSolver(unittest.TestCase):
    """6-part shape-grid Quick checks (top-left reference shape vs 6 cells)."""

    @staticmethod
    def _draw_shape(canvas, kind, cx, cy, r, ang, colour, hollow=False):
        mask = np.zeros(canvas.shape[:2], np.uint8)
        th = 4 if hollow else -1
        if kind == 'circle':
            cv2.circle(mask, (cx, cy), r, 255, th)
        elif kind == 'square':
            pts = np.array([[-r, -r], [r, -r], [r, r], [-r, r]], np.float32) * 0.85
            rot = cv2.getRotationMatrix2D((0, 0), ang, 1.0)[:, :2]
            pts = (pts @ rot.T + [cx, cy]).astype(np.int32)
            if hollow:
                cv2.polylines(mask, [pts], True, 255, th)
            else:
                cv2.fillPoly(mask, [pts], 255)
        elif kind == 'triangle':
            pts = np.array([[r * np.cos(np.deg2rad(ang + a)), r * np.sin(np.deg2rad(ang + a))]
                            for a in (0, 120, 240)], np.float32) * 1.15
            pts = (pts + [cx, cy]).astype(np.int32)
            if hollow:
                cv2.polylines(mask, [pts], True, 255, th)
            else:
                cv2.fillPoly(mask, [pts], 255)
        elif kind == 'rectangle':
            pts = np.array([[-r * 1.25, -r * 0.55], [r * 1.25, -r * 0.55],
                            [r * 1.25, r * 0.55], [-r * 1.25, r * 0.55]], np.float32)
            rot = cv2.getRotationMatrix2D((0, 0), ang, 1.0)[:, :2]
            pts = (pts @ rot.T + [cx, cy]).astype(np.int32)
            if hollow:
                cv2.polylines(mask, [pts], True, 255, th)
            else:
                cv2.fillPoly(mask, [pts], 255)
        elif kind == 'star':
            pts = np.array([[cx + r * (1.15 if k % 2 == 0 else 0.45) * np.cos(np.deg2rad(ang + k * 36)),
                             cy + r * (1.15 if k % 2 == 0 else 0.45) * np.sin(np.deg2rad(ang + k * 36))]
                            for k in range(10)], np.int32)
            if hollow:
                cv2.polylines(mask, [pts], True, 255, 3)
            else:
                cv2.fillPoly(mask, [pts], 255)
        elif kind == 'cross':
            t = max(4, int(r * 0.35))
            pts = np.array([[-t, -r], [t, -r], [t, -t], [r, -t], [r, t], [t, t],
                            [t, r], [-t, r], [-t, t], [-r, t], [-r, -t], [-t, -t]], np.float32)
            rot = cv2.getRotationMatrix2D((0, 0), ang, 1.0)[:, :2]
            pts = (pts @ rot.T + [cx, cy]).astype(np.int32)
            if hollow:
                cv2.polylines(mask, [pts], True, 255, 3)
            else:
                cv2.fillPoly(mask, [pts], 255)
        canvas[mask > 0] = colour

    def test_solves_recorded_grid_check(self):
        image = cv2.imread(str(FIX / 'captcha' / 'new.png'))
        self.assertIsNotNone(image)
        for factor in (1.0, 1.25):
            with self.subTest(scale=factor):
                scaled = image if factor == 1.0 else cv2.resize(image, None, fx=factor, fy=factor)
                state, data = v.analyse(scaled)
                plan = s.solve(scaled, state, data)
                self.assertIsNotNone(plan)
                self.assertEqual(plan['kind'], 'click')
                self.assertEqual(plan['part'], 'Top right')
                btn = data.buttons[2]
                px, py = plan['point']
                self.assertTrue(btn.x <= px < btn.x + btn.w)
                self.assertTrue(btn.y <= py < btn.y + btn.h * 2)

    def test_solves_synthetic_shapes_with_distractor_lines(self):
        shapes = ('square', 'circle', 'triangle', 'rectangle', 'star', 'cross')
        colours = ((60, 60, 220), (200, 80, 60), (60, 180, 60),
                   (180, 70, 190), (40, 130, 210), (190, 140, 40))
        rng = np.random.default_rng(7)
        for idx, target in enumerate(shapes):
            with self.subTest(shape=target):
                target_cell = idx % 6
                others = [sh for sh in shapes if sh != target]
                board = np.full((177, 373, 3), (217, 208, 228), np.uint8)
                for ci in range(6):
                    sh = target if ci == target_cell else others[ci % len(others)]
                    row, col = divmod(ci, 3)
                    cx = col * 124 + (88 if ci == 0 else 62)
                    cy = row * 88 + 44
                    self._draw_shape(board, sh, cx, cy, 17, float(rng.uniform(0, 360)),
                                     colours[ci], hollow=(ci % 2 == 0))
                cv2.line(board, (30, 60), (340, 150), (40, 40, 220), 3)
                cv2.rectangle(board, (6, 6), (53, 53), (20, 20, 20), 2)
                board[8:52, 8:52] = (255, 255, 255)
                self._draw_shape(board, target, 30, 30, 15, float(rng.uniform(0, 360)),
                                 (30, 30, 30), hollow=False)
                match = s.match_grid_part(board)
                self.assertIsNotNone(match, target)
                self.assertEqual(match[0], target_cell)

    def test_ambiguous_or_empty_grid_is_refused(self):
        board = np.full((177, 373, 3), (217, 208, 228), np.uint8)
        self.assertIsNone(s.match_grid_part(board))
        # Two cells with the exact same target shape -> margin too small, hand to human.
        cv2.rectangle(board, (6, 6), (53, 53), (20, 20, 20), 2)
        board[8:52, 8:52] = (255, 255, 255)
        self._draw_shape(board, 'square', 30, 30, 15, 20, (30, 30, 30), hollow=False)
        self._draw_shape(board, 'square', 186, 44, 17, 35, (60, 60, 220), hollow=True)
        self._draw_shape(board, 'square', 310, 44, 17, 10, (60, 180, 60), hollow=False)
        self.assertIsNone(s.match_grid_part(board))

    def test_solves_recorded_odd_one_out_check(self):
        image = frame('grid_odd_one_out.jpg')
        for factor in (1.0, 1.25):
            with self.subTest(scale=factor):
                scaled = image if factor == 1.0 else cv2.resize(image, None, fx=factor, fy=factor)
                state, data = v.analyse(scaled)
                self.assertEqual(state, 'quick_check')
                plan = s.solve(scaled, state, data)
                self.assertIsNotNone(plan)
                self.assertEqual(plan['kind'], 'click')
                self.assertEqual(plan['part'], 'Box 4')
                btn = data.buttons[3]
                px, py = plan['point']
                self.assertTrue(btn.x <= px < btn.x + btn.w)
                self.assertTrue(btn.y <= py < btn.y + btn.h * 2)

    def test_odd_one_out_synthetic_and_refusal(self):
        board = np.full((240, 503, 3), (215, 220, 224), np.uint8)
        colours = ((60, 60, 220), (200, 80, 60), (60, 180, 60),
                   (180, 70, 190), (40, 130, 210), (190, 140, 40))
        boxes = [(66 + c * 136, 11 + r * 117, 100, 100) for r in range(2) for c in range(3)]
        for idx, (bx, by, bw, bh) in enumerate(boxes):
            cv2.rectangle(board, (bx - 2, by - 2), (bx + bw + 2, by + bh + 2), (20, 20, 20), 2)
            board[by:by + bh, bx:bx + bw] = (255, 255, 255)
            cv2.putText(board, str(idx + 1), (bx + 6, by + 22),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (20, 20, 20), 2, cv2.LINE_AA)
            kind = 'star' if idx == 4 else 'square'
            self._draw_shape(board, kind, bx + 54, by + 56, 26, idx * 27.0,
                             colours[idx], hollow=(idx % 2 == 0))
        # Black distractor line crossing box 5's shape must not break extraction.
        cv2.line(board, (180, 150), (340, 220), (20, 20, 20), 2)
        match = s.match_odd_one_out(board)
        self.assertIsNotNone(match)
        self.assertEqual(match[0], 4)
        # All 6 boxes holding the same shape -> refuse.
        same = board.copy()
        bx, by, bw, bh = boxes[4]
        same[by:by + bh, bx:bx + bw] = (255, 255, 255)
        self._draw_shape(same, 'square', bx + 54, by + 56, 26, 40.0, colours[4], hollow=False)
        self.assertIsNone(s.match_odd_one_out(same))


class Captcha(unittest.TestCase):
    """The recorded checks in tests/fixtures/captcha/: every one must be answered, and the
    click must land squarely on the real smallest jumping fish (panel-relative
    boxes verified against the screenshots)."""

    SMALLEST = {
        '1.jpg': [(92, 98, 46, 36)],
        '2.jpg': [(105, 145, 48, 38)],
        '3.jpg': [(235, 140, 48, 38)],
        '5.jpg': [(108, 145, 48, 36)],
        '6.jpg': [(108, 145, 48, 36)],
        '7.jpg': [(315, 150, 50, 36)],
        '8.jpg': [(332, 124, 50, 38)],
        '9.jpg': [(246, 114, 48, 52)],
        '10.jpg': [(260, 174, 42, 34)],
        '11.jpg': [(182, 168, 48, 40)],
        '12.jpg': [(204, 102, 50, 48)],
        '200.jpg': [(832, 308, 86, 70)],
    }

    def test_clicks_the_smallest_fish(self):
        for name, boxes in self.SMALLEST.items():
            with self.subTest(name):
                image = cv2.imread(str(FIX / 'captcha' / name))
                self.assertIsNotNone(image, name)
                state, data = v.analyse(image)
                plan = s.solve(image, state, data)
                self.assertIsNotNone(plan, name)
                self.assertEqual(plan['kind'], 'click')
                px, py, pw, ph = data
                x, y = plan['point'][0] - px, plan['point'][1] - py
                self.assertTrue(
                    any(bx <= x < bx + bw and by <= y < by + bh
                        for bx, by, bw, bh in boxes),
                    f'{name}: click ({x}, {y}) not on the smallest fish {boxes}')

    def test_recorded_fish_regressions(self):
        # Recorded 1080p checks that previously missed on night sky (burnt_fish false positives),
        # title-band overlap (tuna matching letters in title), volcano_fish Stage 1 drop,
        # and oversized obsidian_fish matched at a smaller sub-scale.
        cases = {
            'picture_night_tuna.jpg': (735, 270, 85, 65),
            'picture_night_goldfish.jpg': (780, 215, 85, 75),
            'picture_volcano.jpg': (430, 180, 75, 50),
            'picture_title_tuna.jpg': (875, 175, 70, 60),
            'picture_obsidian.jpg': (760, 215, 75, 50),
        }
        for name, (bx, by, bw, bh) in cases.items():
            with self.subTest(name=name):
                image = frame(name)
                state, data = v.analyse(image)
                self.assertEqual(state, 'quick_check')
                plan = s.solve(image, state, data)
                self.assertIsNotNone(plan, name)
                self.assertEqual(plan['kind'], 'click')
                px, py, pw, ph = data
                x, y = plan['point'][0] - px, plan['point'][1] - py
                self.assertTrue(
                    bx <= x < bx + bw and by <= y < by + bh,
                    f'{name}: click ({x}, {y}) not on smallest fish ({bx}, {by}, {bw}, {bh})')

    def test_faded_panel_is_left_unread(self):
        # A panel still fading in has washed-out water; solving it clicks
        # at fade-blended colours. It must be refused so the brain keeps
        # watching for the settled frame.
        image = frame('picture_small.jpg')
        px, py, pw, ph = v.challenge_panel(image)
        faded = image.copy()
        panel = faded[py:py + ph, px:px + pw].astype(np.float32)
        faded[py:py + ph, px:px + pw] = np.clip(
            panel * 0.35 + 255 * 0.65, 0, 255).astype(np.uint8)
        self.assertIsNone(s.solve(faded, 'quick_check', (px, py, pw, ph)))

    def test_every_fish_is_chart_sized(self):
        # A recognized fish is one of the chart's own sprites, drawn at
        # chart scale: no traced region may outgrow the biggest sprite's
        # box - the sand slabs and rock formations the old aspect-only
        # shape check let through were wider than any fish in the chart.
        for path in sorted((FIX / 'captcha').glob('[0-9]*.jpg')):
            if path.name == '4.jpg':
                continue  # wider crop: the panel frame itself is not found
            with self.subTest(name=path.name):
                image = cv2.imread(str(path))
                state, data = v.analyse(image)
                px, py, pw, ph = data
                maxw, maxh = s._chart_max(pw / 554.0)
                for x, y, w, h, *_ in s.find_fish(image[py:py + ph, px:px + pw]):
                    self.assertLessEqual(w, maxw, (x, y, w, h))
                    self.assertLessEqual(h, maxh, (x, y, w, h))

    def test_every_captcha_is_answered(self):
        for path in sorted((FIX / 'captcha').glob('[0-9]*.jpg')):
            if path.name == '4.jpg':
                continue  # wider crop: the panel frame itself is not found
            with self.subTest(name=path.name):
                image = cv2.imread(str(path))
                state, data = v.analyse(image)
                plan = s.solve(image, state, data)
                self.assertIsNotNone(plan, path.name)
                self.assertGreaterEqual(plan['fish'], 2)


class EventCaptures(unittest.TestCase):
    """Recorded Quick checks, including mid-fade captures that must be rejected."""

    def test_water_does_not_win_over_jumping_fish(self):
        for name, x, y in [('tuna_splash', 240, 332), ('goldfish_water', 68, 304),
                           ('goldfish_splash', 772, 303), ('tuna_low', 912, 355)]:
            with self.subTest(name):
                fish = s.find_fish(frame(name + '.webp'))
                self.assertEqual(len(fish), 3)
                self.assertAlmostEqual(fish[-1][-2], x, delta=29)
                self.assertAlmostEqual(fish[-1][-1], y, delta=24)

    def test_recorded_prompts(self):
        cases = [('math_chat', '26'), ('math_scenery', '31'), ('number_touching', '6655'),
                 ('letters_crossed', 'GLFGK'), ('count_shapes', '7'), ('odd_circle', 'Box 2')]
        for name, answer in cases:
            with self.subTest(name):
                image = frame(name + '.webp')
                plan = s.solve(image, *v.analyse(image))
                self.assertIsNotNone(plan)
                self.assertEqual(plan.get('text', plan.get('part')), answer)

    def test_white_washed_event_captures_are_rejected(self):
        for name in ('picture_tiny_event.jpg', 'picture_sparse_event.jpg'):
            with self.subTest(name):
                image = frame(name)
                state, data = v.analyse(image)
                self.assertIsNone(s.solve(image, state, data), name)


class Synthetic(unittest.TestCase):
    """Unseen panels built from the sprite chart: random species, flips,
    jump tilts and layouts at other panel scales. The solver must find
    the smallest fish without ever having seen these scenes."""

    def make_panel(self, scale, seed, species=None):
        rng = np.random.default_rng(seed)
        w, h = int(554 * scale), int(320 * scale)
        img = np.zeros((h, w, 3), np.uint8)
        img[:] = (177, 124, 7)
        img[int(h * 0.62):int(h * 0.68)] = (150, 145, 115)
        img[int(h * 0.68):] = (205, 135, 85)
        cv2.ellipse(img, (int(w * 0.8), int(h * 0.45)),
                    (int(90 * scale), int(70 * scale)), 0, 0, 360, (165, 125, 40), -1)
        species = species or str(rng.choice(s._SPECIES))
        sprite = cv2.imread(str(ROOT / 'assets' / 'sprites' / f'huge_{species}.png'))
        mask = cv2.imread(str(ROOT / 'assets' / 'sprites' / f'huge_{species}_mask.png'), 0)
        ys, xs = np.nonzero(mask > 127)
        sprite = sprite[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        mask = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        truth = []
        for tier_scale in (0.48, 0.78, 0.94):
            sp, mk = sprite, mask
            if rng.random() < 0.5:
                sp, mk = cv2.flip(sp, 1), cv2.flip(mk, 1)
            angle = float(rng.uniform(-30, 30))
            sp, mk = s._rotate_sprite(sp, mk, angle)
            sc = scale * tier_scale * rng.uniform(0.95, 1.05)
            sp = cv2.resize(sp, None, fx=sc, fy=sc, interpolation=cv2.INTER_LINEAR)
            mk = cv2.resize(mk, None, fx=sc, fy=sc, interpolation=cv2.INTER_NEAREST)
            sh, sw = sp.shape[:2]
            for _try in range(40):
                x = int(rng.integers(10, max(w - sw - 10, 11)))
                y = int(rng.integers(int(55 * scale), max(int(h * 0.62) - sh, int(56 * scale))))
                if all(x + sw < tx or tx + tw < x or y + sh < ty or ty + th < y
                       for _, tx, ty, tw, th in truth):
                    break
            sel = mk > 127
            roi = img[y:y + sh, x:x + sw]
            roi[sel] = sp[sel]
            img[y:y + sh, x:x + sw] = roi
            truth.append((int(sel.sum()), x, y, sw, sh))
        return img, truth

    def test_smallest_on_unseen_panels(self):
        for scale, seed in ((1.0, 100), (1.77, 101)):
            with self.subTest(scale=scale):
                panel, truth = self.make_panel(scale, seed)
                fish = s.find_fish(panel)
                self.assertEqual(len(fish), 3)
                smallest = min(truth)
                pick = min(fish, key=lambda f: f[4])
                _, tx, ty, tw, th = smallest
                self.assertTrue(
                    tx <= pick[5] < tx + tw and ty <= pick[6] < ty + th,
                    f'pick {pick} not inside smallest sprite {smallest}')

    def test_non_normal_water_species(self):
        # One representative per non-Normal water, including light-eyed species
        # with no dark pupil pixels (lavafish, radioactive_fish, icefish, lovefish, balloonfish).
        samples = (
            ('lavafish', 201),
            ('radioactive_fish', 202),
            ('icefish', 203),
            ('lovefish', 204),
            ('balloonfish', 205),
            ('burnt_fish', 206),
            ('snowman_fish', 207),
            ('moonfish', 208),
        )
        for species, seed in samples:
            with self.subTest(species=species):
                panel, truth = self.make_panel(1.0, seed, species=species)
                fish = s.find_fish(panel)
                self.assertGreaterEqual(len(fish), 2)
                smallest = min(truth)
                pick = min(fish, key=lambda f: f[4])
                _, tx, ty, tw, th = smallest
                self.assertTrue(
                    tx <= pick[5] < tx + tw and ty <= pick[6] < ty + th,
                    f'{species}: pick {pick} not inside smallest sprite {smallest}')

    def test_all_species_sprites_present(self):
        self.assertEqual(len(s._SPECIES), 30)
        for species in s._SPECIES:
            for tier in s._TIERS:
                img = cv2.imread(str(ROOT / 'assets' / 'sprites' / f'{tier}_{species}.png'))
                mk = cv2.imread(str(ROOT / 'assets' / 'sprites' / f'{tier}_{species}_mask.png'), 0)
                self.assertIsNotNone(img, f'missing {tier}_{species}.png')
                self.assertIsNotNone(mk, f'missing {tier}_{species}_mask.png')
                self.assertGreater(int((mk > 127).sum()), 0, f'empty mask {tier}_{species}')


if __name__ == '__main__':
    unittest.main()
