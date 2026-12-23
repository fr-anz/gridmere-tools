"""Read Gridmere's fishing state from a BGR screen frame.

Colours were measured from 1920x1080 captures of the Wine client. Every detector
locates its element by colour and shape instead of fixed coordinates, so the
minigame and dialogs are found wherever the game draws them.
"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

# RGB reference colours.
TRACK_BORDER = (0, 175, 254)
FISH_IN_BOX = (0, 254, 0)
FISH_OUTSIDE = (0, 33, 111)
BOX_BORDER = ((94, 204, 60), (82, 170, 35), (78, 167, 35))
PROGRESS_FILL = ((37, 201, 254), (18, 160, 241))
SELL_GREEN = (47, 254, 0)
BUTTON_BLUE = (0, 171, 253)
INPUT_WHITE = (254, 254, 254)
DIALOG_BG = (22, 58, 110)


def mask(frame, rgb, tol):
    """Pixels within `tol` of `rgb` on every channel (frame is BGR)."""
    r, g, b = rgb
    lo = np.array([max(b - tol, 0), max(g - tol, 0), max(r - tol, 0)], np.uint8)
    hi = np.array([min(b + tol, 255), min(g + tol, 255), min(r + tol, 255)], np.uint8)
    return cv2.inRange(frame, lo, hi) > 0


def any_mask(frame, colours, tol):
    out = np.zeros(frame.shape[:2], bool)
    for rgb in colours:
        out |= mask(frame, rgb, tol)
    return out


def runs(flags):
    """[(start, end_exclusive)] of consecutive True entries."""
    padded = np.concatenate(([False], np.asarray(flags, bool), [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    return list(zip(edges[::2], edges[1::2]))


def blobs(binary, min_w, min_h, min_fill=0.6):
    """Bounding boxes (x, y, w, h) of solid rectangular regions."""
    n, _, stats, _ = cv2.connectedComponentsWithStats(binary.astype(np.uint8), connectivity=8)
    found = []
    for x, y, w, h, area in stats[1:n]:
        if w >= min_w and h >= min_h and area >= min_fill * w * h:
            found.append((int(x), int(y), int(w), int(h)))
    return found


# --- bite -------------------------------------------------------------------

def _has_black_band(region, strip, threshold):
    row_fill = mask(region, (0, 0, 0), 9).mean(axis=1)
    if row_fill.size < strip:
        return float(row_fill.mean()) >= threshold
    return float(np.convolve(row_fill, np.ones(strip) / strip, mode='valid').max()) >= threshold


def bite(frame, threshold=0.85):
    """The bite cut-scene letterboxes the screen with slanted black bars.

    The bars are thickest at the top-right and bottom-left, so sample a strip
    along each of those edges. The game HUD stays drawn over the top-left corner.
    """
    h, w = frame.shape[:2]
    strip = max(h // 40, 4)
    band = max(h // 5, strip)
    if not (_has_black_band(frame[:band, w * 45 // 100: w * 70 // 100], strip, threshold)
            and _has_black_band(frame[h - band:, w // 10: w * 45 // 100], strip, threshold)):
        return False
    mid = mask(frame[h * 35 // 100: h * 65 // 100, w * 25 // 100: w * 75 // 100], (0, 0, 0), 9)
    return float(mid.mean()) < threshold


# --- minigame ---------------------------------------------------------------

@dataclass
class Minigame:
    left: int          # track x extent (screen pixels within the frame)
    right: int
    top: int           # inner track rows
    bottom: int
    box: tuple | None  # (left, right) of the player's box
    fish: float | None  # fish centre x
    fish_in_box: bool
    progress: float    # 0..1 fill of the catch bar

    @property
    def box_centre(self):
        return None if self.box is None else (self.box[0] + self.box[1]) / 2

    @property
    def width(self):
        return self.right - self.left


def scaled_deadband(deadband, track_width, ref_width=806) -> float:
    """Scale steering tolerance from the 1080p track (x=557..1363 exclusive)."""
    if deadband <= 0:
        return 0.0
    return deadband * max(0.5, min(2.5, track_width / ref_width))


def minigame(frame, search_height=0.45):
    """Find the CATCH THE FISH track from the geometry of its blue borders."""
    h, w = frame.shape[:2]
    region = frame[:int(h * search_height)]
    for tolerance in (12, 5):
        # A bright sky can match the broad range used for compressed captures.
        border = mask(region, TRACK_BORDER, tolerance)
        if (bounds := _track_bounds(border, w * 0.2)) is not None:
            game = _read_track(frame, *bounds)
            if game.box is not None or game.fish is not None:
                return game
    return None


def _track_bounds(border, min_width):
    wide = border.sum(axis=1) >= min_width
    bands = []
    for start, end in runs(wide):
        columns = np.flatnonzero(border[start:end].any(axis=0))
        left, right = int(columns[0]), int(columns[-1]) + 1
        if columns.size >= 0.85 * (right - left):
            bands.append((start, end, left, right))

    for index, (start, top, left, right) in enumerate(bands):
        width = right - left
        if width >= border.shape[1] * 0.9:
            continue
        for bottom, end, lower_left, lower_right in bands[index + 1:]:
            height = bottom - top
            if height > width / 8:
                break
            if height < width / 22:
                continue
            if top - start > height * 0.35 or end - bottom > height * 0.35:
                continue
            if max(abs(left - lower_left), abs(right - lower_right)) > 0.05 * width:
                continue
            if float(border[top:bottom, left:right].mean()) >= 0.2:
                continue
            return left, right, top, bottom, end
    return None


def _track_fish(inner):
    """Locate one fish using both of its track colours."""
    height = inner.shape[0]
    bright = mask(inner, FISH_IN_BOX, 30) & (inner[:, :, 2] < 25)
    dark = mask(inner, FISH_OUTSIDE, 8)
    pixels = bright | dark
    # Join nearby pieces of the sprite, then measure only original pixels.
    gap = max(3, height // 5) | 1
    joined = cv2.morphologyEx(pixels.astype(np.uint8), cv2.MORPH_CLOSE,
                             np.ones((3, gap), np.uint8))
    _, labels, stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    best = None
    best_area = 0
    min_columns = max(5, height // 7)
    for label, (x, y, w, h, _) in enumerate(stats[1:], start=1):
        if not min_columns <= w <= 2 * height or h < height / 4:
            continue
        rows, cols = slice(y, y + h), slice(x, x + w)
        component = (labels[rows, cols] == label) & pixels[rows, cols]
        area = int(component.sum())
        xs = np.flatnonzero(component.sum(axis=0) >= 3)
        if xs.size < min_columns or area <= best_area:
            continue
        green_columns = (bright[rows, cols] & component).sum(axis=0) >= 3
        best = x + float(np.median(xs)), int(green_columns.sum()) >= min_columns
        best_area = area
    return best if best is not None else (None, False)


def _read_track(frame, left, right, top, bottom, border_end):
    height = bottom - top
    pad = max(1, round(height * 12 / 58))
    fish, in_box = _track_fish(frame[top:bottom, left:right])
    if fish is not None:
        fish += left

    frame_h = frame.shape[0]
    region = frame[max(top - pad, 0):min(border_end + pad, frame_h), left:right]
    edge = any_mask(region, BOX_BORDER, 16)
    cols = np.flatnonzero(edge.sum(axis=0) >= height * 0.5)
    box = None
    if cols.size >= 2:
        box = (left + int(cols.min()), left + int(cols.max()) + 1)

    bar = frame[border_end + 1:min(border_end + 2 * pad, frame_h), left:right]
    filled = any_mask(bar, PROGRESS_FILL, 17).sum(axis=0) >= 3
    progress = 0.0
    if bar.size:
        lit = np.flatnonzero(filled)
        progress = float((lit.max() + 1) / filled.size) if lit.size else 0.0
    return Minigame(left, right, top, bottom, box, fish, in_box, progress)


# --- dialogs ----------------------------------------------------------------

@dataclass
class Button:
    x: int
    y: int
    w: int
    h: int

    @property
    def centre(self):
        # Matched strips are the top of the button; aim a little lower, at the label.
        return self.x + self.w // 2, self.y + self.h


def _blue_result_buttons(frame):
    """Find blue button faces across both halves of their gradient."""
    blue = cv2.inRange(frame, (232, 140, 0), (255, 193, 22))
    # Confetti and JPEG edges can cut through an otherwise solid face.
    return cv2.morphologyEx(blue, cv2.MORPH_CLOSE, np.ones((5, 31), np.uint8))


def fish_caught(frame):
    """Return (sell, keep) buttons of the Fish Caught! dialog, or None."""
    # The lower half of each button is a darker gradient and the label splits it,
    # so the solid top strip (about 20 px at 1080p) is what gets matched.
    green = mask(frame, SELL_GREEN, 26) & (frame[:, :, 2] > 25)
    if green.sum() < 1500:  # cheap rejection before connected components
        return None
    sells = blobs(green, 120, 14)
    if not sells:
        return None
    blues = blobs(_blue_result_buttons(frame), 120, 14, 0.5)
    for sx, sy, sw, sh in sells:
        for bx, by, bw, bh in blues:
            if abs(by - sy) <= 12 and 0 < bx - (sx + sw) < sw and abs(bw - sw) < sw * 0.22:
                return Button(sx, sy, sw, min(sh, max(1, bh // 2))), Button(bx, by, bw, bh // 2)
    return None


def quick_check(frame):
    """The 'Still there?' prompt: a white answer box directly above a blue Submit button."""
    # The box turns slightly off-white with a blue rim while focused.
    white = mask(frame, INPUT_WHITE, 22)
    if white.sum() < 3600:
        return None
    inputs = blobs(white, 180, 20, 0.5)
    if not inputs:
        return None
    blues = blobs(mask(frame, BUTTON_BLUE, 20), 180, 14)
    for ix, iy, iw, ih in inputs:
        for bx, by, bw, bh in blues:
            if abs(bx - ix) <= 15 and 0 < by - (iy + ih) <= 70:
                return Button(ix, iy, iw, ih), Button(bx, by, bw, bh)
    return None


def item_found(frame):
    """'Something on the line!': one blue Nice button alone on the dialog panel."""
    blue = _blue_result_buttons(frame)
    if np.count_nonzero(blue) < 3000:
        return None
    h, w = frame.shape[:2]
    for x, y, bw, bh in blobs(blue, 180, 30, 0.5):
        if not 3.5 <= bw / bh <= 9 or bh > 80:
            continue
        cy = y + bh // 2
        # Dialog panel on both sides and above, not the edge of some other widget.
        probes = [(x - 15, cy), (x + bw + 15, cy), (x + bw // 2, y - 6)]
        if not all(0 <= px < w and 0 <= py < h for px, py in probes):
            continue
        if not all(mask(frame[py:py + 1, px:px + 1], DIALOG_BG, 32).all() for px, py in probes):
            continue
        # The Quick check's Submit button has a solid white answer box above it;
        # text lines above the Nice button never fill most of a row.
        above = mask(frame[max(y - 90, 0):y, x:x + bw], INPUT_WHITE, 22)
        if (above.mean(axis=1) > 0.8).any():
            continue
        # The Keep button of a Fish Caught! dialog has a green Sell button beside it,
        # possibly lightened by the mouse hovering it: reject any green block there.
        if x:
            side = frame[y:y + bh, max(x - 2 * bw, 0):x].astype(np.int16)
            b, g, r = cv2.split(side)
            greenish = (g > 170) & (g - r > 60) & (g - b > 60)
            if blobs(greenish, int(bw * 0.65), max(8, bh // 4)):
                continue
        return Button(x, y, bw, bh // 2)
    return None


@dataclass
class GridCheck:
    canvas: tuple      # (x, y, w, h) of the 6-part picture
    buttons: tuple     # 6 Buttons in row-major order: TL, TM, TR, BL, BM, BR


def grid_check(frame):
    """6-part shape Quick check: a 2x3 grid of blue buttons below a light picture canvas."""
    blue = cv2.inRange(frame, (232, 140, 0), (255, 193, 22))
    if np.count_nonzero(blue) < 6000:
        return None
    closed = cv2.morphologyEx(blue, cv2.MORPH_CLOSE, np.ones((11, 5), np.uint8))
    raw = blobs(closed, 80, 16, 0.5)
    if len(raw) < 6:
        return None
    raw.sort(key=lambda b: (b[1], b[0]))
    rows = []
    for box in raw:
        for row in rows:
            if abs(box[1] - row[0][1]) <= max(12, int(row[0][3] * 0.4)):
                row.append(box)
                break
        else:
            rows.append([box])
    rows = [sorted(r, key=lambda b: b[0]) for r in rows if len(r) == 3]
    h, w = frame.shape[:2]
    for i in range(len(rows) - 1):
        r0, r1 = rows[i], rows[i + 1]
        all6 = r0 + r1
        ws, hs = [b[2] for b in all6], [b[3] for b in all6]
        if max(ws) > min(ws) * 1.18 or max(hs) > min(hs) * 1.35:
            continue
        bw, bh = int(np.median(ws)), int(np.median(hs))
        if not (2.5 <= bw / max(bh, 1) <= 10.0):
            continue
        if any(abs(r0[c][0] - r1[c][0]) > max(12, bw * 0.1) for c in range(3)):
            continue
        if any(not (0 < row[c + 1][0] - (row[c][0] + row[c][2]) < bw * 0.5)
               for row in (r0, r1) for c in range(2)):
            continue
        vgap = r1[0][1] - (r0[0][1] + r0[0][3])
        if not (0 < vgap < bh * 2.0):
            continue
        x_lo = max(0, r0[0][0] - int(bw * 0.25))
        x_hi = min(w, r0[2][0] + r0[2][2] + int(bw * 0.25))
        y_hi = r0[0][1]
        y_lo = max(0, y_hi - int(bw * 2.2))
        if y_hi - y_lo < 60 or x_hi - x_lo < 120:
            continue
        hsv = cv2.cvtColor(frame[y_lo:y_hi, x_lo:x_hi], cv2.COLOR_BGR2HSV)
        light = ((hsv[:, :, 2] >= 165) & (hsv[:, :, 1] <= 70)).astype(np.uint8)
        k = max(7, int(round(bw * 0.07)) | 1)
        light = cv2.morphologyEx(light, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8)) > 0
        cands = [b for b in blobs(light, int(bw * 1.1), int(bh * 2.0), 0.7)
                 if 1.3 <= b[2] / max(b[3], 1) <= 3.2]
        if not cands:
            continue
        cx, cy, cw, ch = max(cands, key=lambda b: b[2] * b[3])
        buttons = tuple(Button(x, y, ww, hh // 2) for x, y, ww, hh in all6)
        return GridCheck((x_lo + cx, y_lo + cy, cw, ch), buttons)
    return None


from gridmere_fisher.config import assets_dir

HEADER_FILE = assets_dir() / 'quick_check_header.png'
HEADER_SCALE = 0.35
HEADER_SCALES = (1.0, 1.25, 1.5, 2.0, 0.92)


@lru_cache(maxsize=1)
def _header_templates():
    # Darkest channel of the 1080p "Quick check" title: white text stays bright,
    # its outline and the navy panel stay dark, whatever is behind the dialog.
    try:
        raw = np.frombuffer(HEADER_FILE.read_bytes(), np.uint8)
        template = cv2.imdecode(raw, cv2.IMREAD_GRAYSCALE)
    except OSError:
        template = None
    if template is None:
        raise RuntimeError(f'Missing {HEADER_FILE}')
    return tuple(
        cv2.resize(template, None, fx=HEADER_SCALE * sc, fy=HEADER_SCALE * sc,
                   interpolation=cv2.INTER_AREA)
        for sc in HEADER_SCALES
    )


def quick_check_header(frame, threshold=0.8):
    """Any Quick check (sums, picture questions, ...) by its "Quick check" title.

    Only the middle of the screen is searched, where dialogs appear.
    Returns the title's (x, y) or None.
    """
    h, w = frame.shape[:2]
    x0, y0 = w // 8, h // 10
    region = frame[y0:h - h // 10, x0:w - w // 8]
    gray = cv2.resize(region, None, fx=HEADER_SCALE, fy=HEADER_SCALE,
                      interpolation=cv2.INTER_AREA).min(axis=2)
    sh, sw = gray.shape
    for template in _header_templates():
        if template.shape[0] >= sh or template.shape[1] >= sw:
            continue
        scores = cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED)
        _, best, _, (bx, by) = cv2.minMaxLoc(scores)
        if best >= threshold:
            return x0 + int(bx / HEADER_SCALE), y0 + int(by / HEADER_SCALE)
    return None


CHALLENGE_FRAME = (0, 175, 255)


def challenge_panel(frame):
    """Picture checks ("TAP THE SMALLEST FISH", ...): a large panel framed by a
    4 px bright blue line. Returns its (x, y, w, h) or None.

    Other things in that blue are either short (the minigame track, ~75 px tall)
    or solid (buttons), so require a tall, hollow box outlined on top and sides.
    """
    ring = mask(frame, CHALLENGE_FRAME, 14)
    if ring.sum() < 2000:
        return None
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ring.astype(np.uint8), connectivity=8)
    for x, y, w, h, area in stats[1:n]:
        if w < 350 or h < 220 or area > 0.25 * w * h:
            continue
        part = ring[y:y + h, x:x + w]
        # The bright line runs along the top and both sides (the bottom edge is a
        # darker blue); effects such as confetti can hide part of one side.
        top = part[:10].any(axis=0).mean()
        left, right = part[:, :10].any(axis=1).mean(), part[:, -10:].any(axis=1).mean()
        if top >= 0.8 and max(left, right) >= 0.8 and min(left, right) >= 0.5:
            return int(x), int(y), int(w), int(h)
    return None


def blocking_modal(frame):
    """Return the bounds of an unfamiliar centred dialog, never a click target."""
    height, width = frame.shape[:2]
    panels = blobs(mask(frame, DIALOG_BG, 20), max(160, width // 8),
                   max(80, height // 12), 0.6)
    for x, y, w, h in panels:
        if not (0 < x and x + w < width and 0 < y and y + h < height):
            continue
        if abs(x + w / 2 - width / 2) > width * 0.08 or abs(y + h / 2 - height / 2) > height * 0.1:
            continue
        if not 1 <= w / h <= 5:
            continue

        panel = frame[y:y + h, x:x + w]
        blue = mask(panel, BUTTON_BLUE, 24)
        # Warning buttons can also be red or amber (BGR).
        warm = cv2.inRange(panel, (0, 0, 200), (105, 205, 255)) > 0
        buttons = blobs(blue | warm, max(40, w // 8), max(12, h // 16), 0.55)
        if len(buttons) == 1:
            bx, by, bw, bh = buttons[0]
            if not (2 <= bw / bh <= 10 and by >= h * 0.5 and abs(bx + bw / 2 - w / 2) <= w * 0.1):
                continue
        elif not buttons:
            # A thin frame alone is evidence only if all four sides are present.
            pad = min(x, y, width - x - w, height - y - h, max(4, h // 24))
            ring = mask(frame[y-pad:y+h+pad, x-pad:x+w+pad], CHALLENGE_FRAME, 14)
            if not all(side.any(axis=0).mean() >= 0.8 for side in
                       (ring[:pad], ring[-pad:], ring[:, :pad].T, ring[:, -pad:].T)):
                continue
        else:
            continue

        # Known dialogs take precedence, including picture checks with blue frames.
        if any(detect(frame) is not None for detect in
               (minigame, fish_caught, item_found, quick_check, grid_check,
                challenge_panel, quick_check_header)):
            return None
        return x, y, w, h
    return None


def analyse(frame):
    """Classify one frame. The cheap detectors run first; a dialog dims the scene
    beneath it, so it never coexists with a readable minigame or bite."""
    if (m := minigame(frame)) is not None:
        return 'minigame', m
    if bite(frame):
        return 'bite', None
    if (q := quick_check(frame)) is not None:
        return 'quick_check', q
    if (q := grid_check(frame)) is not None:
        return 'quick_check', q
    if (q := quick_check_header(frame)) is not None:
        return 'quick_check', q
    if (q := challenge_panel(frame)) is not None:
        return 'quick_check', q
    if (d := fish_caught(frame)) is not None:
        return 'caught', d
    if (b := item_found(frame)) is not None:
        return 'item', b
    return 'idle', None
