"""Settings, file locations and all-time stats.

Pure standard library, so both the GTK window (system Python) and the macro
process (the Python with OpenCV) can import it.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from gridmere_fisher.brain import DEFAULT_CFG

IS_WINDOWS = sys.platform == 'win32'
HERE = Path(__file__).resolve().parents[1]


def is_frozen():
    """True when running as a packaged executable (Nuitka or PyInstaller)."""
    return bool(getattr(sys, 'frozen', False) or '__compiled__' in globals())


def resource_dir():
    """Root of the source tree or extracted application bundle."""
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        return Path(meipass)
    return HERE


def assets_dir():
    return resource_dir() / 'assets'


def runner_command():
    """Command list to launch the background macro runner from source or .exe."""
    if is_frozen():
        return [sys.executable, '--runner']
    python = os.environ.get('GMF_BOT_PYTHON') or sys.executable
    return [python, '-u', '-m', 'gridmere_fisher.runner']


def app_dir(platform=None, env=None, home=None):
    platform = sys.platform if platform is None else platform
    env = os.environ if env is None else env
    home = Path.home() if home is None else Path(home)
    if platform == 'win32':
        base = Path(env['APPDATA']) if env.get('APPDATA') else home / 'AppData' / 'Roaming'
    else:
        base = Path(env['XDG_CONFIG_HOME']) if env.get('XDG_CONFIG_HOME') else home / '.config'
    return base / 'GridmereFisher'


APP_DIR = app_dir()
CONFIG_FILE = APP_DIR / 'config.json'
LOG_FILE = APP_DIR / 'fisher.log'
CONTROL_SOCKET = APP_DIR / 'control.sock'
CONTROL_PORT_FILE = APP_DIR / 'control.port'
STATS_FILE = APP_DIR / 'stats.json'
EVENTS_DIR = APP_DIR / 'events'
CAPTURE_FILE = APP_DIR / 'capture.png'

APP_DEFAULTS = dict(DEFAULT_CFG, game_output=None, input='windows' if IS_WINDOWS else 'wayland',
                    x_display=':5', main_output='DP-1',
                    webhook_url='', alert_sound=False,
                    max_no_bite_timeouts=0, max_session_minutes=0,
                    max_session_catches=0, max_session_coins=0,
                    break_every_minutes=0, break_duration_minutes=0)


def subprocess_kwargs():
    """Extra subprocess.run/Popen kwargs to prevent console popups on Windows."""
    if IS_WINDOWS:
        return {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)}
    return {}


def find_tesseract(platform=None, env=None):
    """Locate the tesseract executable on PATH or common Windows install folders."""
    platform = sys.platform if platform is None else platform
    env = os.environ if env is None else env
    override = env.get('TESSERACT_CMD')
    if override and Path(override).is_file():
        return override
    found = shutil.which('tesseract')
    if found:
        return found
    if platform == 'win32':
        candidates = [
            resource_dir() / 'tesseract' / 'tesseract.exe',
            Path(sys.executable).resolve().parents[1] / 'tesseract' / 'tesseract.exe',
            HERE / 'tesseract' / 'tesseract.exe',
            Path(env.get('ProgramFiles', r'C:\Program Files')) / 'Tesseract-OCR' / 'tesseract.exe',
            Path(env.get('ProgramFiles(x86)', r'C:\Program Files (x86)')) / 'Tesseract-OCR' / 'tesseract.exe',
        ]
        if env.get('LOCALAPPDATA'):
            candidates.append(Path(env['LOCALAPPDATA']) / 'Programs' / 'Tesseract-OCR' / 'tesseract.exe')
        for path in candidates:
            if path.is_file():
                return str(path)
    return None

# (key, label, kind, min, max, step)   kind: text | optional_text | bool | float | range
SETTINGS = [
    ('left_key', 'Move left key', 'text', 0, 0, 0),
    ('right_key', 'Move right key', 'text', 0, 0, 0),
    ('catch_key', 'Hook / reel key', 'text', 0, 0, 0),
    ('deadband', 'Steering dead zone (px)', 'float', 0, 80, 1),
    ('lead', 'Aim ahead of the fish (s)', 'float', 0, 0.5, 0.01),
    ('catch_at', 'Reel in when the bar reaches', 'float', 0.5, 1.0, 0.01),
    ('cast_settle', 'Ignore bites right after casting (s)', 'float', 0, 10, 0.1),
    ('bite_timeout', 'Recast if no bite within (s)', 'float', 5, 600, 5),
    ('result_timeout', 'Wait for the catch dialog (s)', 'float', 1, 20, 0.5),
    ('resume_after', 'Resume after a Quick check (s)', 'float', 0, 30, 0.5),
    ('solve_checks', 'Solve Quick checks automatically', 'bool', 0, 0, 0),
    ('solve_delay', 'Delay before answering a check', 'range', 0, 10, 0),
    ('type_gap', 'Between typed digits', 'range', 0, 5, 0),
    ('hook_delay', 'Reaction to a bite', 'range', 0, 2, 0),
    ('reel_delay', 'Delay before reeling in', 'range', 0, 2, 0),
    ('dialog_delay', 'Delay before Keep / Sell / Nice', 'range', 0, 10, 0),
    ('recast_delay', 'Delay before casting again', 'range', 0, 30, 0),
    ('steer_lag', 'Steering reaction time', 'range', 0, 0.5, 0),
    ('key_hold', 'Key and click hold time', 'range', 0.02, 0.5, 0),
    ('cast_jitter', 'Cast spot randomness (px)', 'float', 0, 60, 1),
    ('alert_sound', 'Play alert sound on pause / stop', 'bool', 0, 0, 0),
    ('webhook_url', 'Webhook URL (Discord / ntfy / HTTP)', 'optional_text', 0, 0, 0),
    ('max_no_bite_timeouts', 'Stop after consecutive no-bite timeouts (0 = off)', 'float', 0, 100, 1),
    ('max_session_minutes', 'Stop after active minutes (0 = off)', 'float', 0, 1440, 10),
    ('max_session_catches', 'Stop after catches (0 = off)', 'float', 0, 100000, 50),
    ('max_session_coins', 'Stop after blue coins earned (0 = off)', 'float', 0, 10000000, 1000),
    ('break_every_minutes', 'Auto-break every N active minutes (0 = off)', 'float', 0, 480, 5),
    ('break_duration_minutes', 'Auto-break duration (min)', 'float', 0, 120, 1),
]


def load_cfg():
    cfg = dict(APP_DEFAULTS)
    try:
        cfg.update(json.loads(CONFIG_FILE.read_text(encoding='utf-8')))
    except (OSError, ValueError):
        pass
    if cfg.get('cfg_version', 1) < 2:
        # One-time upgrade: catch dialogs can take longer than the old 4 s to show.
        cfg['result_timeout'] = max(cfg.get('result_timeout', 8.0), 8.0)
        cfg.pop('after_dialog', None)
        cfg['cfg_version'] = 2
    return cfg


def save_cfg(cfg):
    APP_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding='utf-8')


def parse_range(text, lo, hi):
    """'0.2-0.5' -> [0.2, 0.5]; raises ValueError with a readable message."""
    try:
        low, high = (float(v) for v in text.replace(' ', '').split('-'))
    except ValueError:
        raise ValueError('use min-max, e.g. 0.2-0.5') from None
    if not lo <= low <= high <= hi:
        raise ValueError(f'need {lo} ≤ min ≤ max ≤ {hi}')
    return [low, high]


def format_range(value):
    return f'{value[0]:g}-{value[1]:g}'


class Lifetime:
    """All-time totals in stats.json, folded together with the running session."""

    KEYS = ('fish', 'items', 'lost', 'sold', 'kept', 'blue_earned', 'seconds')

    def __init__(self, path=STATS_FILE):
        self.path = path
        self.totals = dict.fromkeys(self.KEYS, 0)
        try:
            self.totals.update({k: v for k, v in json.loads(path.read_text(encoding='utf-8')).items() if k in self.KEYS})
        except (OSError, ValueError):
            pass
        self.base = dict(self.totals)

    def update(self, snap):
        session = {'fish': snap['fish'], 'items': snap['items'], 'lost': snap['lost'],
                   'sold': snap['sold'], 'kept': snap['kept'],
                   'blue_earned': max(snap.get('blue_earned') or 0, 0), 'seconds': int(snap['elapsed'])}
        self.totals = {k: self.base[k] + session[k] for k in self.KEYS}

    def commit(self):
        self.base = dict(self.totals)
        try:
            APP_DIR.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.totals, indent=2), encoding='utf-8')
        except OSError:
            pass
