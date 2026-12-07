"""Metrics, breakdowns and failure sheets for the synthetic benchmark.

The generator already knows the answer, so the evaluation is fully automatic:

* detection recall - labelled fish that got a matching box (IoU >= 0.5),
* false positives per image - boxes on nothing, including debris and scenery,
* species accuracy on matched fish (unknown counts as wrong, and is reported),
* size accuracy on matched fish, measured against the chart tier.

`mode='oracle'` feeds the recognizer the generator's own masks, so the numbers
show how well silhouettes separate species *with perfect segmentation*;
`mode='estimated'` repeats it with masks taken from the image, which is where
segmentation errors enter.

Every number is also broken down by chart tier and by render scale, because an
overall score hides exactly the cases worth fixing (tiny fish at 200%, say).
"""
import json
from pathlib import Path

import cv2
import numpy as np

from . import generate, recognize, sprite

PAGE_IMAGES = 24
THUMB = (320, 180)
COLS = 4


def iou_xywh(a, b):
    """Intersection over union of two (x, y, w, h) boxes."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    union = aw * ah + bw * bh - inter
    return inter / union if union else 0.0


def match(detections, objects, min_iou=0.5):
    """Greedy best-first pairing: (pairs, missed labels, spare detections)."""
    pairs = []
    for di, det in enumerate(detections):
        for oi, obj in enumerate(objects):
            score = iou_xywh(det.bbox, obj['bbox_xywh'])
            if score >= min_iou:
                pairs.append((score, di, oi))
    pairs.sort(reverse=True)
    used_d, used_o = set(), set()
    matched = []
    for score, di, oi in pairs:
        if di in used_d or oi in used_o:
            continue
        used_d.add(di)
        used_o.add(oi)
        matched.append({'detection': di, 'object': oi, 'iou': score})
    missed = [i for i in range(len(objects)) if i not in used_o]
    spare = [i for i in range(len(detections)) if i not in used_d]
    return matched, missed, spare


def _oracle_candidates(record, settings):
    """The generator's own masks as candidates: segmentation made perfect."""
    found = []
    for obj in record['objects']:
        mask = sprite.render(obj['species'], obj['size'], record['ui_scale'], obj['flipped'])[1]
        found.append(recognize.Candidate(tuple(obj['bbox_xywh']),
                                         recognize.classify(mask, int(settings['canvas']))))
    return found


def run(record, settings, image=None, mode='estimated'):
    """Detections and matches for one labelled image."""
    if mode == 'oracle':
        candidates = _oracle_candidates(record, settings)
    else:
        picture = generate.image(record) if image is None else image
        candidates = recognize.candidates(picture, record['ui_scale'], settings['diff'],
                                          settings['min_area'], settings['canvas'], settings['colours'])
    detections = recognize.decide(candidates, record['ui_scale'], settings['iou'], settings['margin'])
    matched, missed, spare = match(detections, record['objects'])
    return {'record': record, 'detections': detections,
            'matched': matched, 'missed': missed, 'spare': spare}


def _counts(rows, tier=None):
    """Label-level counts, optionally restricted to one chart tier."""
    counts = {'images': len(rows), 'labels': 0, 'detections': 0, 'matched': 0,
              'species_hits': 0, 'size_hits': 0, 'unknown': 0}
    for row in rows:
        counts['detections'] += len(row['detections'])
        pairs = {p['object']: p for p in row['matched']}
        for index, obj in enumerate(row['record']['objects']):
            if tier is not None and obj['size'] != tier:
                continue
            counts['labels'] += 1
            pair = pairs.get(index)
            if pair is None:
                continue
            counts['matched'] += 1
            det = row['detections'][pair['detection']]
            counts['species_hits'] += int(det.species == obj['species'])
            counts['size_hits'] += int(det.size == obj['size'])
            counts['unknown'] += int(det.species is None)
    return counts


def _block(rows, tier=None):
    counts = _counts(rows, tier)
    matched = counts['matched']
    block = {'images': counts['images'], 'labels': counts['labels'],
             'detections': counts['detections'], 'matched': matched,
             'recall': matched / counts['labels'] if counts['labels'] else None,
             'species_accuracy': counts['species_hits'] / matched if matched else None,
             'size_accuracy': counts['size_hits'] / matched if matched else None,
             'unknown_share': counts['unknown'] / matched if matched else None,
             # accuracy among the fish the recognizer was willing to name
             'answered_accuracy': (counts['species_hits'] / (matched - counts['unknown'])
                                   if matched > counts['unknown'] else None)}
    if tier is None:
        # False positives are an image-level number; per tier it would repeat.
        block['false_positives_per_image'] = (
            (counts['detections'] - matched) / counts['images'] if counts['images'] else None)
    return block


def aggregate(rows, split='', mode='estimated'):
    """The headline numbers plus every breakdown the failure sheets need."""
    summary = _block(rows)
    summary['split'] = split
    summary['mode'] = mode
    summary['by_size'] = {tier: _block(rows, tier) for tier in sprite.TIERS
                          if any(o['size'] == tier for r in rows for o in r['record']['objects'])}
    summary['by_ui_scale'] = {}
    for scale in sorted({round(r['record']['ui_scale'], 3) for r in rows}):
        summary['by_ui_scale'][f'{scale:g}'] = _block(
            [r for r in rows if round(r['record']['ui_scale'], 3) == scale])
    summary['by_background_kind'] = {}
    for kind in sorted({r['record']['background_kind'] for r in rows}):
        summary['by_background_kind'][kind] = _block(
            [r for r in rows if r['record']['background_kind'] == kind])
    return summary


def _draw(image, row):
    """One thumbnail with expected (green) and predicted (red) boxes labelled."""
    record = row['record']
    thumb = cv2.resize(image, THUMB, interpolation=cv2.INTER_AREA)
    sx, sy = THUMB[0] / image.shape[1], THUMB[1] / image.shape[0]
    for obj in record['objects']:
        x, y, w, h = (int(v) for v in obj['bbox_xywh'])
        cv2.rectangle(thumb, (int(x * sx), int(y * sy)), (int((x + w) * sx), int((y + h) * sy)),
                      (0, 200, 0), 1)
    for det in row['detections']:
        x, y, w, h = det.bbox
        cv2.rectangle(thumb, (int(x * sx), int(y * sy)), (int((x + w) * sx), int((y + h) * sy)),
                      (0, 0, 255), 1)
        cv2.putText(thumb, f'{det.species or "?"}/{det.size or "?"} {det.score:.2f}',
                    (max(int(x * sx) - 2, 1), max(int(y * sy) - 3, 8)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.32, (0, 0, 255), 1, cv2.LINE_AA)
    return thumb


def _caption(row):
    record = row['record']
    expected = ','.join(f"{o['size'][:2]}{o['species'][:3]}" for o in record['objects']) or 'none'
    problems = []
    for index in row['missed']:
        problems.append(f"miss {record['objects'][index]['size']}/{record['objects'][index]['species']}")
    for pair in row['matched']:
        det = row['detections'][pair['detection']]
        obj = record['objects'][pair['object']]
        if det.species != obj['species']:
            problems.append(f"species {det.species or '?'} != {obj['species']}")
        elif det.size != obj['size']:
            problems.append(f"size {det.size} != {obj['size']}")
    if row['spare']:
        problems.append(f"{len(row['spare'])} false positive(s)")
    return f"{record['image']} [{record['background']} {record['ui_scale']:g}x] exp={expected} | " + \
           ('; '.join(problems) if problems else 'ok')


def failures(rows):
    """Rows that are wrong in any way: a miss, a false positive, a wrong label."""
    out = []
    for row in rows:
        wrong = bool(row['missed'] or row['spare'])
        for pair in row['matched']:
            det = row['detections'][pair['detection']]
            obj = row['record']['objects'][pair['object']]
            wrong = wrong or det.species != obj['species'] or det.size != obj['size']
        if wrong:
            out.append(row)
    return out


def sheet(rows, path, page_images=PAGE_IMAGES):
    """Thumbnail sheets of the given rows, one PNG per page. Returns the paths."""
    paths = []
    for page in range(0, max(len(rows), 1), page_images):
        chunk = rows[page:page + page_images]
        if not chunk:
            break
        cell_w = THUMB[0] + 8
        cell_h = THUMB[1] + 26
        canvas = np.full((cell_h * ((len(chunk) + COLS - 1) // COLS), cell_w * COLS, 3), 32, np.uint8)
        for index, row in enumerate(chunk):
            gx, gy = (index % COLS) * cell_w, (index // COLS) * cell_h
            picture = generate.image(row['record'])
            canvas[gy + 2:gy + 2 + THUMB[1], gx + 4:gx + 4 + THUMB[0]] = _draw(picture, row)
            cv2.putText(canvas, _caption(row)[:92], (gx + 4, gy + THUMB[1] + 18),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.33, (220, 220, 220), 1, cv2.LINE_AA)
        out = Path(f'{path}{"" if page == 0 else f"_{page // page_images + 1}"}.png')
        out.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out), canvas)
        paths.append(out)
    return paths


def evaluate(split='test', settings=None, out_dir=generate.OUT_DIR, write_sheets=True, mode='estimated'):
    """Run the recognizer over one split and write summary.json (+ failure sheets)."""
    settings = dict(recognize.SETTINGS, **(settings or {}))
    rows = [run(record, settings, mode=mode) for record in generate.load(out_dir, split)]
    summary = aggregate(rows, split, mode)
    summary['settings'] = {k: settings[k] for k in
                           ('diff', 'iou', 'margin', 'min_area', 'canvas', 'colours')}
    folder = Path(out_dir) / 'reports'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f'{split}_{mode}.json').write_text(json.dumps(summary, indent=2))
    summary['sheets'] = []
    bad = failures(rows)
    if write_sheets and bad:
        summary['sheets'] = [str(p) for p in sheet(bad, folder / f'failures_{split}_{mode}')]
    return summary


def tune(splits=('val',), diffs=(24, 30, 36, 42), margins=(0.0, 0.04, 0.08, 0.12),
         ious=(0.4, 0.45, 0.5, 0.55), colours=(2, 4, 6), out_dir=generate.OUT_DIR):
    """Sweep the thresholds on the validation set and keep the best combination.

    Detection thresholds are chosen by detection F1 (recall against false
    positives); the confidence margin does not move those, so it is chosen
    afterwards to maximize species accuracy. Nothing is measured on test.
    """
    records = [record for split in splits for record in generate.load(out_dir, split)]
    pictures = [generate.image(record) for record in records]
    cache = {}
    for diff in diffs:
        for colour_count in colours:
            cache[(diff, colour_count)] = [
                recognize.candidates(pic, rec['ui_scale'], diff=diff, colours=colour_count)
                for rec, pic in zip(records, pictures)]
    table = []
    for (diff, colour_count) in cache:
        for iou in ious:
            rows = []
            for record, cands in zip(records, cache[(diff, colour_count)]):
                detections = recognize.decide(cands, record['ui_scale'], iou=iou, margin=0.0)
                matched, missed, spare = match(detections, record['objects'])
                rows.append({'record': record, 'detections': detections, 'matched': matched,
                             'missed': missed, 'spare': spare})
            summary = aggregate(rows, '+'.join(splits))
            precision = summary['matched'] / summary['detections'] if summary['detections'] else 0.0
            recall = summary['recall'] or 0.0
            f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
            table.append({'diff': diff, 'colours': colour_count, 'iou': iou, 'recall': recall,
                          'precision': precision, 'f1': f1,
                          'fp_per_image': summary['false_positives_per_image'], 'rows': rows})
    best = max(table, key=lambda row: row['f1'])
    margins_scored = []
    for margin in margins:
        rows = []
        for record, cands in zip(records, cache[(best['diff'], best['colours'])]):
            detections = recognize.decide(cands, record['ui_scale'], iou=best['iou'], margin=margin)
            matched, missed, spare = match(detections, record['objects'])
            rows.append({'record': record, 'detections': detections, 'matched': matched,
                         'missed': missed, 'spare': spare})
        summary = aggregate(rows, '+'.join(splits))
        margins_scored.append({'margin': margin,
                               'species_accuracy': summary['species_accuracy'] or 0.0,
                               'answered_accuracy': summary['answered_accuracy'] or 0.0,
                               'unknown_share': summary['unknown_share'] or 0.0})
    # A margin never makes accuracy look better: unknown counts as wrong. What it
    # buys is not naming a fish it is unsure about, so the margin is the one that
    # is most accurate *when it answers*, while still answering most fish.
    usable = [m for m in margins_scored if m['unknown_share'] <= 0.25] or margins_scored
    chosen = max(usable, key=lambda m: (m['answered_accuracy'], -m['unknown_share']))
    margin = chosen['margin']
    species_accuracy = chosen['species_accuracy']
    unknown = chosen['unknown_share']
    return {'settings': dict(recognize.SETTINGS, diff=best['diff'], iou=best['iou'],
                             colours=best['colours'], margin=margin),
            'f1': best['f1'], 'recall': best['recall'], 'precision': best['precision'],
            'fp_per_image': best['fp_per_image'], 'species_accuracy': species_accuracy,
            'unknown_share': unknown,
            'table': [{k: v for k, v in row.items() if k != 'rows'} for row in table],
            'margins': margins_scored}
