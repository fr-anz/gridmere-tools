"""Command line for the benchmark.

    python -m bench generate                     # train/val/test + a JPEG copy of test
    python -m bench tune --write                 # thresholds chosen on val
    python -m bench evaluate --split test        # the four numbers + failure sheets
    python -m bench visual --image shot.png      # detections on an unlabelled frame
"""
import argparse
import json
from pathlib import Path

import cv2

from . import evaluate, generate, recognize

JPEG_SPLIT = 'test_jpeg'
JPEG_QUALITY = 75


def _fmt(value, digits=3):
    return '   -' if value is None else f'{value:.{digits}f}'


def _print_summary(summary):
    print(f"{summary['split']}: {summary['images']} images, {summary['labels']} labelled fish, "
          f"{summary['detections']} detections")
    print(f"  recall                 {_fmt(summary['recall'])}")
    print(f"  false positives/image  {_fmt(summary['false_positives_per_image'], 2)}")
    print(f"  species accuracy       {_fmt(summary['species_accuracy'])}")
    print(f"  size accuracy          {_fmt(summary['size_accuracy'])}")
    print(f"  unknown (of matched)   {_fmt(summary['unknown_share'])}")
    for title, key in (('by chart size', 'by_size'), ('by ui scale', 'by_ui_scale'),
                       ('by background', 'by_background_kind')):
        print(f'  {title}:')
        for name, block in summary[key].items():
            if not block['labels'] and not block['detections']:
                continue
            print(f"    {name:<18} recall {_fmt(block['recall'])}  fp/img "
                  f"{_fmt(block.get('false_positives_per_image'), 2)}  species "
                  f"{_fmt(block['species_accuracy'])}  size {_fmt(block['size_accuracy'])}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m bench', description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)

    gen = sub.add_parser('generate', help='write labelled images')
    gen.add_argument('--split', default='all',
                     help='train, val, test, test_jpeg, a JPEG copy of test, or all')
    gen.add_argument('--count', type=int, default=None, help='images per split')
    gen.add_argument('--jpeg-quality', type=int, default=None)
    gen.add_argument('--seed', type=int, default=None)

    ev = sub.add_parser('evaluate', help='measure the baseline on one split')
    ev.add_argument('--split', default='test')
    ev.add_argument('--settings', default=None, help='JSON from `tune --write`')
    ev.add_argument('--no-sheets', action='store_true')

    tune = sub.add_parser('tune', help='choose thresholds on the validation set')
    tune.add_argument('--write', action='store_true', help='save the result as out/settings.json')

    vis = sub.add_parser('visual', help='detections on an unlabelled image')
    vis.add_argument('--image', action='append', default=None)
    vis.add_argument('--ui-scale', type=float, default=1.0)
    vis.add_argument('--settings', default=None)

    args = parser.parse_args(argv)
    out = generate.OUT_DIR

    if args.command == 'generate':
        wanted = ['train', 'val', 'test'] if args.split == 'all' else [args.split]
        for split in wanted:
            count = args.count or generate.DEFAULTS.get(split, generate.DEFAULTS['test'])
            records = generate.write_split(split, count, seed=args.seed,
                                           jpeg_quality=args.jpeg_quality)
            print(f'{split}: {len(records)} images, '
                  f'{sum(len(r["objects"]) for r in records)} labelled fish -> {Path(out) / split}')
        if args.split == 'all':
            records = generate.write_split(JPEG_SPLIT, generate.DEFAULTS['test'], jpeg_quality=JPEG_QUALITY)
            print(f'{JPEG_SPLIT}: {len(records)} images (JPEG q{JPEG_QUALITY}) -> {Path(out) / JPEG_SPLIT}')

    elif args.command == 'tune':
        result = evaluate.tune()
        print(f"{'diff':>5} {'cols':>5} {'iou':>5} {'recall':>7} {'prec':>6} {'f1':>6} {'fp/img':>7}")
        for row in sorted(result['table'], key=lambda r: -r['f1'])[:8]:
            print(f"{row['diff']:>5} {row['colours']:>5} {row['iou']:>5.2f} {row['recall']:>7.3f} "
                  f"{row['precision']:>6.3f} {row['f1']:>6.3f} {_fmt(row['fp_per_image'], 2):>7}")
        print('\nconfidence margin on val:')
        for row in result['margins']:
            print(f"  {row['margin']:.2f}  species {row['species_accuracy']:.3f}  "
                  f"answered {row['answered_accuracy']:.3f}  unknown {row['unknown_share']:.3f}")
        print(f"\nchosen: {json.dumps({k: result['settings'][k] for k in ('diff', 'colours', 'iou', 'margin')})}")
        if args.write:
            path = Path(out) / 'settings.json'
            path.write_text(json.dumps(result['settings'], indent=2))
            print(f'saved {path}')

    elif args.command == 'evaluate':
        settings = {}
        if args.settings:
            settings = json.loads(Path(args.settings).read_text())
        summary = evaluate.evaluate(args.split, settings, write_sheets=not args.no_sheets)
        _print_summary(summary)
        for path in summary['sheets']:
            print(f'failure sheet: {path}')

    elif args.command == 'visual':
        settings = json.loads(Path(args.settings).read_text()) if args.settings else {}
        images = args.image or [str(Path(__file__).resolve().parents[1] / 'tests' / 'fixtures' / n)
                                for n in ('quick_check.jpg', 'idle.jpg')]
        for name in images:
            picture = cv2.imread(str(name))
            if picture is None:
                raise SystemExit(f'cannot read {name}')
            detections = recognize.detect(picture, args.ui_scale, **settings)
            overlay = picture.copy()
            for det in detections:
                x, y, w, h = det.bbox
                cv2.rectangle(overlay, (x, y), (x + w, y + h), (0, 0, 255), 2)
                cv2.putText(overlay, f'{det.species or "?"}/{det.size or "?"} {det.score:.2f}',
                            (x, max(y - 5, 10)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 255), 1, cv2.LINE_AA)
            target = Path(out) / f'visual_{Path(name).stem}.png'
            target.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(target), overlay)
            print(f'{name}: {len(detections)} detection(s) -> {target}')
            for det in detections:
                print(f"  {det.bbox} {det.species or 'unknown'} {det.size or '-'} "
                      f"score {det.score:.2f} margin {det.margin:.2f}")


if __name__ == '__main__':
    main()
