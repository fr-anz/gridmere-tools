"""Solve Gridmere's Quick checks.

Two kinds appear over the fishing spot:

* Typed checks - "Still there? What is 12 + 15?" with a white answer box and a
  blue Submit button. The question is read off the panel above the box with
  Tesseract (as the coin counters are), the sum is computed and typed into the
  box digit by digit, then Submit is clicked.
* Picture checks - "TAP THE SMALLEST FISH" and friends: a bright blue framed
  panel with jumping fish sprites of one species at several sizes above the
  waterline. The solver matches the chart sprites in `assets/sprites/` (both flips and
  jump tilt angles) via masked grayscale correlation and colour RMSE, ranks the
  matched fish by size, and clicks the interior centre of the smallest (or
  biggest, per the title) fish.

`solve(frame, state, data)` returns a plan for the brain to execute:

    {'kind': 'type', 'text': '27', 'box': (x, y), 'submit': (x, y)}
    {'kind': 'click', 'point': (x, y)}

or None when the check cannot be solved - the brain then falls back to
bringing the game up for a human to answer.
"""
import os
import re
import subprocess

import cv2
import numpy as np

from gridmere_fisher import stats as game_stats
from gridmere_fisher import vision
from gridmere_fisher.config import find_tesseract, assets_dir, subprocess_kwargs

# --- typed checks -------------------------------------------------------------


def _ocr(crop, psm='7', whitelist=None):
    """Tesseract on an ink image: dark text on white, already upscaled by caller."""
    tesseract = find_tesseract()
    if not tesseract:
        return ''
    ok, png = cv2.imencode('.png', crop)
    if not ok:
        return ''
    cmd = [tesseract, 'stdin', 'stdout', '--psm', psm]
    if whitelist:
        cmd += ['-c', f'tessedit_char_whitelist={whitelist}']
    try:
        out = subprocess.run(cmd, input=png.tobytes(), capture_output=True,
                             timeout=5, **subprocess_kwargs()).stdout.decode(errors='replace')
    except (OSError, subprocess.SubprocessError):
        return ''
    return out.strip()


def _ink(crop, thresh=120):
    """Text mask: the panel is navy, its text is brighter on every channel."""
    ink = crop.min(axis=2) >= thresh
    out = np.where(ink, 0, 255).astype(np.uint8)
    return cv2.copyMakeBorder(out, 14, 14, 14, 14, cv2.BORDER_CONSTANT, value=255)


def _ink(crop, bright):
    """Text mask as an ink image: dark glyphs on white, ready for OCR."""
    out = np.where(bright, 0, 255).astype(np.uint8)
    return cv2.copyMakeBorder(out, 14, 14, 14, 14, cv2.BORDER_CONSTANT, value=255)


def _question_window(frame, box):
    """(x0, y0, x1, y1) of the dialog area above the answer box.

    Anchored on the box, not on the navy panel: the panel is translucent
    and its colour mask merges with the dark scene behind it, so the
    component containing the box can be the whole screen. The navy bounds
    are only trusted when they look like a dialog (not most of the frame);
    the box-anchored span covers the question either way, including the
    retry line that starts far left of the box.
    """
    fh, fw = frame.shape[:2]
    navy = vision.mask(frame, vision.DIALOG_BG, 40).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(navy, connectivity=8)
    bx, by = box.x + box.w // 2, box.y + box.h // 2
    panel = None
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if x <= bx < x + w and y <= by < y + h and w <= 0.65 * fw and h <= 0.6 * fh:
            panel = (int(x), int(y), int(w), int(h))
            break
    if panel is not None:
        px0, py0, pw, ph = panel
        x0, x1 = px0 + 8, px0 + pw - 8
        top = max(box.y - 150, py0 + 8)
    else:
        x0 = max(box.x - int(0.7 * box.w), 0)
        x1 = min(box.x + int(2.8 * box.w), fw)
        top = max(box.y - 150, 0)
    # Scenery and chat outside the panel can add yellow rows above/below
    # the equation. Keep the question inside the input's dialog column.
    return max(x0, box.x - box.w // 10), top, min(x1, box.x + 3 * box.w), box.y


def _question_line(frame, box):
    """Crop of the dialog's question: the lowest proper text line above the box.

    The search stays inside the navy dialog panel around the answer box. Ink
    is simply brightness: the words are white and the digits yellow with dark
    outlines, so bright pixels give clean glyph fills for OCR. Returns an
    upscaled ink image, or None.
    """
    x0, top, x1, _ = _question_window(frame, box)
    region = frame[top:box.y, x0:x1]
    if region.size == 0:
        return None
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    v, s = hsv[:, :, 2], hsv[:, :, 1]
    # text ink: the white words (dimmed by JPEG but still pale) or the bright
    # yellow digits; the saturated navy panel is neither
    bright = ((s <= 70) & (v >= 105)) | (v >= 150)
    rows = np.flatnonzero(bright.sum(axis=1) >= 2)
    if rows.size < 4:
        return None
    clusters = []
    for r in rows:
        if clusters and r - clusters[-1][-1] <= 4:
            clusters[-1].append(r)
        else:
            clusters.append([r])
    # a text line: tall enough for glyphs, thin enough to be one line
    lines = [c for c in clusters if 10 <= c[-1] - c[0] + 1 <= 42]
    if not lines:
        return None
    rows = lines[-1]
    cols = np.flatnonzero(bright[rows[0]:rows[-1] + 1].sum(axis=0) >= 1)
    if cols.size < 4:
        return None
    # Clip the crop at the end of the yellow sum: the '?' after it is white
    # text Tesseract reads as a 7 and glues onto the second operand.
    band = region[rows[0]:rows[-1] + 1]
    bhsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
    yellow = ((bhsv[:, :, 0] >= 18) & (bhsv[:, :, 0] <= 38)
              & (bhsv[:, :, 1] >= 120) & (bhsv[:, :, 2] >= 150))
    ycols = np.flatnonzero(yellow.sum(axis=0) >= 1)
    right = cols[-1] + 7
    if ycols.size >= 4:
        right = min(right, int(ycols[-1]) + 8)
    line = region[max(rows[0] - 6, 0):rows[-1] + 7, max(cols[0] - 6, 0):right]
    lhsv = cv2.cvtColor(line, cv2.COLOR_BGR2HSV)
    ink = ((lhsv[:, :, 1] <= 70) & (lhsv[:, :, 2] >= 105)) | (lhsv[:, :, 2] >= 150)
    return cv2.resize(_ink(line, ink), None, fx=4, fy=4, interpolation=cv2.INTER_NEAREST)


def _math_crop(frame, box):
    """The sum itself as an ink image, cropped from its yellow digits.

    Only the sum is yellow; the words around it are white. Cropping to the
    yellow span plus the operator between the digits takes the words (and
    the trailing '?', which Tesseract happily reads as a 7 and glues onto
    the second operand) out of the OCR entirely. Returns (ink, n_digits):
    the glyph count of the span - one component per digit plus one for the
    operator - is evidence the readings below can be checked against, for
    when Tesseract merges a repeated thin digit ('11' read as '1') in one
    crop but not the other. None when no yellow sum is found above the box.
    """
    x0, top, x1, _ = _question_window(frame, box)
    region = frame[top:box.y, x0:x1]
    if region.size == 0:
        return None
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    yellow = (h >= 18) & (h <= 38) & (s >= 120) & (v >= 150)
    # keep the lowest yellow row band: the question line above the box
    rows = np.flatnonzero(yellow.sum(axis=1) >= 2)
    if rows.size < 4:
        return None
    clusters = []
    for r in rows:
        if clusters and r - clusters[-1][-1] <= 4:
            clusters[-1].append(r)
        else:
            clusters.append([r])
    rows = clusters[-1]
    line = region[rows[0]:rows[-1] + 1]
    lhsv = hsv[rows[0]:rows[-1] + 1]
    yellow = yellow[rows[0]:rows[-1] + 1]
    cols = np.flatnonzero(yellow.sum(axis=0) >= 1)
    if cols.size < 4:
        return None
    # digit groups: runs of yellow columns, allowing the gap inside a digit
    groups = []
    for c in cols:
        if groups and c - groups[-1][-1] <= 3:
            groups[-1].append(c)
        else:
            groups.append([c])
    if len(groups) < 2:
        return None
    # the operator sits between the last two digit groups; widen the crop
    # from the first group to the last so it is included, '?' excluded
    x0 = max(groups[0][0] - 6, 0)
    x1 = min(groups[-1][-1] + 7, line.shape[1])
    crop = line[:, x0:x1]
    chsv = lhsv[:, x0:x1]
    ink = (((chsv[:, :, 1] <= 70) & (chsv[:, :, 2] >= 105))
           | (chsv[:, :, 2] >= 150))
    # glyphs: one connected component per digit, one for the operator
    n, _, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), 8)
    glyphs = [a for _, _, gw, gh, a in stats[1:n]
              if a >= 3 and gh >= 0.4 * ink.shape[0]]
    digits = len(glyphs) - 1 if len(glyphs) >= 3 else None
    ink_img = cv2.resize(_ink(crop, ink), None, fx=4, fy=4,
                         interpolation=cv2.INTER_NEAREST)
    return ink_img, digits


def _eval_sum(a, op, b):
    if op == '+':
        return a + b
    if op == '-':
        return a - b
    return a * b


def _sum_from_text(text):
    """'What is 12 + 15?' -> (12, '+', 15). Accepts + - x X and missed words.

    The operands the game asks about are at most two digits; a longer run
    is a misread (the '?' read as a 7 glues itself onto the second operand,
    a word's digit joins the first), so it is rejected rather than typed.
    """
    m = re.search(r'(\d+)\s*([+\-xX\u00d7])\s*(\d+)', text.replace(',', ''))
    if not m:
        return None
    a, b = m.group(1), m.group(3)
    if len(a) > 2 or len(b) > 2:
        return None
    return int(a), m.group(2), int(b)


def read_sum(frame, box):
    """The typed check's answer: int, or None if the question cannot be read.

    A wrong answer costs a retry, so no single OCR reading is trusted: the
    sum is read off its yellow digits (words and the trailing '?' cropped
    away) and off the whole question line, under several Tesseract modes,
    and only an answer at least two readings agree on - with digit groups
    matching what the yellow span shows - is returned. The brain passes
    fresh frames while the check is watched, so a frame that will not
    agree is simply read again on the next one.
    """
    readings = []

    def take(text):
        parsed = _sum_from_text(text)
        if parsed is not None:
            readings.append(parsed)

    math = _math_crop(frame, box)
    digits = None
    if math is not None:
        crop, digits = math
        for psm in ('7', '6', '13'):
            take(_ocr(crop, psm, whitelist='0123456789+-xX'))
    line = _question_line(frame, box)
    if line is not None:
        for psm in ('7', '6'):
            take(_ocr(line, psm))
            take(_ocr(line, psm, whitelist='0123456789+-xX'))
    if digits is not None:
        # The two crops fail differently - the isolated sum merges a
        # repeated thin digit, the line glues stray digits on - but they
        # cannot both invent the same digit count: keep only readings
        # whose operands total the glyphs the yellow span actually shows.
        matching = [r for r in readings if len(str(r[0])) + len(str(r[2])) == digits]
        if matching:
            readings = matching
    votes = {}
    for parsed in readings:
        votes[parsed] = votes.get(parsed, 0) + 1
    if not votes:
        return None
    ranked = sorted(votes.items(), key=lambda kv: -kv[1])
    (a, op, b), count = ranked[0]
    if count >= 2 and (len(ranked) == 1 or count > ranked[1][1]):
        return _eval_sum(a, op, b)
    return None


def _letter_canvas(frame, box):
    """Locate a light noisy picture canvas directly above the typed answer box, or None."""
    fh, fw = frame.shape[:2]
    y_hi = box.y
    y_lo = max(0, y_hi - int(box.w * 1.5))
    x_lo = max(0, box.x - int(box.w * 0.35))
    x_hi = min(fw, box.x + int(box.w * 2.5))
    if y_hi - y_lo < 40 or x_hi - x_lo < 80:
        return None
    hsv = cv2.cvtColor(frame[y_lo:y_hi, x_lo:x_hi], cv2.COLOR_BGR2HSV)
    light = ((hsv[:, :, 2] >= 150) & (hsv[:, :, 1] <= 80)).astype(np.uint8)
    k = max(7, int(round(box.w * 0.05)) | 1)
    light = cv2.morphologyEx(light, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8)) > 0
    cands = []
    for cx, cy, cw, ch in vision.blobs(light, int(box.w * 0.9), int(box.h * 2.5), 0.75):
        ax, ay = x_lo + cx, y_lo + cy
        gap = box.y - (ay + ch)
        if 1.3 <= cw / max(ch, 1) <= 3.2 and 0 <= gap <= box.h * 2.5 and abs(ax - box.x) <= box.w * 0.4:
            cands.append((ax, ay, cw, ch))
    if not cands:
        return None
    return max(cands, key=lambda b: b[2] * b[3])


def _canvas_prompt(frame, canvas):
    """Read (yellow_text, full_text) from the prompt band above a picture canvas."""
    cx, cy, cw, ch = canvas
    region = frame[max(0, cy - int(ch * 0.7)):cy,
                   max(0, cx - 20):min(frame.shape[1], cx + int(cw * 2.2))]
    if region.size == 0:
        return '', ''
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    yellow = ((hsv[:, :, 0] >= 18) & (hsv[:, :, 0] <= 38)
              & (hsv[:, :, 1] >= 120) & (hsv[:, :, 2] >= 150))
    y_text = ''
    ys, xs = np.nonzero(yellow)
    if ys.size >= 16:
        crop = yellow[max(0, int(ys.min()) - 4):int(ys.max()) + 5,
                      max(0, int(xs.min()) - 4):int(xs.max()) + 5]
        ink = cv2.resize(_ink(crop, crop), None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
        y_text = _ocr(ink, '6').upper().replace(' ', '').replace('\n', '')
        if not y_text:
            y_text = _ocr(ink, '7').upper().replace(' ', '').replace('\n', '')
    bright = ((hsv[:, :, 1] <= 70) & (hsv[:, :, 2] >= 130)) | yellow
    f_text = ''
    ys2, xs2 = np.nonzero(bright)
    if ys2.size >= 24:
        crop = bright[max(0, int(ys2.min()) - 4):int(ys2.max()) + 5,
                      max(0, int(xs2.min()) - 4):int(xs2.max()) + 5]
        ink = cv2.resize(_ink(crop, crop), None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
        f_text = _ocr(ink, '6').upper().replace(' ', '').replace('\n', '')
    return y_text, f_text


def _typed_canvas_kind(frame, canvas):
    """Classify the typed picture prompt above `canvas`, or None if unknown."""
    y_text, f_text = _canvas_prompt(frame, canvas)
    if not y_text and not f_text:
        return 'letters'
    both = y_text + ' ' + f_text
    if 'ODD' in y_text:
        return None
    if (any(tok in both for tok in ('HOWMANY', 'TIMES', 'DOESNOTCOUNT', 'TOP-LEFT', 'TOPLEFT'))
            or 'BOX' in y_text):
        return 'count_shape' if 'SHAPE' in both else 'count_digit'
    if any(tok in both for tok in ('LARGEST', 'BIGGEST', 'HIGHEST', 'GREATEST')):
        return 'largest'
    if any(tok in both for tok in ('SMALLEST', 'LOWEST')):
        return 'smallest'
    if any(tok in y_text for tok in ('NUMBER', 'DIGIT')) or 'THENUMBER' in f_text:
        return 'number'
    if any(tok in y_text for tok in ('LETTER', 'WORD', 'CODE', 'TEXT', 'CHAR')):
        return 'letters'
    if not y_text and any(tok in f_text for tok in ('LETTER', 'WORD', 'CODE')):
        return 'letters'
    return None


def _letter_prompt_ok(frame, canvas):
    """If yellow prompt text sits above the canvas and reads cleanly, verify it asks for letters."""
    return _typed_canvas_kind(frame, canvas) == 'letters'


def _count_mask_holes(sub, min_area=40):
    padded = cv2.copyMakeBorder((sub > 0).astype(np.uint8), 2, 2, 2, 2,
                                cv2.BORDER_CONSTANT, value=0)
    nb, _, bst, _ = cv2.connectedComponentsWithStats((padded == 0).astype(np.uint8),
                                                   connectivity=4)
    ph, pw = padded.shape
    return sum(
        1 for i in range(1, nb)
        if bst[i][0] > 0 and bst[i][1] > 0
        and bst[i][0] + bst[i][2] < pw and bst[i][1] + bst[i][3] < ph
        and bst[i][4] >= min_area
    )


def _extract_letter_glyphs(canvas, separate_colours=False):
    """Extract solid and hollow letter masks from a noisy captcha canvas, sorted left-to-right."""
    if canvas.size == 0:
        return []
    bg = np.median(canvas.reshape(-1, 3), axis=0)
    diff = np.linalg.norm(canvas.astype(np.float32) - bg, axis=2)
    bg_hi = float(np.percentile(diff, 90))
    strong = diff[diff > bg_hi + 30.0]
    if strong.size < 40:
        return []
    fg_med = float(np.median(strong))
    if fg_med - bg_hi < 60.0:
        return []
    th_low = max(55.0, min(85.0, bg_hi + 0.20 * (fg_med - bg_hi)))
    th_mid = max(80.0, min(125.0, bg_hi + 0.38 * (fg_med - bg_hi)))
    fg0 = (diff > th_low).astype(np.uint8)
    fg_crisp0 = (diff > th_mid).astype(np.uint8)

    oh, ow = canvas.shape[:2]
    h = 240
    w = max(16, round(ow * (h / oh)))
    if oh > h:
        fg = (cv2.resize(fg0.astype(np.float32), (w, h), interpolation=cv2.INTER_AREA) >= 0.2).astype(np.uint8)
        fg_crisp = (cv2.resize(fg_crisp0.astype(np.float32), (w, h), interpolation=cv2.INTER_AREA) >= 0.5).astype(np.uint8)
        c = cv2.resize(canvas, (w, h), interpolation=cv2.INTER_AREA)
    elif oh < h:
        fg = cv2.resize(fg0, (w, h), interpolation=cv2.INTER_NEAREST)
        fg_crisp = cv2.resize(fg_crisp0, (w, h), interpolation=cv2.INTER_NEAREST)
        c = cv2.resize(canvas, (w, h), interpolation=cv2.INTER_NEAREST)
    else:
        fg, fg_crisp, c = fg0, fg_crisp0, canvas

    solid_raw = cv2.morphologyEx(fg_crisp, cv2.MORPH_OPEN, np.ones((4, 4), np.uint8))
    dt = cv2.distanceTransform(fg_crisp, cv2.DIST_L2, 5)

    min_area = 150
    min_h, max_h, max_w = 24, 155, int(w * 0.45)

    cf = c.astype(np.float32)
    raw_solids = []
    n, sl, sst, _ = cv2.connectedComponentsWithStats(solid_raw, connectivity=8)
    for i in range(1, n):
        bx, by, bw, bh, area = (int(v) for v in sst[i])
        if area >= 120 and 16 <= bh <= max_h and bw <= max_w:
            sub = (sl[by:by + bh, bx:bx + bw] == i).astype(np.uint8)
            if float(np.median(dt[by:by + bh, bx:bx + bw][sub > 0])) < 1.6:
                continue
            raw_solids.append([area, bx, by, bw, bh, sub, False])

    merged = True
    while merged:
        merged = False
        for i in range(len(raw_solids)):
            for j in range(i + 1, len(raw_solids)):
                a, b = raw_solids[i], raw_solids[j]
                ix = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
                vgap = max(a[2] - (b[2] + b[4]), b[2] - (a[2] + a[4]))
                ny0, ny1 = min(a[2], b[2]), max(a[2] + a[4], b[2] + b[4])
                nx0, nx1 = min(a[1], b[1]), max(a[1] + a[3], b[1] + b[3])
                if ix >= 0.45 * min(a[3], b[3]) and vgap <= 10 and (ny1 - ny0) <= max_h:
                    comb = np.zeros((ny1 - ny0, nx1 - nx0), np.uint8)
                    comb[a[2] - ny0:a[2] - ny0 + a[4], a[1] - nx0:a[1] - nx0 + a[3]] |= a[5]
                    comb[b[2] - ny0:b[2] - ny0 + b[4], b[1] - nx0:b[1] - nx0 + b[3]] |= b[5]
                    raw_solids[i] = [int(comb.sum()), nx0, ny0, nx1 - nx0, ny1 - ny0, comb, True]
                    raw_solids.pop(j)
                    merged = True
                    break
            if merged:
                break

    c5_merge = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    solid_clean = np.zeros_like(fg)
    glyphs = []
    for area, bx, by, bw, bh, sub, was_merged in raw_solids:
        if area >= min_area and min_h <= bh <= max_h and bw <= max_w:
            solid_clean[by:by + bh, bx:bx + bw] |= sub
            if was_merged:
                roi_c = cf[by:by + bh, bx:bx + bw]
                col_med = np.median(roi_c[sub > 0], axis=0)
                same_col = np.linalg.norm(roi_c - col_med, axis=2) <= 75.0
                rsub = (sub | ((fg[by:by + bh, bx:bx + bw] > 0) & same_col)).astype(np.uint8)
                rsub = cv2.morphologyEx(rsub, cv2.MORPH_CLOSE, c5_merge)
            else:
                rsub = sub
            glyphs.append((int(rsub.sum()), bx, by, bw, bh, rsub))

    thin_fg = fg & (1 - solid_clean)
    hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
    h_ch, s_ch, v_ch = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    layers = []
    for center in range(0, 180, 15):
        dh = np.minimum(np.abs(h_ch.astype(np.int16) - center),
                        180 - np.abs(h_ch.astype(np.int16) - center))
        layer = ((fg > 0) & (s_ch >= 40) & (dh <= 12)).astype(np.uint8)
        if layer.sum() >= 50:
            layers.append(layer)
    for dark in (((fg > 0) & (s_ch < 50)).astype(np.uint8),
                 ((fg > 0) & (s_ch < 110) & (v_ch < 130)).astype(np.uint8)):
        if dark.sum() >= 50:
            layers.append(dark)

    rk = np.ones((7, 7), np.uint8)
    c3 = np.ones((3, 3), np.uint8)
    c5 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    c7 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    o4 = np.ones((4, 4), np.uint8)
    inner_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    outer_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13))
    out_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))

    def _hollow_from_layer(layer, close_k):
        repaired = layer | (thin_fg & cv2.dilate(layer, rk))
        closed = cv2.morphologyEx(repaired, cv2.MORPH_CLOSE, close_k)
        bg_mask = (closed == 0).astype(np.uint8)
        nb, bl, bst, _ = cv2.connectedComponentsWithStats(bg_mask, connectivity=4)
        exterior = np.zeros_like(bg_mask)
        for i in range(1, nb):
            bx, by, bw, bh, _ = (int(v) for v in bst[i])
            if bx == 0 or by == 0 or bx + bw >= w or by + bh >= h:
                exterior[bl == i] = 1
        layer_hollow = np.zeros_like(layer)
        counters = np.zeros_like(layer)
        for i in range(1, nb):
            bx, by, bw, bh, area = (int(v) for v in bst[i])
            if bx == 0 or by == 0 or bx + bw >= w or by + bh >= h:
                continue
            if area < 8 or bh > max_h or bw > w * 0.35:
                continue
            p = 8
            y0, y1 = max(0, by - p), min(h, by + bh + p)
            x0, x1 = max(0, bx - p), min(w, bx + bw + p)
            reg = (bl[y0:y1, x0:x1] == i).astype(np.uint8)
            ring_out = (cv2.dilate(reg, outer_k) & (1 - cv2.dilate(reg, inner_k))) > 0
            if not ring_out.any():
                continue
            ext_frac = float(exterior[y0:y1, x0:x1][ring_out].mean())
            sol_ring = (cv2.dilate(reg, inner_k) & (1 - reg)) > 0
            sol_frac = float(solid_clean[y0:y1, x0:x1][sol_ring].mean()) if sol_ring.any() else 0.0
            if sol_frac > 0.25:
                continue
            if ext_frac < 0.22:
                if area >= 55:
                    counters[y0:y1, x0:x1] |= reg
                continue
            if float(cv2.distanceTransform(reg, cv2.DIST_L2, 3).max()) > 10.0:
                continue
            layer_hollow[y0:y1, x0:x1] |= reg | (repaired[y0:y1, x0:x1] & cv2.dilate(reg, out_k))
        if not layer_hollow.any():
            return []
        bridge = cv2.morphologyEx(layer_hollow, cv2.MORPH_CLOSE, rk) & (layer_hollow | repaired | thin_fg) & (1 - counters)
        layer_hollow = (layer_hollow | bridge) & (1 - counters) & (1 - solid_clean)
        nh, hl, hst, _ = cv2.connectedComponentsWithStats(layer_hollow, connectivity=8)
        out = []
        for i in range(1, nh):
            bx, by, bw, bh, area = (int(v) for v in hst[i])
            if area >= 350 and 32 <= bh <= max_h and bw <= max_w:
                sub = (hl[by:by + bh, bx:bx + bw] == i).astype(np.uint8)
                out.append((area, bx, by, bw, bh, sub))
        return out

    def _broken_hollow_from_layer(layer):
        thin_layer = layer & (1 - solid_clean)
        if thin_layer.sum() < 60:
            return []
        filled = cv2.morphologyEx(thin_layer, cv2.MORPH_CLOSE, c7)
        filled = cv2.morphologyEx(filled, cv2.MORPH_OPEN, o4) & (1 - solid_clean)
        nf, fl, fst, _ = cv2.connectedComponentsWithStats(filled, connectivity=8)
        out = []
        for i in range(1, nf):
            bx, by, bw, bh, area = (int(v) for v in fst[i])
            if area >= min_area * 2 and 34 <= bh <= max_h and 16 <= bw <= max_w:
                sub = (fl[by:by + bh, bx:bx + bw] == i).astype(np.uint8)
                out.append((area, bx, by, bw, bh, sub))
        return out

    def _merge_cands(cands, bbox_dedup=False, prefer_holes=False):
        key_fn = (lambda t: (-min(_count_mask_holes(t[5]), 2), -t[0])) if prefer_holes else (lambda t: -t[0])
        for cand in sorted(cands, key=key_fn):
            area, bx, by, bw, bh, sub = cand
            dup = False
            for k_area, kx, ky, kw, kh, ksub in glyphs:
                ix0, iy0 = max(bx, kx), max(by, ky)
                ix1, iy1 = min(bx + bw, kx + kw), min(by + bh, ky + kh)
                if ix1 <= ix0 or iy1 <= iy0:
                    continue
                if bbox_dedup and (ix1 - ix0) * (iy1 - iy0) >= 0.35 * min(bw * bh, kw * kh):
                    dup = True
                    break
                inter = int((sub[iy0 - by:iy1 - by, ix0 - bx:ix1 - bx]
                             & ksub[iy0 - ky:iy1 - ky, ix0 - kx:ix1 - kx]).sum())
                if inter >= 0.35 * min(area, k_area):
                    dup = True
                    break
            if not dup:
                glyphs.append(cand)

    all_layers = layers + ([thin_fg] if thin_fg.sum() >= 50 else [])
    kernels = (c3, c5)
    if separate_colours:
        all_layers = layers
        kernels += (np.ones((5, 5), np.uint8),)
    hollow_cands = [g for layer in all_layers for ck in kernels for g in _hollow_from_layer(layer, ck)]
    _merge_cands(hollow_cands, bbox_dedup=True, prefer_holes=True)

    broken_cands = [g for layer in all_layers for g in _broken_hollow_from_layer(layer)]
    _merge_cands(broken_cands, bbox_dedup=True)

    glyphs.sort(key=lambda t: t[1] + t[3] / 2.0)
    return glyphs


def _glyph_strip(glyphs, gap, target_h=None):
    max_bh = max(g[4] for g in glyphs)
    pad = 24
    tw = pad * 2 + sum(g[3] for g in glyphs) + gap * (len(glyphs) - 1)
    strip = np.full((pad * 2 + max_bh, tw), 255, np.uint8)
    cur_x = pad
    for _area, _bx, _by, bw, bh, sub in glyphs:
        oy = pad + (max_bh - bh) // 2
        strip[oy:oy + bh, cur_x:cur_x + bw][sub > 0] = 0
        cur_x += bw + gap
    if target_h is not None:
        s = target_h / strip.shape[0]
        strip = cv2.GaussianBlur(
            cv2.resize(strip, None, fx=s, fy=s, interpolation=cv2.INTER_LINEAR),
            (3, 3), 0,
        )
    return strip


def _separate_digits(pic):
    """Recover differently coloured touching digits, then straighten their masks."""
    digits = []
    for _, x, y, w, h, mask in _extract_letter_glyphs(pic, separate_colours=True):
        centre, _, angle = cv2.minAreaRect(cv2.findNonZero(mask))
        angle = (angle + 45) % 90 - 45
        upright = cv2.warpAffine(mask, cv2.getRotationMatrix2D(centre, angle, 1), (w, h))
        left, top, width, height = cv2.boundingRect(upright)
        sub = upright[top:top + height, left:left + width]
        digits.append((int(sub.sum()), x + left, y + top, width, height, sub))
    return digits


def _restore_strokes(pic, glyphs):
    """Reconnect a narrow vertical stem to a same-colour foot cut by a line."""
    canvas = cv2.resize(pic, (round(pic.shape[1] * 240 / pic.shape[0]), 240))
    result = list(glyphs)
    for i, (_, x, y, w, h, mask) in enumerate(glyphs):
        if w > h * 0.3:
            continue
        colour = np.median(canvas[y:y + h, x:x + w][mask > 0], axis=0)
        left, top = max(0, x - w // 2), max(0, y - h // 6)
        right = min(x + h, glyphs[i + 1][1] if i + 1 < len(glyphs) else canvas.shape[1])
        roi = canvas[top:y + h + h // 2, left:right]
        same = (np.linalg.norm(roi - colour, axis=2) < 65).astype(np.uint8)
        joined = cv2.morphologyEx(same, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
        _, labels, stats, _ = cv2.connectedComponentsWithStats(joined)
        for j, (bx, by, bw, bh, area) in enumerate(stats[1:], 1):
            if bw >= 2 * w and bh > h and by + top <= y + h // 4:
                sub = (labels[by:by + bh, bx:bx + bw] == j).astype(np.uint8)
                result[i] = (area, left + bx, top + by, bw, bh, sub)
                break
    return result


def read_code_canvas(pic, whitelist='ABCDEFGHIJKLMNOPQRSTUVWXYZ'):
    """Read uppercase letters or digits from a noisy captcha canvas, or None if uncertain."""
    glyphs = _extract_letter_glyphs(pic)
    if not (2 <= len(glyphs) <= 8):
        return None
    if whitelist.isalpha():
        repaired = _restore_strokes(pic, glyphs)
        if any(a is not b for a, b in zip(glyphs, repaired)):
            answer = _read_glyphs(repaired, whitelist, gap=18)
            if answer:
                return answer
    answer = _read_glyphs(glyphs, whitelist)
    if answer:
        return answer
    if whitelist.isdigit() and any(g[3] > g[4] * 1.15 for g in glyphs):
        digits = _separate_digits(pic)
        if len(glyphs) < len(digits) <= 8:
            return _read_glyphs(digits, whitelist, native_height=True)
    return None


def _read_glyphs(glyphs, whitelist, native_height=False, gap=10):
    strip_tight = _glyph_strip(glyphs, gap=gap, target_h=None if native_height else 110)
    strip_wide = _glyph_strip(glyphs, gap=18)
    allowed = set(whitelist)
    readings = []
    for img in (strip_tight, strip_wide):
        for psm in ('8', '13', '7'):
            txt = ''.join(ch for ch in _ocr(img, psm, whitelist=whitelist) if ch in allowed)
            if txt:
                readings.append(txt)
    all_single = all(g[3] <= g[4] * 1.15 for g in glyphs)
    if all_single:
        pool = [r for r in readings if len(r) == len(glyphs)]
        min_votes = 2
    else:
        pool = [r for r in readings if len(r) >= len(glyphs)]
        min_votes = 3
    votes = {}
    for r in pool:
        votes[r] = votes.get(r, 0) + 1
    if not votes:
        return None
    ranked = sorted(votes.items(), key=lambda kv: -kv[1])
    best, count = ranked[0]
    if count >= min_votes and (len(ranked) == 1 or count > ranked[1][1]):
        return best
    return None


def read_letters_canvas(pic):
    """Read uppercase letters from a cropped letter-captcha canvas, or None if uncertain."""
    return read_code_canvas(pic, whitelist='ABCDEFGHIJKLMNOPQRSTUVWXYZ')


def read_letters(frame, canvas):
    """Verify the prompt above `canvas` asks for letters, then read them."""
    if not _letter_prompt_ok(frame, canvas):
        return None
    cx, cy, cw, ch = canvas
    return read_letters_canvas(frame[cy:cy + ch, cx:cx + cw])


def _extract_scattered_digits(pic, mask_ref_box=None):
    """Extract scattered coloured/dark digits from a noisy canvas while dropping 1-2 px lines."""
    if pic.size == 0:
        return []
    oh, ow = pic.shape[:2]
    h = 240
    w = max(16, round(ow * (h / oh)))
    if oh != h:
        interp = cv2.INTER_AREA if oh > h else cv2.INTER_NEAREST
        c = cv2.resize(pic, (w, h), interpolation=interp)
    else:
        c = pic
    bg = np.median(c.reshape(-1, 3), axis=0)
    diff = np.linalg.norm(c.astype(np.float32) - bg, axis=2)
    bg_hi = float(np.percentile(diff, 90))
    strong = diff[diff > bg_hi + 30.0]
    if strong.size < 40:
        return []
    fg_med = float(np.median(strong))
    if fg_med - bg_hi < 60.0:
        return []
    th_low = max(55.0, min(85.0, bg_hi + 0.20 * (fg_med - bg_hi)))
    fg = (diff > th_low).astype(np.uint8)
    if mask_ref_box is not None:
        rx, ry, rw, rh = mask_ref_box
        sc = h / oh
        rx, ry, rw, rh = round(rx * sc), round(ry * sc), round(rw * sc), round(rh * sc)
        pad = 6
        fg[max(0, ry - pad):min(h, ry + rh + pad), max(0, rx - pad):min(w, rx + rw + pad)] = 0

    hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
    h_ch, s_ch = hsv[:, :, 0], hsv[:, :, 1]
    dt_fg = cv2.distanceTransform(fg, cv2.DIST_L2, 5)
    sat_fg = (fg > 0) & (s_ch >= 45)
    dark_thick = cv2.morphologyEx(((fg > 0) & (s_ch < 45)).astype(np.uint8),
                                  cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    c7 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    c9 = np.ones((9, 9), np.uint8)
    cands = []
    for center in range(0, 180, 12):
        dh = np.minimum(np.abs(h_ch.astype(np.int16) - center),
                        180 - np.abs(h_ch.astype(np.int16) - center))
        layer = (sat_fg & (dh <= 10)).astype(np.uint8)
        if layer.sum() < 40:
            continue
        grouped = cv2.morphologyEx(layer, cv2.MORPH_CLOSE, c9)
        raw = layer | (cv2.morphologyEx(layer, cv2.MORPH_CLOSE, c7) & fg)
        n, labels, stats, _ = cv2.connectedComponentsWithStats(grouped, 8)
        for i in range(1, n):
            bx, by, bw, bh, _ = (int(v) for v in stats[i])
            if 22 <= bh <= 90 and 8 <= bw <= 75:
                sub = (raw[by:by + bh, bx:bx + bw] & (labels[by:by + bh, bx:bx + bw] == i)).astype(np.uint8)
                ys, xs = np.nonzero(sub)
                if ys.size < 90:
                    continue
                y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
                sub = sub[y0:y1, x0:x1]
                nbh, nbw = sub.shape
                if not (22 <= nbh <= 80 and 8 <= nbw <= 70):
                    continue
                if float(np.median(dt_fg[by + y0:by + y1, bx + x0:bx + x1][sub > 0])) < 1.35:
                    continue
                if sub.sum() < 0.16 * nbh * nbw:
                    continue
                cands.append((int(sub.sum()), bx + x0, by + y0, nbw, nbh, sub))
    if dark_thick.sum() >= 60:
        n, labels, stats, _ = cv2.connectedComponentsWithStats(dark_thick, 8)
        for i in range(1, n):
            bx, by, bw, bh, area = (int(v) for v in stats[i])
            if area >= 100 and 22 <= bh <= 80 and 8 <= bw <= 70:
                sub = (labels[by:by + bh, bx:bx + bw] == i).astype(np.uint8)
                cands.append((area, bx, by, bw, bh, sub))
    kept = []
    for cand in sorted(cands, key=lambda t: -t[0]):
        area, bx, by, bw, bh, sub = cand
        if any(max(0, min(bx + bw, kx + kw) - max(bx, kx))
               * max(0, min(by + bh, ky + kh) - max(by, ky))
               >= 0.35 * min(bw * bh, kw * kh)
               for _, kx, ky, kw, kh, _ in kept):
            continue
        kept.append(cand)
    kept.sort(key=lambda t: t[1] + t[3] / 2.0)
    return kept


def _ocr_digit_group(grp):
    """Read a group of adjacent digits as an integer, trying mild thickening if thin strokes drop."""
    k3 = np.ones((3, 3), np.uint8)
    variants = [grp, [(g[0], g[1], g[2], g[3], g[4], cv2.dilate(g[5], k3)) for g in grp]]
    for variant in variants:
        st = _glyph_strip(variant, gap=10, target_h=110)
        sw = _glyph_strip(variant, gap=18)
        reads = []
        for img in (st, sw):
            for psm in ('8', '13', '7'):
                txt = ''.join(ch for ch in _ocr(img, psm, whitelist='0123456789') if '0' <= ch <= '9')
                if len(txt) == len(grp):
                    reads.append(txt)
        if not reads:
            continue
        votes = {}
        for r in reads:
            votes[r] = votes.get(r, 0) + 1
        ranked = sorted(votes.items(), key=lambda kv: -kv[1])
        best, count = ranked[0]
        if count >= 2 and (len(ranked) == 1 or count > ranked[1][1]):
            return int(best)
    return None


def read_extreme_number_canvas(pic, want='largest'):
    """Read scattered multi-digit numbers on a canvas and return the largest or smallest as str."""
    digits = _extract_scattered_digits(pic)
    if len(digits) < 2:
        return None
    groups = []
    for g in digits:
        _, gx, gy, gw, gh, _ = g
        placed = False
        for grp in groups:
            _, lx, ly, lw, lh, _ = grp[-1]
            if gx - (lx + lw) <= max(gw, lw) * 0.85 and min(gy + gh, ly + lh) - max(gy, ly) >= 0.4 * min(gh, lh):
                grp.append(g)
                placed = True
                break
        if not placed:
            groups.append([g])
    if len(groups) < 2:
        return None
    nums = []
    for grp in groups:
        val = _ocr_digit_group(grp)
        if val is None:
            return None
        nums.append(val)
    return str(max(nums) if want == 'largest' else min(nums))


def _norm_digit_grad(mask, size=48, target=32.0):
    ys, xs = np.nonzero(mask > 0)
    if ys.size < 15:
        return None
    sub = (mask[int(ys.min()):int(ys.max()) + 1, int(xs.min()):int(xs.max()) + 1] > 0).astype(np.float32)
    sh, sw = sub.shape
    sc = target / max(sh, sw)
    nw, nh = max(1, round(sw * sc)), max(1, round(sh * sc))
    rsz = cv2.resize(sub, (nw, nh), interpolation=cv2.INTER_AREA)
    base = np.zeros((size, size), np.float32)
    oy, ox = (size - nh) // 2, (size - nw) // 2
    base[oy:oy + nh, ox:ox + nw] = rsz
    return base


def _grad_features(base):
    b = cv2.GaussianBlur(base, (5, 5), 1.2)
    gx = cv2.Sobel(b, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(b, cv2.CV_32F, 0, 1, ksize=3)
    out = []
    for arr in (b, gx, gy):
        a0 = arr - arr.mean()
        out.append(a0 / (float(np.linalg.norm(a0)) + 1e-6))
    return tuple(out)


def read_digit_count_canvas(pic):
    """Count occurrences of the top-left reference digit across the picture, or None if uncertain."""
    ref = _grid_ref_shape(pic)
    if ref is None:
        return None
    ref_box, _ = ref
    rx, ry, rw, rh = ref_box
    margin = max(2, min(rw, rh) // 16)
    inner = pic[ry + margin:ry + rh - margin, rx + margin:rx + rw - margin]
    if inner.size == 0:
        return None
    ref_dark = (inner.max(axis=2) < 110).astype(np.uint8)
    ref_base = _norm_digit_grad(ref_dark)
    if ref_base is None:
        return None
    ref_bank = []
    for ang in range(-28, 29, 4):
        mat = cv2.getRotationMatrix2D((24.0, 24.0), ang, 1.0)
        rot = cv2.warpAffine(ref_base, mat, (48, 48), flags=cv2.INTER_LINEAR, borderValue=0.0)
        ref_bank.append(_grad_features(rot))

    digits = _extract_scattered_digits(pic, mask_ref_box=ref_box)
    if len(digits) < 2:
        return None
    matches = 0
    for _area, _bx, _by, _bw, _bh, sub in digits:
        base = _norm_digit_grad(sub)
        if base is None:
            return None
        cb, cgx, cgy = _grad_features(base)
        best = max(
            0.5 * float((cb * rb).sum())
            + 0.25 * float((cgx * rgx).sum())
            + 0.25 * float((cgy * rgy).sum())
            for rb, rgx, rgy in ref_bank
        )
        if 0.56 <= best < 0.62:
            return None
        if best >= 0.62:
            matches += 1
    return str(matches)


def solve_typed(frame, data):
    """Plan: click the box, type the answer, click Submit."""
    box, submit = data
    if not game_stats.ocr_available():
        return None
    canvas = _letter_canvas(frame, box)
    if canvas is not None:
        kind = _typed_canvas_kind(frame, canvas)
        cx, cy, cw, ch = canvas
        pic = frame[cy:cy + ch, cx:cx + cw]
        if kind == 'letters':
            answer = read_code_canvas(pic, whitelist='ABCDEFGHIJKLMNOPQRSTUVWXYZ')
        elif kind == 'number':
            answer = read_code_canvas(pic, whitelist='0123456789')
        elif kind in ('largest', 'smallest'):
            answer = read_extreme_number_canvas(pic, want=kind)
        elif kind == 'count_shape':
            answer = read_shape_count_canvas(pic)
        elif kind == 'count_digit':
            answer = read_digit_count_canvas(pic)
        else:
            return None
        if not answer:
            return None
        return {
            'kind': 'type',
            'text': answer,
            'box': (box.x + box.w // 2, box.y + box.h // 2),
            'submit': (submit.x + submit.w // 2, submit.y + submit.h // 2),
        }
    answer = read_sum(frame, box)
    if answer is None or answer < 0:
        return None
    return {
        'kind': 'type',
        'text': str(answer),
        'box': (box.x + box.w // 2, box.y + box.h // 2),
        'submit': (submit.x + submit.w // 2, submit.y + submit.h // 2),
    }


# --- picture checks -----------------------------------------------------------

SMALLEST = 'smallest'
BIGGEST = 'biggest'
KEYWORDS = {
    SMALLEST: ('SMALLEST', 'SMALLER'),
    BIGGEST: ('BIGGEST', 'LARGEST'),
}


def read_title(frame, panel):
    """The instruction above the scene: 'TAP THE SMALLEST FISH' -> SMALLEST.

    The title is white with a dark outline; filtering for white glyphs next to
    dark outlines separates the letters from white clouds behind them.
    """
    text = _read_title_outlined(frame, panel)
    if text:
        return text
    for thresh in (170, 140):
        text = _read_title_at(frame, panel, thresh)
        if text:
            return text
    return ''


def _read_title_outlined(frame, panel):
    px, py, pw, ph = panel
    top = frame[py:py + int(ph * 0.30), px:px + pw]
    if top.size == 0:
        return ''
    th, tw = top.shape[:2]
    dark = top.max(axis=2) <= 55
    if not dark.any():
        return ''
    pad = 3
    kernel = np.ones((5, 5), np.uint8)
    fallback = ''
    for thresh in (200, 170, 140):
        white = top.min(axis=2) >= thresh
        n, labels, stats, _ = cv2.connectedComponentsWithStats(white.astype(np.uint8), 8)
        glyphs = np.zeros_like(white)
        for i in range(1, n):
            x, y, bw, bh, area = (int(v) for v in stats[i])
            if bh > int(ph * 0.16) or bw > int(pw * 0.18) or area < 8:
                continue
            y0, y1 = max(0, y - pad), min(th, y + bh + pad)
            x0, x1 = max(0, x - pad), min(tw, x + bw + pad)
            comp = (labels[y0:y1, x0:x1] == i).astype(np.uint8)
            ring = (cv2.dilate(comp, kernel) & (1 - comp)) > 0
            if ring.any() and float(dark[y0:y1, x0:x1][ring].mean()) >= 0.40:
                glyphs[y0:y1, x0:x1] |= comp > 0
        rows = np.flatnonzero(glyphs.sum(axis=1) >= max(4, int(pw * 0.02)))
        if rows.size < 4:
            continue
        clusters = []
        for r in rows:
            if clusters and r - clusters[-1][-1] <= 4:
                clusters[-1].append(r)
            else:
                clusters.append([r])
        rows = max(clusters, key=len)
        cols = np.flatnonzero(glyphs[rows[0]:rows[-1] + 1].sum(axis=0) >= 1)
        if cols.size < 8:
            continue
        crop = glyphs[max(0, rows[0] - 4):rows[-1] + 5, max(0, cols[0] - 4):cols[-1] + 5]
        ink = cv2.resize(_ink(crop, crop), None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
        for psm in ('7', '6', '13'):
            text = _ocr(ink, psm).upper().replace(' ', '')
            if wanted_fish(text) is not None:
                return text
            if text and not fallback:
                fallback = text
    return fallback


def _read_title_at(frame, panel, thresh):
    px, py, pw, ph = panel
    pimg = frame[py:py + ph, px:px + pw]
    bright = pimg.min(axis=2) >= thresh
    # the title is a dense band of text; bubbles and sparkles below are sparse
    dense = bright.sum(axis=1) >= max(8, pw * 0.12)
    rows = np.flatnonzero(dense)
    clusters = []
    for r in rows:
        if clusters and r - clusters[-1][-1] <= 3:
            clusters[-1].append(r)
        else:
            clusters.append([r])
    if not clusters:
        return ''
    rows = clusters[0]
    cols = np.flatnonzero(bright[rows[0]:rows[-1] + 1].sum(axis=0) >= 1)
    if cols.size < 8:
        return ''
    line = pimg[max(rows[0] - 5, 0):rows[-1] + 6, max(cols[0] - 5, 0):cols[-1] + 6]
    ink = line.min(axis=2) >= thresh
    ink = cv2.resize(_ink(line, ink), None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
    for psm in ('7', '6', '13'):
        text = _ocr(ink, psm).upper().replace(' ', '')
        if text:
            return text
    return ''


def _close(word, keyword):
    """Edit distance <= 2: OCR garbles a letter or two ('SMALLCST')."""
    if abs(len(word) - len(keyword)) > 2:
        return False
    prev = list(range(len(keyword) + 1))
    for i, a in enumerate(word, 1):
        cur = [i]
        for j, b in enumerate(keyword, 1):
            cur.append(min(cur[-1] + 1, prev[j] + 1, prev[j - 1] + (a != b)))
        prev = cur
    return prev[-1] <= 2


def wanted_fish(title):
    """Which fish the title asks for, or None if it is not a size check.

    Titles are read off a scene that can have confetti and celebration
    text over them, so a keyword garbled by a letter or two still counts;
    anything further from a keyword is left for a human to read.
    """
    if not title:
        return None
    for want, words in KEYWORDS.items():
        if any(w in title for w in words):
            return want
    for want, words in KEYWORDS.items():
        for keyword in words:
            for start in range(len(title)):
                for length in (len(keyword) - 2, len(keyword), len(keyword) + 2):
                    if _close(title[start:start + length], keyword):
                        return want
    return None


_SPRITES_DIR = str(assets_dir() / 'sprites')
_SPECIES = (
    'goldfish', 'herring', 'pufferfish', 'piranha', 'tuna',
    'burnt_fish', 'lavafish', 'inferno_angler', 'obsidian_fish', 'volcano_fish',
    'radioactive_fish', 'distinguished_gentleman_fish', 'fish_with_three_eyes',
    'two_headed_fish', 'mahi_mahi',
    'icefish', 'candy_cane_fish', 'snowman_fish', 'penguinfish', 'polarbear_fish',
    'rainbowfish', 'lovefish', 'goof_fish', 'venomous_looking_fish', 'clownfish',
    'cloudfish', 'birdfish', 'balloonfish', 'sunfish', 'moonfish',
)
_TIERS = ('tiny', 'small', 'medium', 'large', 'huge')

_STAGE1_SCALE = 0.35
_STAGE2_SCALE = 0.45
_STAGE1_SCALES = (0.65, 0.82, 0.98)
_STAGE1_ANGLES = (-36, -18, 0, 18, 36)
_STAGE2_SCALES = (0.36, 0.44, 0.53, 0.64, 0.78, 0.94)
_STAGE2_ANGLES = (-39, -26, -13, 0, 13, 26, 39)

_CHART_MAX = None
_STAGE1_BANK = None
_STAGE2_BANKS = {}


def _read_image(path, flags=cv2.IMREAD_COLOR):
    try:
        with open(path, 'rb') as fh:
            data = np.frombuffer(fh.read(), np.uint8)
        return cv2.imdecode(data, flags)
    except OSError:
        return None


def _chart_max(k):
    """(w, h) no matched fish can outgrow: the biggest chart sprite's rotated box."""
    global _CHART_MAX
    if _CHART_MAX is None:
        widths, heights = [], []
        for species in _SPECIES:
            for tier in _TIERS:
                mask = _read_image(os.path.join(_SPRITES_DIR, f'{tier}_{species}_mask.png'), 0)
                if mask is not None:
                    widths.append(mask.shape[1])
                    heights.append(mask.shape[0])
        _CHART_MAX = (max(widths), max(heights))
    return _CHART_MAX[0] * k * 1.4, _CHART_MAX[1] * k * 1.4


def _rotate_sprite(img, mask, angle):
    if angle == 0:
        return img, mask
    h, w = img.shape[:2]
    mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
    cos, sin = abs(mat[0, 0]), abs(mat[0, 1])
    nw = int(np.ceil(h * sin + w * cos))
    nh = int(np.ceil(h * cos + w * sin))
    mat[0, 2] += (nw - w) / 2.0
    mat[1, 2] += (nh - h) / 2.0
    rimg = cv2.warpAffine(img, mat, (nw, nh), flags=cv2.INTER_LINEAR, borderValue=(0, 0, 0))
    rmask = cv2.warpAffine(mask, mat, (nw, nh), flags=cv2.INTER_NEAREST, borderValue=0)
    ys, xs = np.nonzero(rmask > 127)
    if not ys.size:
        return img, mask
    return (np.ascontiguousarray(rimg[ys.min():ys.max() + 1, xs.min():xs.max() + 1]),
            np.ascontiguousarray(rmask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]))


def _build_species_bank(species, render_scale, scales, angles):
    im = _read_image(os.path.join(_SPRITES_DIR, f'huge_{species}.png'))
    mk = _read_image(os.path.join(_SPRITES_DIR, f'huge_{species}_mask.png'), 0)
    ys, xs = np.nonzero(mk > 127)
    im = im[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    mk = mk[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    has_dark = int((im.max(axis=2)[mk > 127] <= 65).sum()) >= 2
    base_area = float((mk > 127).sum())
    templates = []
    for sc in scales:
        area = base_area * sc * sc
        for flip in (False, True):
            fi = im[:, ::-1] if flip else im
            fm = mk[:, ::-1] if flip else mk
            for angle in angles:
                ri, rm = _rotate_sprite(fi, fm, angle)
                rw = max(6, round(ri.shape[1] * sc * render_scale))
                rh = max(6, round(ri.shape[0] * sc * render_scale))
                si = cv2.resize(ri, (rw, rh), interpolation=cv2.INTER_AREA).astype(np.float32)
                sm = (cv2.resize(rm, (rw, rh), interpolation=cv2.INTER_AREA) > 127).astype(np.float32)
                n = float(sm.sum())
                if n < 14:
                    continue
                sg = 0.114 * si[:, :, 0] + 0.587 * si[:, :, 1] + 0.299 * si[:, :, 2]
                mu_g = float((sg * sm).sum()) / n
                tg_zero = (sg - mu_g) * sm
                tg_norm = float(np.sqrt((tg_zero * tg_zero).sum()))
                if tg_norm < 1e-3:
                    continue
                mt = si * sm[:, :, None]
                t_sq = float((mt * mt).sum())
                dist = cv2.distanceTransform((sm > 0.5).astype(np.uint8), cv2.DIST_L2, 3)
                _, _, _, (mx, my) = cv2.minMaxLoc(dist)
                templates.append((sc, area, mt, tg_zero, sm, n, tg_norm, t_sq, rw, rh, mx, my))
    return has_dark, templates


def _stage1_bank():
    global _STAGE1_BANK
    if _STAGE1_BANK is None:
        _STAGE1_BANK = {
            species: _build_species_bank(species, _STAGE1_SCALE, _STAGE1_SCALES, _STAGE1_ANGLES)
            for species in _SPECIES
        }
    return _STAGE1_BANK


def _stage2_bank(species, scale=_STAGE2_SCALE):
    entry = _STAGE2_BANKS.get((species, scale))
    if entry is None:
        entry = _build_species_bank(species, scale, _STAGE2_SCALES, _STAGE2_ANGLES)
        _STAGE2_BANKS[species, scale] = entry
    return entry


def _prep_band(pimg, render_scale, bottom=0.655):
    ph, pw = pimg.shape[:2]
    k = pw / 554.0
    nw = max(16, round(554 * render_scale))
    nh = max(16, round(ph / k * render_scale))
    small = cv2.resize(pimg, (nw, nh), interpolation=cv2.INTER_AREA)
    y0 = int(round(nh * 0.17))
    y1 = int(round(nh * bottom))
    band = small[y0:y1].astype(np.float32)
    gray = 0.114 * band[:, :, 0] + 0.587 * band[:, :, 1] + 0.299 * band[:, :, 2]
    g_sq = gray * gray
    i_sq = (band * band).sum(axis=2)
    v_full = pimg.max(axis=2)
    return band, gray, g_sq, i_sq, y0, k, v_full


def _has_pupil(v_full, x, y, w, h, render_scale, k):
    fx0 = max(0, int(round(x / render_scale * k)))
    fy0 = max(0, int(round(y / render_scale * k)))
    fx1 = min(v_full.shape[1], int(round((x + w) / render_scale * k)))
    fy1 = min(v_full.shape[0], int(round((y + h) / render_scale * k)))
    roi = v_full[fy0:fy1, fx0:fx1]
    if roi.size == 0:
        return False
    return int((roi <= 65).sum()) >= max(2, int(round(2 * k * k)))


_RING_KERNEL = np.ones((5, 5), np.uint8)


def _has_ring_contrast(band, sm, x, y, min_med=10.0):
    th, tw = sm.shape
    bh, bw = band.shape[:2]
    pad = 2
    y0, x0 = max(0, y - pad), max(0, x - pad)
    y1, x1 = min(bh, y + th + pad), min(bw, x + tw + pad)
    sub = band[y0:y1, x0:x1]
    m = np.zeros(sub.shape[:2], np.uint8)
    m[y - y0:y - y0 + th, x - x0:x - x0 + tw] = (sm > 0.5).astype(np.uint8)
    ring = (cv2.dilate(m, _RING_KERNEL) > 0) & (m == 0)
    if not ring.any():
        return False
    in_med = np.median(sub[m > 0], axis=0)
    return float(np.median(np.linalg.norm(sub[ring] - in_med, axis=1))) >= min_med


def _match_species(band, gray, g_sq, i_sq, entry, y0, v_full, render_scale, k, min_score):
    has_dark, tmpls = entry
    bh, bw = band.shape[:2]
    hits = []
    kernel = np.ones((7, 7), np.uint8)
    for sc, area, mt, tg_zero, sm, n, tg_norm, t_sq, tw, th, mx, my in tmpls:
        if th >= bh or tw >= bw:
            continue
        sg1 = cv2.matchTemplate(gray, sm, cv2.TM_CCORR)
        sg2 = cv2.matchTemplate(g_sq, sm, cv2.TM_CCORR)
        gnum = cv2.matchTemplate(gray, tg_zero, cv2.TM_CCORR)
        var_g = np.maximum(0.0, sg2 - (sg1 * sg1) / n)
        gcorr = gnum / (np.sqrt(var_g) * tg_norm + 1e-5)
        std_g = np.sqrt(var_g / n)
        valid = (gcorr >= 0.38) & (std_g >= 14.0)
        if not valid.any():
            continue
        s2 = cv2.matchTemplate(i_sq, sm, cv2.TM_CCORR)
        dot = cv2.matchTemplate(band, mt, cv2.TM_CCORR)
        rmse = np.sqrt(np.maximum(0.0, (s2 - 2.0 * dot + t_sq) / (3.0 * n)))
        score = gcorr - rmse / 75.0
        score = np.where(valid & (rmse <= 54.0), score, -2.0)
        dil = cv2.dilate(score, kernel)
        ys, xs = np.nonzero((score >= dil) & (score >= min_score))
        for y, x in zip(ys.tolist(), xs.tolist()):
            if has_dark and not _has_pupil(v_full, x, y + y0, tw, th, render_scale, k):
                continue
            if not _has_ring_contrast(band, sm, x, y):
                continue
            rank = float(score[y, x]) + 0.20 * sc
            hits.append((rank, float(score[y, x]), area, x, y + y0, tw, th, x + mx, y + y0 + my))
    return hits


def _nms(hits):
    kept = []
    for h in sorted(hits, key=lambda t: -t[0]):
        x, y, w, hh = h[3], h[4], h[5], h[6]
        cx, cy = x + w / 2.0, y + hh / 2.0
        if any(abs(cx - (g[3] + g[5] / 2.0)) < 0.55 * max(w, g[5])
               and abs(cy - (g[4] + g[6] / 2.0)) < 0.55 * max(hh, g[6])
               for g in kept):
            continue
        kept.append(h)
    return kept


def find_fish(pimg):
    """The fish sprites in a panel crop: [(x, y, w, h, area, cx, cy)].

    Stage 1 identifies the panel's species at coarse scale; stage 2 matches all
    scales and jump tilt angles for the leading species using masked grayscale
    correlation and colour RMSE, taking the top non-overlapping detections.
    (cx, cy) aims at the deepest interior point of the matched sprite mask.
    Sorted largest first.
    """
    ph, pw = pimg.shape[:2]
    if pw < 60 or ph < 40:
        return []
    bank1 = _stage1_bank()

    band1, gray1, gsq1, isq1, y0_1, k, v_full = _prep_band(pimg, _STAGE1_SCALE)
    sp_scores = []
    for species in _SPECIES:
        hits = _nms(_match_species(band1, gray1, gsq1, isq1, bank1[species],
                                   y0_1, v_full, _STAGE1_SCALE, k, min_score=-0.15))
        top = hits[:3]
        sp_scores.append((sum(h[1] + 0.40 for h in top), species))
    sp_scores.sort(reverse=True)
    if not sp_scores or sp_scores[0][0] <= 0:
        return []

    cand_species = [sp_scores[0][1]]
    if len(sp_scores) > 1 and sp_scores[0][0] - sp_scores[1][0] < 0.45:
        cand_species.append(sp_scores[1][1])

    band2, gray2, gsq2, isq2, y0_2, k, v_full = _prep_band(pimg, _STAGE2_SCALE)
    best_dets, best_val = [], -1e9
    for species in cand_species:
        hits = _nms(_match_species(band2, gray2, gsq2, isq2, _stage2_bank(species),
                                   y0_2, v_full, _STAGE2_SCALE, k, min_score=0.05))
        top = hits[:3]
        if len(top) < 2:
            continue
        val = sum(h[1] + 0.6 for h in top)
        if val > best_val:
            best_val = val
            best_dets = top

    # Ripples can produce three tiny matches, outranking two actual fish.
    # Recheck both leading species at higher resolution when no large fish
    # was found. Include low jumps that extend below the usual waterline.
    scale = _STAGE2_SCALE
    if not any(hit[5] >= 50 * scale for hit in best_dets):
        fine = 0.85
        band, gray, gsq, isq, y0, k, v_full = _prep_band(pimg, fine, bottom=0.72)
        best_score = 0
        for coarse, species in sp_scores[:2]:
            if coarse <= 0:
                continue
            hits = _nms(_match_species(band, gray, gsq, isq, _stage2_bank(species, fine),
                                       y0, v_full, fine, k, min_score=-0.05))[:3]
            if len(hits) != 3 or max(h[5] for h in hits) < 50 * fine:
                continue
            score = sum(h[1] for h in hits)
            if score > best_score:
                best_score, best_dets, scale = score, hits, fine

    fish = []
    for _rank, _score, area, x, y, tw, th, cx, cy in best_dets:
        rx = max(0, min(pw - 1, round(x / scale * k)))
        ry = max(0, min(ph - 1, round(y / scale * k)))
        rw = max(1, min(pw - rx, round(tw / scale * k)))
        rh = max(1, min(ph - ry, round(th / scale * k)))
        rcx = max(rx, min(rx + rw - 1, round(cx / scale * k)))
        rcy = max(ry, min(ry + rh - 1, round(cy / scale * k)))
        rarea = max(1, round(area * k * k))
        fish.append((rx, ry, rw, rh, rarea, rcx, rcy))
    fish.sort(key=lambda f: -f[4])
    return fish


def solve_picture(frame, data):
    """Plan: click the smallest (or biggest) fish."""
    px, py, pw, ph = data
    pimg = frame[py:py + ph, px:px + pw]
    hsv = cv2.cvtColor(pimg, cv2.COLOR_BGR2HSV)
    k = pw / 554.0
    band = hsv[int(55 * k):int(165 * k), int(20 * k):pw - int(20 * k)]
    if band.size:
        mean_s, std_v, min_v = float(np.mean(band[:, :, 1])), float(np.std(band[:, :, 2])), int(np.min(band[:, :, 2]))
        if mean_s < 70 or std_v < 10 or (mean_s < 120 and min_v > 100):
            return None
    title = read_title(frame, data)
    want = wanted_fish(title)
    if want is None:
        return None
    fish = find_fish(pimg)
    if len(fish) < 2:
        return None
    if want == SMALLEST:
        pick = min(fish, key=lambda f: f[4])
    else:
        pick = max(fish, key=lambda f: f[4])
    x, y, w, h, area, cx, cy = pick
    return {'kind': 'click', 'point': (px + cx, py + cy),
            'fish': len(fish), 'title': title}


# --- 6-part shape-grid checks --------------------------------------------------

GRID_PARTS = ('Top left', 'Top middle', 'Top right',
              'Bottom left', 'Bottom middle', 'Bottom right')
_GRID_MIN_SCORE = 0.78
_GRID_MIN_MARGIN = 0.035


def _contour_props(mask):
    cnts, _ = cv2.findContours((mask > 0).astype(np.uint8), cv2.RETR_EXTERNAL,
                               cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    contour = max(cnts, key=cv2.contourArea)
    area = float(cv2.contourArea(contour))
    peri = float(cv2.arcLength(contour, True))
    if area < 20 or peri <= 0:
        return None
    circ = 4.0 * np.pi * area / (peri * peri)
    hull_area = float(cv2.contourArea(cv2.convexHull(contour)))
    solidity = area / hull_area if hull_area > 0 else 1.0
    return contour, circ, solidity


def _norm_silhouette(mask, canvas=56, target_r=15.0):
    ys, xs = np.nonzero(mask > 0)
    area = float(ys.size)
    if area < 20:
        return None
    cy, cx = float(ys.mean()), float(xs.mean())
    sc = (target_r * np.sqrt(np.pi)) / np.sqrt(area)
    mat = np.array([[sc, 0.0, canvas / 2.0 - cx * sc],
                    [0.0, sc, canvas / 2.0 - cy * sc]], dtype=np.float32)
    return cv2.warpAffine((mask > 0).astype(np.uint8) * 255, mat, (canvas, canvas),
                          flags=cv2.INTER_LINEAR, borderValue=0) > 127


def _ref_rotations(ref_sil, step=5):
    h, w = ref_sil.shape
    centre = (w / 2.0, h / 2.0)
    rots = []
    for mirror in (False, True):
        base = (ref_sil[:, ::-1] if mirror else ref_sil).astype(np.uint8) * 255
        for ang in range(0, 360, step):
            mat = cv2.getRotationMatrix2D(centre, ang, 1.0)
            rot = cv2.warpAffine(base, mat, (w, h), flags=cv2.INTER_NEAREST, borderValue=0) > 127
            rots.append(rot)
    return np.stack(rots, axis=0)


def _shape_score(cand_mask, ref_rots, ref_c, ref_circ, ref_sol):
    sil = _norm_silhouette(cand_mask)
    if sil is None:
        return -1.0
    props = _contour_props(sil)
    if props is None:
        return -1.0
    contour, circ, sol = props
    inter = (ref_rots & sil[None, :, :]).sum(axis=(1, 2))
    union = (ref_rots | sil[None, :, :]).sum(axis=(1, 2))
    iou = float((inter / np.maximum(union, 1)).max())
    ms = min(float(cv2.matchShapes(ref_c, contour, cv2.CONTOURS_MATCH_I1, 0)), 0.5)
    return iou - 0.35 * abs(circ - ref_circ) - 0.35 * abs(sol - ref_sol) - 0.30 * ms


def _grid_ref_shape(pic):
    """Locate the white top-left reference box and its solid dark target shape."""
    ph, pw = pic.shape[:2]
    tl = pic[:ph // 2, :pw // 3]
    white = tl.min(axis=2) >= 235
    n, _, stats, _ = cv2.connectedComponentsWithStats(white.astype(np.uint8), 8)
    boxes = [tuple(int(v) for v in stats[i]) for i in range(1, n)
             if stats[i][2] >= 20 and stats[i][3] >= 20 and stats[i][4] >= 0.3 * stats[i][2] * stats[i][3]
             and 0.75 <= stats[i][2] / max(stats[i][3], 1) <= 1.35]
    if not boxes:
        return None
    rx, ry, rw, rh, _ = max(boxes, key=lambda r: r[4])
    margin = max(2, min(rw, rh) // 16)
    inner = pic[ry + margin:ry + rh - margin, rx + margin:rx + rw - margin]
    if inner.size == 0:
        return None
    dark = (inner.max(axis=2) < 110).astype(np.uint8)
    cnts, _ = cv2.findContours(dark, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    ref_c = max(cnts, key=cv2.contourArea)
    if cv2.contourArea(ref_c) < 30:
        return None
    clean = np.zeros_like(dark)
    cv2.drawContours(clean, [ref_c], -1, 1, -1)
    return (rx, ry, rw, rh), clean


def read_shape_count_canvas(pic):
    """Compare each filled silhouette to the reference, counting each location once."""
    ref = _grid_ref_shape(pic)
    if ref is None:
        return None
    (x, y, w, h), target = ref
    sil = _norm_silhouette(target)
    props = _contour_props(sil) if sil is not None else None
    if props is None:
        return None
    rotations = _ref_rotations(sil)
    bg = np.median(pic.reshape(-1, 3), axis=0)
    mask = (np.linalg.norm(pic.astype(np.float32) - bg, axis=2) > 55).astype(np.uint8)
    pad = max(3, round(min(w, h) * 0.1))
    mask[:y + h + pad, :x + w + pad] = 0
    # Fill hollow shapes before opening so the thin crossing lines disappear
    # without erasing the outlines themselves.
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(mask, contours, -1, 1, -1)
    k = max(5, round(pic.shape[0] * 0.04) | 1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN,
                            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    scores = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if min(w, h) < 2 * k or area < 3 * k * k:
            continue
        shape = (labels[y:y + h, x:x + w] == i).astype(np.uint8)
        scores.append(_shape_score(shape, rotations, *props))
    if not scores or any(0.72 <= score < _GRID_MIN_SCORE for score in scores):
        return None
    return str(sum(score >= _GRID_MIN_SCORE for score in scores))


def _grid_cell_candidates(pic, ref_box):
    ph, pw = pic.shape[:2]
    rx, ry, rw, rh = ref_box
    cell_w, cell_h = pw / 3.0, ph / 2.0
    bg = np.median(pic.reshape(-1, 3), axis=0)
    diff = np.linalg.norm(pic.astype(np.float32) - bg, axis=2)
    fg = (diff > 55).astype(np.uint8)
    pad = max(4, round(min(pw, ph) * 0.025))
    fg[max(0, ry - pad):min(ph, ry + rh + pad), max(0, rx - pad):min(pw, rx + rw + pad)] = 0

    hsv = cv2.cvtColor(pic, cv2.COLOR_BGR2HSV)
    h_ch, s_ch, v_ch = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    layers = [fg]
    for center in range(0, 180, 15):
        dh = np.minimum(np.abs(h_ch.astype(np.int16) - center),
                        180 - np.abs(h_ch.astype(np.int16) - center))
        layer = ((fg > 0) & (s_ch >= 45) & (dh <= 10)).astype(np.uint8)
        if layer.sum() >= 60:
            layers.append(layer)
    dark_layer = ((fg > 0) & (s_ch < 55) & (v_ch < 140)).astype(np.uint8)
    if dark_layer.sum() >= 60:
        layers.append(dark_layer)

    open_k = max(5, int(round(ph * 0.04)) | 1)
    k_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (open_k, open_k))
    k_close = np.ones((3, 3), np.uint8)
    min_area = max(60, int(cell_w * cell_h * 0.012))
    max_area = int(cell_w * cell_h * 0.65)
    max_w, max_h = cell_w * 0.85, cell_h * 0.85
    min_side = max(10, ph * 0.075)

    def cell_of(x, y, bw, bh):
        return int(y + bh / 2.0 >= cell_h) * 3 + min(2, int((x + bw / 2.0) // cell_w))

    cands = []
    for layer in layers:
        closed = cv2.morphologyEx(layer, cv2.MORPH_CLOSE, k_close)
        nh, lh, sth, _ = cv2.connectedComponentsWithStats(1 - closed, connectivity=4)
        for i in range(1, nh):
            x, y, bw, bh, area = (int(v) for v in sth[i])
            if x == 0 or y == 0 or x + bw >= pw or y + bh >= ph:
                continue
            if min_area <= area <= max_area and bw <= max_w and bh <= max_h:
                cands.append((cell_of(x, y, bw, bh), (lh[y:y + bh, x:x + bw] == i).astype(np.uint8)))

        opened = cv2.morphologyEx(closed, cv2.MORPH_OPEN, k_open)
        ns, ls, sts, _ = cv2.connectedComponentsWithStats(opened, connectivity=8)
        for i in range(1, ns):
            x, y, bw, bh, area = (int(v) for v in sts[i])
            if not (min_area <= area <= max_area and bw <= max_w and bh <= max_h):
                continue
            sm = (ls[y:y + bh, x:x + bw] == i).astype(np.uint8)
            cnts, _ = cv2.findContours(sm, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            filled = np.zeros_like(sm)
            cv2.drawContours(filled, cnts, -1, 1, -1)
            cands.append((cell_of(x, y, bw, bh), filled))

        nr, lr, str_, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
        for i in range(1, nr):
            x, y, bw, bh, area = (int(v) for v in str_[i])
            if not (min_area <= area <= max_area and bw <= max_w and bh <= max_h) or min(bw, bh) < min_side:
                continue
            rm = (lr[y:y + bh, x:x + bw] == i).astype(np.uint8)
            cnts, _ = cv2.findContours(rm, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if not cnts:
                continue
            contour = max(cnts, key=cv2.contourArea)
            (_, _), (rw_, rh_), _ = cv2.minAreaRect(contour)
            if min(rw_, rh_) < min_side:
                continue
            filled = np.zeros_like(rm)
            cv2.drawContours(filled, [contour], -1, 1, -1)
            cands.append((cell_of(x, y, bw, bh), filled))
    return cands


def _grid_prompt_kind(frame, canvas):
    """Classify a 2x3 grid prompt as 'grid_shape', 'odd_one_out', or None."""
    if not game_stats.ocr_available():
        return 'grid_shape'
    y_text, f_text = _canvas_prompt(frame, canvas)
    if not y_text and not f_text:
        return 'grid_shape'
    both = y_text + ' ' + f_text
    if any(tok in both for tok in ('ODD', 'FIVEBOXES', 'NUMBEREDBOX')):
        return 'odd_one_out'
    if any(tok in y_text for tok in ('TOP', 'LEFT', 'BOX', 'SHAPE')) or 'SIXPART' in f_text:
        return 'grid_shape'
    return None


def _box_shape_mask(sub):
    """Extract the filled shape mask from one numbered white box, ignoring box digit & thin lines."""
    sh, sw = sub.shape[:2]
    if sh < 16 or sw < 16:
        return None
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    # Dark crossing lines can have high saturation after JPEG compression.
    sat = ((hsv[:, :, 1] >= 45) & (hsv[:, :, 2] > 60) & (hsv[:, :, 2] < 245)).astype(np.uint8)
    non_white = (sub.min(axis=2) < 200).astype(np.uint8)
    # Mask out the box number digit in the top-left corner.
    sat[:int(sh * 0.32), :int(sw * 0.28)] = 0
    non_white[:int(sh * 0.32), :int(sw * 0.28)] = 0
    # Prefer saturated pixels when a coloured shape is present so crossing black lines vanish.
    sources = [sat, non_white] if int(sat.sum()) >= 60 else [non_white]
    bridge = np.ones((5, 5), np.uint8)
    min_side = min(sw, sh) * 0.16
    for src in sources:
        closed = cv2.morphologyEx(src, cv2.MORPH_CLOSE, bridge)
        nc, cl, cst, _ = cv2.connectedComponentsWithStats(closed, 8)
        best_mask, best_area = None, 0
        for j in range(1, nc):
            jx, jy, jw, jh, _ = (int(v) for v in cst[j])
            cm = (cl[jy:jy + jh, jx:jx + jw] == j).astype(np.uint8)
            cnts, _ = cv2.findContours(cm, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if not cnts:
                continue
            cnt = max(cnts, key=cv2.contourArea)
            (_, _), (rw_, rh_), _ = cv2.minAreaRect(cnt)
            if min(rw_, rh_) < min_side:
                continue
            filled = np.zeros_like(cm)
            cv2.drawContours(filled, [cnt], -1, 1, -1)
            fa = int(filled.sum())
            if fa > best_area:
                best_area = fa
                best_mask = filled
        if best_mask is not None and best_area >= 120:
            return best_mask
    return None


def match_odd_one_out(pic):
    """Return (box_index, margin) for the odd-one-out shape across 6 numbered white boxes, or None."""
    ph, pw = pic.shape[:2]
    white = pic.min(axis=2) >= 235
    n, _, stats, _ = cv2.connectedComponentsWithStats(white.astype(np.uint8), 8)
    boxes = []
    for i in range(1, n):
        bx, by, bw, bh, area = (int(v) for v in stats[i])
        if (bw >= pw * 0.14 and bh >= ph * 0.28
                and area >= 0.4 * bw * bh
                and 0.65 <= bw / max(bh, 1) <= 1.5):
            boxes.append((bx, by, bw, bh))
    if len(boxes) != 6:
        return None
    boxes.sort(key=lambda b: (b[1] >= ph * 0.45, b[0]))
    entries = []
    for bx, by, bw, bh in boxes:
        m = max(3, min(bw, bh) // 18)
        mask = _box_shape_mask(pic[by + m:by + bh - m, bx + m:bx + bw - m])
        if mask is None:
            return None
        sil = _norm_silhouette(mask)
        props = _contour_props(sil) if sil is not None else None
        if props is None:
            return None
        entries.append((mask, sil, props))
    sim = np.zeros((6, 6), dtype=np.float32)
    for i in range(6):
        rots = _ref_rotations(entries[i][1])
        ref_c, ref_circ, ref_sol = entries[i][2]
        for j in range(6):
            if i != j:
                sim[i, j] = _shape_score(entries[j][0], rots, ref_c, ref_circ, ref_sol)
    sim = 0.5 * (sim + sim.T)
    meds = [float(np.median([sim[i, j] for j in range(6) if j != i])) for i in range(6)]
    ranked = sorted(enumerate(meds), key=lambda kv: kv[1])
    odd_i, odd_sim = ranked[0]
    second_sim = ranked[1][1]
    margin = second_sim - odd_sim
    if second_sim < 0.72 or margin < 0.12:
        return None
    return odd_i, margin


def match_grid_part(pic):
    """Return (cell_index, best_score, margin) for a 6-part shape canvas, or None."""
    ref = _grid_ref_shape(pic)
    if ref is None:
        return None
    ref_box, ref_mask = ref
    ref_sil = _norm_silhouette(ref_mask)
    if ref_sil is None:
        return None
    props = _contour_props(ref_sil)
    if props is None:
        return None
    ref_c, ref_circ, ref_sol = props
    rots = _ref_rotations(ref_sil)
    scores = [0.0] * 6
    for ci, mask in _grid_cell_candidates(pic, ref_box):
        sc = _shape_score(mask, rots, ref_c, ref_circ, ref_sol)
        if sc > scores[ci]:
            scores[ci] = sc
    ranked = sorted(enumerate(scores), key=lambda kv: -kv[1])
    best_i, best_sc = ranked[0]
    margin = best_sc - ranked[1][1]
    confident = ((best_sc >= _GRID_MIN_SCORE and margin >= _GRID_MIN_MARGIN)
                 or (best_sc >= 0.70 and margin >= 0.15))
    if not confident:
        return None
    return best_i, best_sc, margin


def solve_grid(frame, data):
    """Plan: click the grid button matching the 6-part shape or odd-one-out check."""
    kind = _grid_prompt_kind(frame, data.canvas)
    if kind is None:
        return None
    cx, cy, cw, ch = data.canvas
    pic = frame[cy:cy + ch, cx:cx + cw]
    if pic.size == 0:
        return None
    if kind == 'odd_one_out':
        match = match_odd_one_out(pic)
        if match is None:
            return None
        odd_i, margin = match
        return {
            'kind': 'click',
            'point': data.buttons[odd_i].centre,
            'part': f'Box {odd_i + 1}',
            'score': round(margin, 3),
        }
    match = match_grid_part(pic)
    if match is None:
        return None
    best_i, best_sc, _margin = match
    return {
        'kind': 'click',
        'point': data.buttons[best_i].centre,
        'part': GRID_PARTS[best_i],
        'score': round(best_sc, 3),
    }


# --- entry point ---------------------------------------------------------------

def solve(frame, state, data):
    """Plan for the Quick check on screen, or None if it should be left to a human."""
    if state != 'quick_check' or data is None:
        return None
    if isinstance(data, vision.GridCheck):
        return solve_grid(frame, data)
    if isinstance(data, tuple) and len(data) == 2 and isinstance(data[0], vision.Button):
        return solve_typed(frame, data)
    if isinstance(data, tuple) and len(data) == 4:
        return solve_picture(frame, data)
    return None
