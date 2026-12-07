"""Background sources for the benchmark, split by source.

Each source is a small generator of a 640x360 canvas: either a synthetic scene
(plain, textured, or a colour close to a species' body) or a crop of a real
1080p frame. The split is assigned per *source*, so several pieces cropped from
one screenshot can never straddle train, validation and test.

The three sets overlap in conditions but never in sources:

    split   plain          textured     similar colour   real scene
    train   plain_water    streaks      like_herring     scene_idle
    val     plain_grey     noise        like_tuna        scene_minigame
    test    plain_ground   blobs        like_pufferfish  scene_minigame_box

Test therefore measures generalization to unseen backgrounds of every
condition it is measured on.
"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from . import sprite

FIXTURES = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures'
CANVAS_W, CANVAS_H = 640, 360
CANVAS = (CANVAS_W, CANVAS_H)

# Water and ground tones measured from the game's own frames.
_WATER = ((255, 169, 0), (247, 169, 19), (205, 176, 139), (200, 179, 140))
_GROUND = ((121, 92, 40), (90, 70, 45), (150, 120, 80))
_GREY = ((150, 150, 150), (120, 128, 128))


def _flat(rng, colours):
    colour = np.array(colours[int(rng.integers(len(colours)))], np.int16)
    colour += rng.integers(-8, 9, size=3)
    canvas = np.empty((CANVAS_H, CANVAS_W, 3), np.uint8)
    canvas[:] = np.clip(colour, 0, 255).astype(np.uint8)
    return canvas


def _streaks(rng, colours):
    """Water with the game's soft diagonal bands."""
    canvas = _flat(rng, colours)
    overlay = canvas.copy()
    for _ in range(int(rng.integers(4, 10))):
        x = int(rng.integers(-CANVAS_W, CANVAS_W))
        width = int(rng.integers(18, 90))
        light = bool(rng.integers(2))
        shade = np.array([28, 24, 20] if light else [-26, -22, -18], np.int16)
        start = (x, -40)
        end = (x + int(rng.integers(60, 220)), CANVAS_H + 40)
        cv2.line(overlay, start, end, tuple(int(v) for v in np.clip(shade + canvas[0, 0], 0, 255)),
                 width, cv2.LINE_AA)
    return cv2.addWeighted(overlay, 0.55, canvas, 0.45, 0)


def _noise(rng, colours):
    canvas = _flat(rng, colours)
    grain = rng.normal(0, 11, size=canvas.shape).astype(np.int16)
    return np.clip(canvas.astype(np.int16) + grain, 0, 255).astype(np.uint8)


def _blobs(rng, colours):
    canvas = _flat(rng, colours)
    for _ in range(int(rng.integers(5, 12))):
        centre = (int(rng.integers(0, CANVAS_W)), int(rng.integers(0, CANVAS_H)))
        axes = (int(rng.integers(20, 120)), int(rng.integers(12, 70)))
        shade = np.array(canvas[centre[1], centre[0]], np.int16) + int(rng.integers(-45, 45))
        cv2.ellipse(canvas, centre, axes, float(rng.integers(0, 180)), 0, 360,
                    tuple(int(v) for v in np.clip(shade, 0, 255)), -1, cv2.LINE_AA)
    return canvas


def _like(rng, species):
    """A scene drawn in a colour close to one species' body."""
    colour = sprite.mean_colour(species)
    canvas = np.empty((CANVAS_H, CANVAS_W, 3), np.uint8)
    canvas[:] = np.clip(colour + rng.integers(-10, 11, size=3), 0, 255).astype(np.uint8)
    return _noise(rng, (tuple(int(v) for v in np.clip(colour, 0, 255)),))


BAND = (700, 900)     # clean open water in the recorded 1080p frames
PATCH = (320, 180)    # four patches make one 640x360 canvas


def _scene(frame_name):
    """640x360 of real water, built from four patches of one recorded frame.

    The recorded frames are covered in UI - coin HUD, aquarium row, hotbar with
    the game's own fish sprites, characters at the surface - and those sprites
    would be unlabelled fish in the background. The band between the hotbar and
    the inventory is clean water, so the canvas is tiled from it. Patches never
    leave the frame they come from, so the split by source still holds.
    """
    @lru_cache(maxsize=None)
    def frame():
        image = cv2.imread(str(FIXTURES / frame_name))
        if image is None:
            raise FileNotFoundError(FIXTURES / frame_name)
        return image

    def make(rng):
        image = frame()
        tiles = []
        for _ in range(4):
            x = int(rng.integers(20, 880))
            y = int(rng.integers(BAND[0], BAND[1] - PATCH[1] + 1))
            tiles.append(image[y:y + PATCH[1], x:x + PATCH[0]])
        return np.ascontiguousarray(np.vstack([np.hstack(tiles[:2]), np.hstack(tiles[2:])]))

    return make


@dataclass(frozen=True)
class Source:
    name: str
    kind: str        # plain | textured | similar | scene
    split: str
    make: object
    target: str = None   # for 'similar': the species the background colour mimics


SOURCES = (
    Source('plain_water', 'plain', 'train', lambda rng: _flat(rng, _WATER)),
    Source('plain_grey', 'plain', 'val', lambda rng: _flat(rng, _GREY)),
    Source('plain_ground', 'plain', 'test', lambda rng: _flat(rng, _GROUND)),

    Source('streaks', 'textured', 'train', lambda rng: _streaks(rng, _WATER)),
    Source('noise', 'textured', 'val', lambda rng: _noise(rng, _WATER)),
    Source('blobs', 'textured', 'test', lambda rng: _blobs(rng, _WATER)),

    Source('like_herring', 'similar', 'train', lambda rng: _like(rng, 'herring'), 'herring'),
    Source('like_tuna', 'similar', 'val', lambda rng: _like(rng, 'tuna'), 'tuna'),
    Source('like_pufferfish', 'similar', 'test', lambda rng: _like(rng, 'pufferfish'), 'pufferfish'),

    Source('scene_idle', 'scene', 'train', _scene('idle.jpg')),
    Source('scene_minigame', 'scene', 'val', _scene('minigame_full.jpg')),
    Source('scene_minigame_box', 'scene', 'test', _scene('minigame_in_box.jpg')),
)


def sources(split):
    return [s for s in SOURCES if s.split == split]


def source(name):
    for s in SOURCES:
        if s.name == name:
            return s
    raise KeyError(name)


def make(name, rng):
    return source(name).make(rng)
