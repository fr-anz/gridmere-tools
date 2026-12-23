"""Best-effort failure captures independent of the live capture backend."""
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
import re
from threading import Lock

import cv2

from gridmere_fisher.config import EVENTS_DIR


_last_dt = None
_stamp_lock = Lock()


def _stamp():
    global _last_dt
    with _stamp_lock:
        now = datetime.now()
        # Rotation sorts filenames, so even repeated clock readings must advance.
        if _last_dt is not None and now <= _last_dt:
            now = _last_dt + timedelta(microseconds=1)
        _last_dt = now
    return now.strftime('%Y%m%d-%H%M%S.%f')


def _save(frame, folder, stem, keep):
    if keep < 1:
        return None
    try:
        ok, png = cv2.imencode('.png', frame)
        if not ok:
            return None
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f'{stem}.png'
        path.write_bytes(png.tobytes())
        for old in sorted(folder.glob('*.png'))[:-keep]:
            old.unlink(missing_ok=True)
        return path if path.exists() else None
    except (OSError, cv2.error):
        return None


def save_failure_event(frame, kind, events_dir=None, keep=50, tag=''):
    """Save a PNG and rotate only the selected failure directory."""
    if not re.fullmatch(r'[\w-]+', kind) or kind in ('caught', 'item', 'quick_check'):
        return None
    suffix = '_' + re.sub(r'[^\w.-]', '_', tag) if tag else ''
    return _save(frame, Path(events_dir or EVENTS_DIR) / kind,
                 f'{_stamp()}-{kind}{suffix}', keep)


class MinigameRecorder:
    """Count every observation and retain a bounded sample at up to 4 Hz."""

    def __init__(self, max_frames=6):
        self.buffer = deque(maxlen=max_frames)
        self.reset()

    def reset(self):
        self.buffer.clear()
        self.started_at = self.last_at = None
        self.frames = self.missing_fish = self.missing_box = 0
        self.max_progress = self.last_progress = 0.0
        self.last_in_box = False

    def record(self, frame, game, now):
        if self.started_at is None:
            self.started_at = now
        self.last_at = now
        self.frames += 1
        self.missing_fish += game.fish is None
        self.missing_box += game.box is None
        self.last_progress = game.progress
        self.max_progress = max(self.max_progress, game.progress)
        self.last_in_box = game.fish_in_box
        if not self.buffer or now - self.buffer[-1][0] >= 0.25:
            self.buffer.append((now, frame.copy(), dict(
                fish=game.fish, box=game.box, progress=game.progress,
                fish_in_box=game.fish_in_box)))

    def summary(self, now=None):
        end = self.last_at if now is None else now
        duration = end - self.started_at if self.started_at is not None and end is not None else 0
        return (f'duration={duration:.1f}s, max_bar={self.max_progress:.0%}, '
                f'frames={self.frames}, no_fish={self.missing_fish}, no_box={self.missing_box}')

    def dump_lost(self, events_dir=None, keep=60):
        folder = Path(events_dir or EVENTS_DIR) / 'lost'
        stamp = _stamp()
        saved = []
        for i, (_, frame, _) in enumerate(self.buffer, 1):
            path = _save(frame, folder, f'{stamp}-lost_{i:02d}', keep)
            if path:
                saved.append(path)
        return saved[-keep:]
