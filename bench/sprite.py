"""The game's reference chart: 25 fish sprites, their masks and chart sizes.

The chart is what makes the benchmark self-labelling: every image `generate`
writes is composed from one of these sprites, so species, chart tier, rendered
box and orientation are known before the image exists.
"""
import json
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

SPRITES_DIR = Path(__file__).resolve().parents[1] / 'assets' / 'sprites'
SPECIES = (
    'goldfish', 'herring', 'pufferfish', 'piranha', 'tuna',
    'burnt_fish', 'lavafish', 'inferno_angler', 'obsidian_fish', 'volcano_fish',
    'radioactive_fish', 'distinguished_gentleman_fish', 'fish_with_three_eyes',
    'two_headed_fish', 'mahi_mahi',
    'icefish', 'candy_cane_fish', 'snowman_fish', 'penguinfish', 'polarbear_fish',
    'rainbowfish', 'lovefish', 'goof_fish', 'venomous_looking_fish', 'clownfish',
    'cloudfish', 'birdfish', 'balloonfish', 'sunfish', 'moonfish',
)
TIERS = ('tiny', 'small', 'medium', 'large', 'huge')


def mask_box(mask):
    """(x, y, w, h) of the set pixels of a bool mask, or None if it is empty.

    Labels are always taken from the rendered mask, so padding around a sprite
    can never leak into a ground-truth box.
    """
    rows = np.flatnonzero(mask.any(axis=1))
    if not rows.size:
        return None
    cols = np.flatnonzero(mask.any(axis=0))
    return int(cols[0]), int(rows[0]), int(cols[-1] - cols[0] + 1), int(rows[-1] - rows[0] + 1)


@lru_cache(maxsize=None)
def art(species, tier):
    """(BGR sprite, bool mask) cropped to the mask's non-transparent box."""
    if species not in SPECIES or tier not in TIERS:
        raise KeyError(f'{tier}_{species} is not in the chart')
    image = cv2.imread(str(SPRITES_DIR / f'{tier}_{species}.png'))
    mask = cv2.imread(str(SPRITES_DIR / f'{tier}_{species}_mask.png'), cv2.IMREAD_GRAYSCALE)
    if image is None or mask is None:
        raise FileNotFoundError(f'{tier}_{species} is missing from {SPRITES_DIR}')
    solid = mask > 127
    box = mask_box(solid)
    if box is None:
        raise ValueError(f'{tier}_{species} has an empty mask')
    x, y, w, h = box
    return np.ascontiguousarray(image[y:y + h, x:x + w]), np.ascontiguousarray(solid[y:y + h, x:x + w])


@lru_cache(maxsize=None)
def reference_dims(species, tier):
    """(w, h) of the sprite as the chart draws it, i.e. at 100% render scale."""
    return art(species, tier)[1].shape[1], art(species, tier)[1].shape[0]


def render(species, tier, scale, flipped=False, interpolation=cv2.INTER_LINEAR):
    """Sprite and mask resized to `scale`, optionally mirrored left-to-right."""
    image, mask = art(species, tier)
    if flipped:
        image, mask = image[:, ::-1], mask[:, ::-1]
    w = max(1, round(mask.shape[1] * scale))
    h = max(1, round(mask.shape[0] * scale))
    image = cv2.resize(np.ascontiguousarray(image), (w, h), interpolation=interpolation)
    resized = cv2.resize(mask.astype(np.uint8) * 255, (w, h), interpolation=interpolation) > 127
    return image, resized


@lru_cache(maxsize=None)
def mean_colour(species):
    """Mean body colour (BGR) of the chart's sprites of `species`.

    Used for the "similarly coloured background" condition: a scene drawn this
    close to a fish can hide it, which is where a colour-only detector breaks.
    """
    with open(SPRITES_DIR / 'manifest.json') as f:
        manifest = json.load(f)
    colours = [v['mean_bgr'] for k, v in manifest.items() if k.endswith('_' + species)]
    return np.mean(np.array(colours, float), axis=0)


def chart_keys():
    """Every (species, tier) of the chart, largest first."""
    keys = [(s, t) for t in TIERS for s in SPECIES]
    return sorted(keys, key=lambda k: -reference_dims(*k)[0] * reference_dims(*k)[1])
