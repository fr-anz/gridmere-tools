"""Write a labelled dataset of composited fish images.

    python -m bench.generate --split all

Each image is a background from `backgrounds` with 0..4 chart sprites pasted
through their masks. Because the generator chose the sprite, the scale and the
paste point, the label is exact: the box is measured from the *rendered* mask,
so the sprite's chart size and its drawn size are both recorded truthfully.
"""
import json
from pathlib import Path

import cv2
import numpy as np

from . import backgrounds, sprite

OUT_DIR = Path(__file__).resolve().parent / 'out'
SCALES = (1.0, 1.25, 2.0)   # 1.25 is the game's current UI scale, 2.0 is 200%
SPLITS = ('train', 'val', 'test')
# Share of images by number of fish: single fish first, then a few, then none.
FISH_COUNTS = ((1, 0.55), (2, 0.18), (3, 0.10), (4, 0.05), (0, 0.12))
DEFAULTS = {'train': 120, 'val': 60, 'test': 80}
SEEDS = {'train': 1001, 'val': 1002, 'test': 1003}


def _count(rng):
    draw = rng.random()
    acc = 0.0
    for count, weight in FISH_COUNTS:
        acc += weight
        if draw <= acc:
            return count
    return 1


def _fits(box, placed, margin=2):
    x, y, w, h = box
    if x < margin or y < margin or x + w > backgrounds.CANVAS_W - margin or y + h > backgrounds.CANVAS_H - margin:
        return False
    for px, py, pw, ph in placed:
        if x < px + pw and px < x + w and y < py + ph and py < y + h:
            return False
    return True


def _paste(canvas, image, mask, x, y):
    region = canvas[y:y + mask.shape[0], x:x + mask.shape[1]]
    region[mask] = image[mask]


def _debris(rng, canvas):
    """Bubbles, rocks and weed: everything in a scene that looks a little fishy."""
    for _ in range(int(rng.integers(1, 4))):
        kind = rng.integers(3)
        centre = (int(rng.integers(30, backgrounds.CANVAS_W - 30)),
                  int(rng.integers(30, backgrounds.CANVAS_H - 30)))
        if kind == 0:      # bubble: light rim, hollow middle
            r = int(rng.integers(6, 16))
            cv2.circle(canvas, centre, r, (235, 235, 235), 2, cv2.LINE_AA)
        elif kind == 1:    # rock slab: flat polygon
            pts = np.array([[centre[0] + int(rng.integers(-40, 40)), centre[1] + int(rng.integers(-20, 20))]
                            for _ in range(5)], np.int32)
            colour = backgrounds._GROUND[int(rng.integers(len(backgrounds._GROUND)))]
            cv2.fillPoly(canvas, [pts], tuple(int(v) for v in colour), cv2.LINE_AA)
        else:              # weed: a wavy vertical strip
            xs = np.arange(centre[1] - 40, centre[1] + 40)
            xs = (centre[0] + 6 * np.sin(xs / 12.0)).astype(np.int32)
            pts = np.stack((xs, np.arange(centre[1] - 40, centre[1] + 40)), axis=1)
            cv2.polylines(canvas, [pts], False, (60, 130, 60), int(rng.integers(4, 9)), cv2.LINE_AA)
    return canvas


def sample(rng, source_name, ui_scale, count):
    """One labelled image: (canvas, objects)."""
    canvas = backgrounds.make(source_name, rng)
    source = backgrounds.source(source_name)
    objects, placed = [], []
    for _ in range(count):
        # A "similar" background is only a stress test when the fish is the
        # species it mimics, so most fish drawn there are that species.
        if source.target and rng.random() < 0.6:
            species = source.target
        else:
            species = sprite.SPECIES[int(rng.integers(len(sprite.SPECIES)))]
        tier = sprite.TIERS[int(rng.integers(len(sprite.TIERS)))]
        flipped = bool(rng.integers(2))
        image, mask = sprite.render(species, tier, ui_scale, flipped)
        box = sprite.mask_box(mask)
        if box is None:
            continue
        bw, bh = box[2], box[3]
        for _attempt in range(60):
            x = int(rng.integers(0, max(1, backgrounds.CANVAS_W - bw)))
            y = int(rng.integers(0, max(1, backgrounds.CANVAS_H - bh)))
            if _fits((x, y, bw, bh), placed):
                _paste(canvas, image, mask, x, y)
                placed.append((x, y, bw, bh))
                objects.append({'species': species, 'size': tier,
                                'bbox_xywh': [x + box[0], y + box[1], bw, bh],
                                'flipped': flipped})
                break
    if not objects:
        _debris(rng, canvas)
    return canvas, objects


def write_split(split, count, out_dir=OUT_DIR, seed=None, jpeg_quality=None):
    """Generate `count` images for `split`; returns the list of records."""
    base = split[:-5] if split.endswith('_jpeg') else split
    seed = SEEDS.get(base, 1000 + SPLITS.index(base)) if seed is None else seed
    rng = np.random.default_rng(seed)
    sources = backgrounds.sources(base)
    folder = Path(out_dir) / split
    folder.mkdir(parents=True, exist_ok=True)
    suffix = '.jpg' if jpeg_quality is not None else '.png'
    records = []
    for index in range(count):
        chosen = sources[index % len(sources)]
        ui_scale = SCALES[index % len(SCALES)]
        canvas, objects = sample(rng, chosen.name, ui_scale, _count(rng))
        name = f'{split}_{index:04d}{suffix}'
        if jpeg_quality is None:
            cv2.imwrite(str(folder / name), canvas)
        else:
            cv2.imwrite(str(folder / name), canvas, [cv2.IMWRITE_JPEG_QUALITY, jpeg_quality])
        record = {'image': name, 'split': split, 'background': chosen.name,
                  'background_kind': chosen.kind, 'ui_scale': ui_scale,
                  'canvas': [backgrounds.CANVAS_W, backgrounds.CANVAS_H], 'objects': objects}
        (folder / f'{Path(name).stem}.json').write_text(json.dumps(record, indent=1))
        records.append(record)
    (Path(out_dir) / f'{split}.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in records))
    (Path(out_dir) / f'{split}_meta.json').write_text(json.dumps(
        {'split': split, 'count': count, 'seed': seed, 'scales': list(SCALES),
         'sources': [{'name': s.name, 'kind': s.kind} for s in sources],
         'jpeg_quality': jpeg_quality}, indent=2))
    return records


def load(out_dir=OUT_DIR, split='test'):
    """Records of a split, read back from the labels written next to the images."""
    folder = Path(out_dir) / split
    records = []
    for path in sorted(folder.glob('*.json')):
        data = json.loads(path.read_text())
        if 'image' in data:      # skip anything else that lands in the folder
            records.append(data)
    return records


def image(record, out_dir=OUT_DIR):
    path = Path(out_dir) / record['split'] / record['image']
    picture = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if picture is None:
        raise FileNotFoundError(path)
    return picture
