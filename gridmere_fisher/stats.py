"""Session and all-time fishing stats, including the gold/blue coin counters.

The counters are read from the HUD in the top-left of the game frame. Reading the
digits needs Tesseract (`sudo pacman -S tesseract tesseract-data-eng`).
"""
import subprocess
import time

import cv2
import numpy as np

from gridmere_fisher.config import find_tesseract, subprocess_kwargs

# (x0, y0, x1, y1) of the digits right of each coin icon at 1920x1080.
HUD = {'gold': (66, 172, 330, 222), 'blue': (66, 225, 330, 275)}


def _find_hud(frame):
    """Find the gold coin (or blue coin fallback) and return (sx, sy, ox, oy), or None."""
    h, w = frame.shape[:2]
    b, g, r = cv2.split(frame[:h * 6 // 10, :w // 10].astype(np.int16))
    yellow = (r > 165) & (g > 90) & (g - b > 55) & (r - b > 85)
    _, _, stats, _ = cv2.connectedComponentsWithStats(yellow.astype(np.uint8),
                                                      connectivity=4)
    candidates = []
    for x, y, width, height, area in stats[1:]:
        if height == 0:
            continue
        scale = (width + height) / (2 * 48.5)
        if not (scale >= 0.4 and 0.85 <= width / height <= 1.15
                and area >= 0.45 * width * height):
            continue
        cx, cy = x + width / 2, y + height / 2
        ox, oy = cx - 37.5 * scale, cy - 197.5 * scale
        if oy < -20 * scale or ox < -25 * scale:
            continue
        by0, by1 = int(cy + 31 * scale), min(h, int(cy + 79 * scale))
        bx0, bx1 = max(0, int(cx - 24 * scale)), min(w, int(cx + 24 * scale))
        if by1 <= by0 or bx1 <= bx0:
            continue
        pb, _, pr = cv2.split(frame[by0:by1, bx0:bx1].astype(np.int16))
        if float(((pb > 140) & (pb - pr > 50)).mean()) < 0.4:
            continue
        candidates.append((x, -area, (scale, scale, ox, oy)))
    if candidates:
        return min(candidates)[2]

    blue = (b > 155) & (b - r > 65)
    _, _, bstats, _ = cv2.connectedComponentsWithStats(blue.astype(np.uint8),
                                                       connectivity=4)
    for x, y, width, height, area in bstats[1:]:
        if height == 0:
            continue
        scale = (width + height) / (2 * 48.5)
        if not (scale >= 0.4 and 0.85 <= width / height <= 1.15
                and area >= 0.45 * width * height):
            continue
        cx, cy_b = x + width / 2, y + height / 2
        cy = cy_b - 56.0 * scale
        ox, oy = cx - 37.5 * scale, cy - 197.5 * scale
        if oy < -20 * scale or ox < -25 * scale:
            continue
        gy0, gy1 = max(0, int(cy - 24 * scale)), min(h, int(cy + 24 * scale))
        gx0, gx1 = max(0, int(cx - 24 * scale)), min(w, int(cx + 24 * scale))
        if gy1 <= gy0 or gx1 <= gx0:
            continue
        gb, gg, gr = cv2.split(frame[gy0:gy1, gx0:gx1].astype(np.int16))
        if float(((gr > 165) & (gg > 90) & (gg - gb > 55) & (gr - gb > 85)).mean()) < 0.4:
            continue
        candidates.append((x, -area, (scale, scale, ox, oy)))
    return min(candidates)[2] if candidates else None


def _hud_layout(frame):
    """Find the gold coin and recover (sx, sy, ox, oy) of the HUD."""
    found = _find_hud(frame)
    if found is not None:
        return found
    h, w = frame.shape[:2]
    return w / 1920, h / 1080, 0.0, 0.0


def hud_crop(frame, which):
    return _crop(frame, which, _hud_layout(frame))


def _crop(frame, which, layout):
    sx, sy, ox, oy = layout
    x0, y0, x1, y1 = HUD[which]
    return frame[max(0, int(oy + y0 * sy)):max(0, int(oy + y1 * sy)),
                 max(0, int(ox + x0 * sx)):max(0, int(ox + x1 * sx))]


def ocr_available():
    return find_tesseract() is not None


_glyph_cache = {}


def _read_glyph(glyph):
    """One digit from its white mask. The HUD renders digits pixel-identically,
    so each distinct bitmap is sent to Tesseract once and then cached."""
    key = (glyph.shape, glyph.tobytes())
    if key in _glyph_cache:
        return _glyph_cache[key]
    tesseract = find_tesseract()
    if not tesseract:
        return None
    target = 90
    scale = target / max(glyph.shape[0], 1)
    nw = max(1, round(glyph.shape[1] * scale))
    interp = cv2.INTER_NEAREST if scale >= 1 else cv2.INTER_AREA
    digit = None
    for erode in (False, True):
        src = cv2.erode(glyph.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0 if erode else glyph
        if not src.any():
            continue
        ink = np.where(src, 0, 255).astype(np.uint8)
        ink = cv2.resize(ink, (nw, target), interpolation=interp)
        ink = cv2.copyMakeBorder(ink, 30, 30, 30, 30, cv2.BORDER_CONSTANT, value=255)
        ok, png = cv2.imencode('.png', ink)
        if not ok:
            continue
        try:
            out = subprocess.run([tesseract, 'stdin', 'stdout', '--psm', '10',
                                  '-c', 'tessedit_char_whitelist=0123456789'],
                                 input=png.tobytes(), capture_output=True, timeout=5,
                                 **subprocess_kwargs()).stdout.decode(errors='replace').strip()
        except (OSError, subprocess.SubprocessError):
            return None
        if len(out) == 1 and out.isdigit():
            digit = out
            break
    if digit is not None:
        _glyph_cache[key] = digit
    return digit


def read_number(crop):
    """The white HUD number in `crop` -> int, or None if any part is unreadable.

    Whole-number OCR merges the game's tightly spaced "11" into one "1", so the
    digits are split apart first (the dark outline separates them) and read one
    at a time. Commas are recognised by size and must group digits by three.
    """
    if crop.size == 0:
        return None
    ch, cw = crop.shape[:2]
    white = (crop.min(axis=2) >= 225).astype(np.uint8)
    dark = crop.max(axis=2) <= 130
    n, labels, stats, _ = cv2.connectedComponentsWithStats(white, connectivity=4)
    if n <= 1:
        return None
    pad = 2
    kernel = np.ones((3, 3), np.uint8)
    outlined = []
    for i in range(1, n):
        x, y, w, h, area = (int(v) for v in stats[i])
        if area <= 5:
            continue
        y0, y1 = max(0, y - pad), min(ch, y + h + pad)
        x0, x1 = max(0, x - pad), min(cw, x + w + pad)
        comp = (labels[y0:y1, x0:x1] == i).astype(np.uint8)
        ring = (cv2.dilate(comp, kernel) & (1 - comp)) > 0
        if not ring.any() or float(dark[y0:y1, x0:x1][ring].mean()) < 0.25:
            continue
        outlined.append((x, y, w, h, area, i))
    if not outlined:
        return None
    outlined.sort(key=lambda r: r[0])
    first = None
    for item in outlined:
        x, y, w, h, area, i = item
        if x > ch * 0.85:
            break
        if 0.42 * ch <= h <= 0.78 * ch and w <= h * 1.1:
            first = item
            break
    if first is None:
        return None
    ref_x, ref_y, _, ref_h, _, _ = first
    tol = max(3.0, ref_h * 0.14)
    digits = [it for it in outlined
              if it[0] >= ref_x and abs(it[1] - ref_y) <= tol and abs(it[3] - ref_h) <= tol]
    commas = [it for it in outlined
              if it[0] > ref_x and 0.18 * ref_h <= it[3] <= 0.50 * ref_h and it[2] <= ref_h * 0.55
              and ref_y + ref_h * 0.55 <= it[1] <= ref_y + ref_h * 0.90
              and it[1] + it[3] <= ref_y + ref_h * 1.30]
    gap_plain = max(12.0, ref_h * 0.45)
    gap_comma = max(26.0, ref_h * 0.95)
    text, last_right = '', None
    for x, y, w, h, area, i in digits:
        if last_right is not None:
            gap = x - last_right
            has_comma = any(last_right < cx and cx + cw_ < x for cx, _, cw_, _, _, _ in commas)
            if has_comma and gap <= gap_comma:
                text += ','
            elif gap <= gap_plain:
                pass
            elif gap <= gap_comma:
                return None  # comma-sized gap without a readable comma; skip rather than truncate
            else:
                break  # anything far to the right is not part of the number
        if w > ref_h * 1.1:
            return None  # glyphs merged; skip this reading rather than guess
        last_right = x + w
        digit = _read_glyph(labels[y:y + h, x:x + w] == i)
        if digit is None:
            return None
        text += digit
    groups = text.split(',')
    if not text or not groups[0] or len(groups[0]) > 3 or any(len(g) != 3 for g in groups[1:]):
        return None
    return int(text.replace(',', ''))


class Counter:
    """Accept a reading only when two in a row agree, so one bad OCR pass is ignored."""

    def __init__(self):
        self.first = None
        self.value = None
        self.pending = None

    def feed(self, reading):
        if reading is None:
            return
        if reading == self.pending:
            self.value = reading
            if self.first is None:
                self.first = reading
        self.pending = reading

    @property
    def earned(self):
        return None if self.first is None else self.value - self.first


class Session:
    def __init__(self):
        self.started = time.monotonic()
        self.coins = {'gold': Counter(), 'blue': Counter()}
        self.ocr = ocr_available()
        self.last_read = float('-inf')
        self.refresh_until = self.started + 2
        self.paused_at = None
        self.paused_seconds = 0.0
        self.layout = None

    def set_paused(self, paused, now):
        if paused and self.paused_at is None:
            self.paused_at = now
        elif not paused and self.paused_at is not None:
            self.paused_seconds += now - self.paused_at
            self.paused_at = None

    def active_time(self, now):
        return (self.paused_at if self.paused_at is not None else now) - self.paused_seconds

    def refresh_wallet(self, now):
        self.refresh_until = now + 3
        self.last_read = float('-inf')

    def read_coins(self, frame, now):
        """Confirm wallet readings quickly at session start and after collection."""
        blue = self.coins['blue']
        confirming = blue.pending is not None and blue.pending != blue.value
        interval = 0.25 if now < self.refresh_until or confirming else 2.0
        if not self.ocr or now - self.last_read < interval:
            return False
        self.last_read = now
        found = _find_hud(frame)
        if found is not None:
            self.layout = found
        layout = found or self.layout or (frame.shape[1] / 1920, frame.shape[0] / 1080, 0.0, 0.0)
        for which, counter in self.coins.items():
            counter.feed(read_number(_crop(frame, which, layout)))
        return True

    def snapshot(self, brain, now=None):
        elapsed = self.active_time(time.monotonic() if now is None else now) - self.started
        hours = max(elapsed / 3600, 1e-9)
        blue, gold = self.coins['blue'], self.coins['gold']
        landed = brain.catches + brain.items
        tries = landed + brain.losses
        return {
            'mode': 'session_paused' if self.paused_at is not None else brain.mode or 'starting',
            'elapsed': elapsed,
            'fish': brain.catches, 'items': brain.items, 'lost': brain.losses,
            'sold': brain.sold, 'kept': brain.kept,
            'checks_solved': getattr(brain, 'checks_solved', 0),
            'checks_retried': getattr(brain, 'checks_retried', 0),
            'checks_failed': getattr(brain, 'checks_failed', 0),
            'consecutive_no_bites': getattr(brain, 'consecutive_no_bites', 0),
            'per_hour': landed / hours if elapsed > 60 else None,
            'success': landed / tries if tries else None,
            'blue': blue.value, 'blue_earned': blue.earned,
            'blue_per_hour': blue.earned / hours if blue.earned is not None and elapsed > 60 else None,
            'gold': gold.value, 'gold_earned': gold.earned,
            'ocr': self.ocr,
        }
