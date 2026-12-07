"""Baseline fish recognizer: background subtraction, silhouettes, measured size.

Three stages, each one measurable on its own:

* **Detection** - pixels far from the scene's dominant colours are foreground;
  connected components of that mask are candidate fish.
* **Species** - every candidate mask and every chart mask is fitted into the
  same square canvas with its aspect ratio kept and compared by intersection
  over union, in both orientations. The species' best tier wins; when the two
  best species are close the answer is `None` (unknown), which is what keeps
  the recognizer from guessing between a tuna and a herring.
* **Size** - from the *original* crop, never the normalized one: the box
  divided by the render scale (`ui_scale`) is compared with the chart
  dimensions of the predicted species.
"""
from dataclasses import dataclass, field
from functools import lru_cache

import cv2
import numpy as np

from . import sprite

SETTINGS = {
    'diff': 34,        # how far a pixel must sit from the scene's dominant colours
    'iou': 0.5,        # weakest silhouette match still counted as a fish
    'margin': 0.05,    # best species minus runner-up; below this the answer is unknown
    'min_area': 90,    # smallest candidate in chart pixels squared
    'canvas': 64,      # side of the square canvas masks are fitted into
    'colours': 2,      # how many scene colours count as background
}


@dataclass
class Detection:
    bbox: tuple          # (x, y, w, h) in image pixels
    species: str | None  # None when the species was too close to call
    size: str | None     # chart tier, None when no species was predicted
    score: float         # silhouette IoU of the best chart match
    margin: float        # best species IoU minus the runner-up's
    scores: dict = field(default_factory=dict)


@dataclass
class Candidate:
    bbox: tuple
    scores: dict         # species -> best IoU over that species' tiers and flips


def border_colours(image, k=4, share=0.02, width=5):
    """The few colours the scene is drawn in, sampled from its border.

    A fish is never at the border (candidates touching it are dropped), so the
    border is the part of the frame that is certainly background. Sampling the
    whole image instead lets a large fish's body colour become background: on a
    flat scene the fish's own tones are the next most common colours there are.
    """
    quantized = (image >> 3).astype(np.int32)
    index = quantized[:, :, 0] * 1024 + quantized[:, :, 1] * 32 + quantized[:, :, 2]
    border = np.zeros(image.shape[:2], bool)
    border[:width] = border[-width:] = True
    border[:, :width] = border[:, -width:] = True
    counts = np.bincount(index[border].ravel(), minlength=32768)
    colours = []
    for cell in np.argsort(counts)[::-1][:k]:
        if counts[cell] < share * border.sum():
            continue
        colours.append(((cell // 1024) * 8 + 4, ((cell // 32) % 32) * 8 + 4, (cell % 32) * 8 + 4))
    return np.array(colours, np.int32)


def foreground(image, diff=34, k=4):
    """True where the image leaves every background colour by more than `diff`."""
    colours = border_colours(image, k)
    if not len(colours):
        return np.zeros(image.shape[:2], bool)
    pixels = image.astype(np.int32)
    distance = np.min([np.abs(pixels - c).max(axis=2) for c in colours], axis=0)
    return distance > diff


def _solid(fg):
    """Clean up and fill the mask so a fish's shading does not split it."""
    mask = cv2.morphologyEx(fg.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(mask)
    cv2.drawContours(filled, contours, -1, 1, -1)
    return filled > 0


def _fitted(mask, canvas):
    """Mask fitted into a `canvas` square, aspect ratio kept, centred."""
    h, w = mask.shape
    scale = min(canvas / max(w, 1), canvas / max(h, 1))
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    small = cv2.resize(mask.astype(np.uint8) * 255, (nw, nh), interpolation=cv2.INTER_AREA) > 127
    out = np.zeros((canvas, canvas), bool)
    ox, oy = (canvas - nw) // 2, (canvas - nh) // 2
    out[oy:oy + nh, ox:ox + nw] = small
    return out


@lru_cache(maxsize=None)
def _references(canvas):
    """Every chart sprite, both orientations, fitted into the comparison canvas."""
    refs = []
    for species, tier in sprite.chart_keys():
        mask = sprite.art(species, tier)[1]
        refs.append((species, tier, _fitted(mask, canvas)))
        refs.append((species, tier, _fitted(mask[:, ::-1], canvas)))
    return refs


def _iou(a, b):
    union = (a | b).sum()
    return float((a & b).sum() / union) if union else 0.0


def classify(mask, canvas=64):
    """Species -> best silhouette IoU, for one candidate mask."""
    fitted = _fitted(mask, canvas)
    best = {}
    for species, _tier, ref in _references(canvas):
        score = _iou(fitted, ref)
        if score > best.get(species, 0.0):
            best[species] = score
    return best


def predict_size(species, width, height, ui_scale):
    """Chart tier whose own dimensions best match the measured box."""
    if species is None:
        return None
    best = (None, float('inf'))
    for tier in sprite.TIERS:
        rw, rh = sprite.reference_dims(species, tier)
        error = abs(np.log(max(width / ui_scale, 1e-6) / rw)) + abs(np.log(max(height / ui_scale, 1e-6) / rh))
        if error < best[1]:
            best = (tier, error)
    return best[0]


def _chart_limits(ui_scale):
    widest = max(sprite.reference_dims(*k)[0] for k in sprite.chart_keys())
    tallest = max(sprite.reference_dims(*k)[1] for k in sprite.chart_keys())
    return widest * ui_scale * 1.3, tallest * ui_scale * 1.3


def candidates(image, ui_scale=1.0, diff=SETTINGS['diff'], min_area=SETTINGS['min_area'],
               canvas=SETTINGS['canvas'], colours=SETTINGS['colours']):
    """Raw candidate silhouettes with their species scores; no thresholds yet.

    Tuning works from these, so a sweep over thresholds does not re-run the
    expensive part (masking, connected components, 50 IoU comparisons).
    """
    mask = _solid(foreground(image, diff, colours))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    max_w, max_h = _chart_limits(ui_scale)
    found = []
    for i in range(1, count):
        x, y, w, h, area = (int(v) for v in stats[i])
        if area < min_area * ui_scale ** 2:
            continue
        if w > max_w or h > max_h:
            continue                       # scenery, or two fish merged into one blob
        if not 0.7 <= w / max(h, 1) <= 6.5:
            continue
        if x <= 0 or y <= 0 or x + w >= mask.shape[1] or y + h >= mask.shape[0]:
            continue                       # cut off by the frame: not a whole fish
        found.append(Candidate((x, y, w, h), classify(labels[y:y + h, x:x + w] == i, int(canvas))))
    return found


def decide(cands, ui_scale=1.0, iou=SETTINGS['iou'], margin=SETTINGS['margin']):
    """Turn candidates into Detections: reject weak shapes, name close calls unknown."""
    found = []
    for cand in cands:
        order = sorted(cand.scores.items(), key=lambda kv: -kv[1])
        if not order:
            continue
        species, score = order[0]
        runner_up = order[1][1] if len(order) > 1 else 0.0
        confidence = score - runner_up
        if score < iou:
            continue                       # not shaped like any chart sprite
        named = species if confidence >= margin else None
        bbox = cand.bbox
        found.append(Detection(bbox, named, predict_size(named, bbox[2], bbox[3], ui_scale),
                               score, confidence, cand.scores))
    return sorted(found, key=lambda d: d.bbox[0])


def detect(image, ui_scale=1.0, **overrides):
    """Candidate fish in `image`, as Detections sorted left to right."""
    settings = dict(SETTINGS, **overrides)
    cands = candidates(image, ui_scale, settings['diff'], settings['min_area'],
                       settings['canvas'], settings['colours'])
    return decide(cands, ui_scale, settings['iou'], settings['margin'])
