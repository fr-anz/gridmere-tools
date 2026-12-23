#!/usr/bin/env python3
"""Replay saved Quick Checks offline without executing solver actions."""
import argparse
import json
from pathlib import Path
import sys

import cv2
import numpy as np

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gridmere_fisher import config
from gridmere_fisher import solver
from gridmere_fisher import vision


def evaluate_paths(paths):
    """Return one classification and compact solver result per image."""
    rows = []
    for source in paths:
        source = Path(source)
        for path in sorted(source.iterdir()) if source.is_dir() else [source]:
            if not path.is_file() or path.suffix.lower() not in ('.jpg', '.png', '.webp'):
                continue
            try:
                frame = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
            except (OSError, cv2.error):
                frame = None
            state, data = vision.analyse(frame) if frame is not None else ('unreadable', None)
            plan = solver.solve(frame, state, data) if state == 'quick_check' else None
            result = None
            if plan:
                result = {k: plan[k] for k in ('kind', 'text', 'point', 'part', 'fish') if k in plan}
                if 'point' in result:
                    result['point'] = list(map(int, result['point']))
            rows.append(dict(path=str(path), state=state, result=result))
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', nargs='*', type=Path)
    parser.add_argument('--failures-only', action='store_true', help='Show only unsolved Quick Checks')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--strict', action='store_true')
    args = parser.parse_args(argv)
    rows = evaluate_paths(args.paths or [config.EVENTS_DIR / name
                                         for name in ('quick_check', 'failed_check')])
    failures = [r for r in rows if r['state'] == 'quick_check' and not r['result']]
    solved = sum(r['result'] is not None for r in rows)
    summary = dict(total=len(rows), solved=solved, unsolved=len(failures),
                   non_quick_check=len(rows) - solved - len(failures))
    shown = failures if args.failures_only else rows
    if args.json:
        print(json.dumps(dict(results=shown, summary=summary)))
    else:
        for row in shown:
            detail = ' '.join(f'{k}={v}' for k, v in (row['result'] or {}).items())
            if not detail and row['state'] == 'quick_check':
                detail = 'UNSOLVED'
            print(f"{row['path']} {row['state']} {detail}".rstrip())
        print(' '.join(f'{k}={v}' for k, v in summary.items()))
    return int(args.strict and bool(failures))


if __name__ == '__main__':
    sys.exit(main())
