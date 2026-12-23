"""Optional webhook and sound notifications and active-time session limits."""
import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from urllib.parse import urlsplit


def format_webhook_request(url, title, message, level='warning', *, webhook_kind=None):
    """Build a POST request. ntfy:// is shorthand for ntfy over HTTPS."""
    url = url.strip()
    if url.lower().startswith('ntfy://'):
        url = 'https://' + url[7:]
        webhook_kind = 'ntfy'
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        raise ValueError('Expected an HTTP or HTTPS webhook URL')
    host = parts.hostname.lower()
    if webhook_kind == 'ntfy' or host == 'ntfy.sh' or '/ntfy/' in parts.path:
        headers = {'Title': title, 'Content-Type': 'text/plain; charset=utf-8'}
        if level in ('warning', 'error', 'urgent'):
            headers['Priority'] = 'high'
        return urllib.request.Request(url, message.encode(), headers)
    if host in ('discord.com', 'discordapp.com') and parts.path.startswith('/api/webhooks/'):
        payload = {'content': f'**{title}**\n{message}'}
    else:
        payload = {'title': title, 'message': message, 'level': level}
    return urllib.request.Request(url, json.dumps(payload).encode(),
                                  {'Content-Type': 'application/json'})


def send_webhook(url, title, message, level='warning', timeout=8.0, *, webhook_kind=None):
    """Return delivery status without exposing webhook secrets in error logs."""
    try:
        request = format_webhook_request(url, title, message, level, webhook_kind=webhook_kind)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= response.status < 300, f'HTTP {response.status}'
    except urllib.error.HTTPError as exc:
        exc.close()
        return False, f'HTTP {exc.code}'
    except (ValueError, TypeError, AttributeError):
        return False, 'Invalid webhook URL or headers'
    except Exception as exc:
        return False, type(exc).__name__


def notify_webhook_async(url, title, message, level='warning', log=None, *, webhook_kind=None):
    if not url or not url.strip():
        return

    def deliver():
        ok, detail = send_webhook(url, title, message, level, webhook_kind=webhook_kind)
        if not ok and log:
            log(f'Warning: webhook delivery failed ({detail}).')

    threading.Thread(target=deliver, daemon=True).start()


def _play_sound():
    try:
        if sys.platform == 'win32':
            import winsound
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            return
        if sys.platform.startswith('linux'):
            sounds = Path('/usr/share/sounds/freedesktop/stereo')
            for player in ('paplay', 'pw-play', 'canberra-gtk-play', 'aplay'):
                if not shutil.which(player):
                    continue
                for name in ('dialog-warning.oga', 'bell.oga', 'alarm-clock-elapsed.oga', 'bell.wav'):
                    path = sounds / name
                    if not path.is_file() or (player == 'aplay' and path.suffix != '.wav'):
                        continue
                    args = ['-f', str(path)] if player == 'canberra-gtk-play' else [str(path)]
                    try:
                        result = subprocess.run([player, *args], timeout=5,
                                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        if result.returncode == 0:
                            return
                    except (OSError, subprocess.TimeoutExpired):
                        break
    except Exception:
        pass
    try:
        sys.stderr.write('\a')
        sys.stderr.flush()
    except Exception:
        pass


def play_alert_sound():
    """Best-effort alert without waiting for a sound server."""
    try:
        threading.Thread(target=_play_sound, daemon=True).start()
    except Exception:
        pass


class SafetyWatchdog:
    """Track one session. The caller supplies active time excluding pauses."""

    def __init__(self, cfg, rng=None):
        self.rng = rng if rng is not None else random
        self.max_no_bites = int(cfg.get('max_no_bite_timeouts', 0))
        self.max_minutes = float(cfg.get('max_session_minutes', 0))
        self.max_catches = int(cfg.get('max_session_catches', 0))
        self.max_coins = int(cfg.get('max_session_coins', 0))
        self.interval = float(cfg.get('break_every_minutes', 0))
        self.duration = float(cfg.get('break_duration_minutes', 0))
        self.break_until = None
        self.next_break_at = None
        if self.interval > 0 and self.duration > 0:
            self._schedule(0)

    def _schedule(self, active_seconds):
        self.next_break_at = active_seconds + self.interval * 60 * self.rng.uniform(.8, 1.2)

    @property
    def on_break(self):
        return self.break_until is not None

    def check_stop(self, active_seconds, catches, blue_earned, consecutive_no_bites):
        if 0 < self.max_no_bites <= consecutive_no_bites:
            return f'{consecutive_no_bites} consecutive no-bite timeouts.'
        if 0 < self.max_minutes * 60 <= active_seconds:
            return f'Session time limit reached ({self.max_minutes:g} min).'
        if 0 < self.max_catches <= catches:
            return f'Session catch limit reached ({catches} catches).'
        if 0 < self.max_coins <= blue_earned:
            return f'Session coin limit reached ({blue_earned} blue coins).'
        return None

    def check_break(self, active_seconds, wall_now):
        if self.on_break:
            if wall_now >= self.break_until:
                self.break_until = None
                self._schedule(active_seconds)
                return 'resume', 'Auto-break finished - resuming.'
        elif self.next_break_at is not None and active_seconds >= self.next_break_at:
            dur = self.duration * self.rng.uniform(.8, 1.2)
            self.break_until = wall_now + dur * 60
            return 'pause', f'Taking a {dur:.1f} min break.'
        return None
