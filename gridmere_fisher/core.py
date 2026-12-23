"""Macro core: screen capture, game input and the fishing loop (needs OpenCV).

Used by gridmere_fisher/runner.py, the background process the GTK window talks to.
"""
import random
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np

from gridmere_fisher import alerts
from gridmere_fisher import diagnostics
from gridmere_fisher import stats as game_stats
from gridmere_fisher import vision
from gridmere_fisher.brain import Brain
from gridmere_fisher.config import EVENTS_DIR, IS_WINDOWS

EVENT_STATES = ('caught', 'item', 'quick_check')
QUICK_CHECK_CAPTURE_DELAY = 1.5


def save_image(path, frame, params=None):
    """Write an image via imencode so Windows paths with non-ASCII characters work."""
    target = Path(path)
    ext = target.suffix or '.png'
    ok, buf = cv2.imencode(ext, frame, params or [])
    if not ok:
        return False
    target.write_bytes(buf.tobytes())
    return True


def notify(message, urgent=False):
    if IS_WINDOWS:
        from gridmere_fisher.platform import win32
        win32.notify(message, urgent=urgent)
        return
    try:
        subprocess.Popen(['notify-send', '-a', 'Gridmere Fisher', '-u', 'critical' if urgent else 'normal',
                          'Gridmere Fisher', message],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def keep_awake():
    """Hold an idle/sleep inhibitor for as long as the returned process lives."""
    if IS_WINDOWS:
        from gridmere_fisher.platform import win32
        return win32.Win32KeepAwake()
    try:
        return subprocess.Popen(['systemd-inhibit', '--what=idle:sleep', '--who=Gridmere Fisher',
                                 '--why=Fishing', 'sleep', 'infinity'],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None


def group_events():
    """Move older flat captures into their event folders without overwriting."""
    for path in EVENTS_DIR.glob('*.jpg'):
        state = path.stem.rsplit('-', 1)[-1]
        if state not in EVENT_STATES:
            continue
        folder = EVENTS_DIR / state
        try:
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / path.name
            if target.exists():
                stamp = path.stem.rsplit('-', 1)[0]
                target = folder / f'{stamp}.{uuid4().hex}-{state}.jpg'
            path.rename(target)
        except OSError:
            continue


def save_event(frame, state, keep=40, keep_checks=60):
    """Save a settled dialog and retain the newest results and Quick Checks."""
    try:
        folder = EVENTS_DIR / state
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S.%f')
        quality = 85 if state == 'quick_check' else 95
        if save_image(folder / f'{stamp}-{state}.jpg', frame,
                      [cv2.IMWRITE_JPEG_QUALITY, quality]):
            if state == 'quick_check':
                captures, limit = sorted(folder.glob('*.jpg')), keep_checks
            else:
                captures = sorted(
                    (path for result in ('caught', 'item')
                     for path in (EVENTS_DIR / result).glob('*.jpg')),
                    key=lambda path: path.name,
                )
                limit = keep
            for old in captures[:max(0, len(captures) - limit)]:
                old.unlink(missing_ok=True)
    except OSError:
        pass


def open_capture():
    from gridmere_fisher.platform.wayland import WaylandCapture
    return WaylandCapture()


def game_monitor(capture, output):
    monitors = capture.monitors[1:]
    for monitor in monitors:
        if monitor['name'] == output:
            return monitor
    if len(monitors) == 1:
        return monitors[0]
    raise RuntimeError(f'Game output {output!r} not found among {[m["name"] for m in monitors]}')


def grab(capture, monitor):
    return np.ascontiguousarray(np.asarray(capture.grab(monitor))[:, :, :3])


class GameIO:
    """Keyboard and pointer input for the game.

    'windows' sends Win32 SendInput events to the focused Gridmere window.
    'x11' sends XTEST events on the game's X display, which reach it without niri
    focus. 'wayland' uses virtual keyboard/pointer and needs the game focused.
    """

    def __init__(self, cfg, output, log, hwnd=None):
        self.cfg, self.output, self.log = cfg, output, log
        self.mode = 'windows' if IS_WINDOWS else cfg.get('input', 'wayland')
        if self.mode == 'windows':
            from gridmere_fisher.platform import win32
            if hwnd is None:
                game = win32.find_game(log)
                if game is None:
                    raise RuntimeError('Gridmere window not found. Start the game first.')
                hwnd = game['hwnd']
            self.hwnd = hwnd
            self.io = win32.Win32IO(log, hwnd)
        elif self.mode == 'x11':
            from gridmere_fisher.platform.x11 import X11IO, game_geometry
            display = cfg.get('x_display', ':5')
            window_id, *self.window = game_geometry(display)
            self.io = X11IO(log, window_id, display)
        else:
            from gridmere_fisher.platform.wayland import WaylandIO
            self.io = WaylandIO(log)

    def _hold(self):
        lo, hi = self.cfg.get('key_hold', [0.06, 0.14])
        return random.uniform(lo, hi)

    def key_down(self, key):
        self.io.key_down(key)

    def key_up(self, key):
        self.io.key_up(key)

    def tap(self, key, seconds=None):
        self.io.tap(key, seconds if seconds is not None else self._hold())

    def click_at(self, x, y):
        if self.mode == 'windows':
            self.io.move_to(x, y)
        elif self.mode == 'x11':
            wx, wy, _, _ = self.window
            self.io.move_to(wx + x, wy + y)  # the game fills its monitor, so capture px = window px
        else:
            from gridmere_fisher.platform import niri
            self.io.move_to(*niri.pointer_target(self.output, x, y))
        time.sleep(random.uniform(0.08, 0.22))  # hover briefly before pressing, like a hand would
        self.io.click(self._hold())
        self._park()

    def _park(self):
        """Move the pointer off the play area so it never hovers a dialog button
        (a hovered button changes colour and stops being recognised)."""
        x, y = self.cfg.get('park_point', [12, 600])
        time.sleep(random.uniform(0.05, 0.15))
        if self.mode == 'windows':
            self.io.move_to(x, y)
        elif self.mode == 'x11':
            wx, wy, _, _ = self.window
            self.io.move_to(wx + x, wy + y)
        else:
            from gridmere_fisher.platform import niri
            self.io.move_to(*niri.pointer_target(self.output, x, y))

    def notify(self, message):
        notify(message, urgent=True)

    def present(self):
        """Bring the game to the main monitor for a Quick check; capture follows it."""
        if self.mode == 'windows':
            from gridmere_fisher.platform import win32
            self.saved = win32.bring_game_to(self.log)
            if self.saved:
                self.log('Game focused - answer the Quick check there.')
            return
        main = self.cfg.get('main_output', 'DP-1')
        from gridmere_fisher.platform import niri
        self.saved = niri.bring_game_to(main, self.log)
        if self.saved:
            self.home_output, self.output = self.output, main
            verb = 'moved to' if self.saved.get('moved', True) else 'focused on'
            self.log(f'Game {verb} {main} - answer the Quick check there.')

    def restore(self):
        saved, self.saved = getattr(self, 'saved', None), None
        if not saved:
            return
        if self.mode == 'windows':
            from gridmere_fisher.platform import win32
            win32.send_game_back(saved, self.log)
            time.sleep(0.2)
            return
        from gridmere_fisher.platform import niri
        niri.send_game_back(saved, self.log)
        self.output = self.home_output
        time.sleep(0.4)  # let niri settle before the capture switches back

    def release(self):
        self.io.close()  # releases every held key and button


def locate_game(cfg, log):
    """Find the game's output; focus it only when input needs focus."""
    if IS_WINDOWS:
        from gridmere_fisher.platform import win32
        game = win32.focus_game(log)
        if not game:
            raise RuntimeError('Could not find the Gridmere window. Start the game first.')
        return game['output']
    from gridmere_fisher.platform import niri
    niri.NESTED_DISPLAY = cfg.get('x_display', ':5')
    if cfg.get('input', 'wayland') == 'wayland':
        game = niri.focus_game(log)
        output = (game or {}).get('output') or cfg.get('game_output')
        if not output:
            raise RuntimeError('Could not determine which monitor shows Gridmere.')
        return output
    game = niri.find_game()
    return (game or {}).get('output') or cfg.get('game_output') or cfg.get('x_display', ':5')


class Bot(threading.Thread):
    def __init__(self, cfg, log, status, report=None):
        super().__init__(daemon=True)
        self.cfg, self.log, self.status = cfg, log, status
        self.report = report or (lambda kind, value: None)
        self.halt = threading.Event()
        self.pause_requested = threading.Event()

    def stop(self):
        self.halt.set()

    def set_paused(self, paused):
        if paused:
            self.pause_requested.set()
        else:
            self.pause_requested.clear()

    def run(self):
        inhibitor = keep_awake()
        capture = io = brain = session = None
        try:
            win_mode = IS_WINDOWS
            x11_mode = (not win_mode) and self.cfg.get('input', 'wayland') == 'x11'
            hwnd = None
            if win_mode:
                from gridmere_fisher.platform import win32
                game = win32.focus_game(self.log)
                if not game:
                    raise RuntimeError('Could not find the Gridmere window. Start the game first.')
                output, hwnd = game['output'], game['hwnd']
                mode = 'focused (Win32)'
            else:
                output = locate_game(self.cfg, self.log)
                mode = 'background (X11)' if x11_mode else 'focused (Wayland)'
            self.log(f'Game on {output}, {mode} input. Starting in 1 second...')
            if self.halt.wait(1.0):
                return
            io = GameIO(self.cfg, output, self.log, hwnd=hwnd)
            monitor = None
            if win_mode:
                from gridmere_fisher.platform import win32
                capture = win32.Win32Capture(hwnd)
            elif x11_mode:
                from gridmere_fisher.platform.x11 import X11Capture
                capture = X11Capture(self.cfg.get('x_display', ':5'), io.window)
            else:
                capture = open_capture()
                monitor = game_monitor(capture, output)
            brain = Brain(self.cfg, io)
            session = game_stats.Session()
            recorder = diagnostics.MinigameRecorder()
            watchdog = alerts.SafetyWatchdog(self.cfg)
            frames, last_report = 0, session.started
            last_output_check = session.started
            last_modal_check = session.started
            modal_since = None
            modal_alerted = False
            last_event = None
            event_at, event_kept = 0.0, True
            result_kept = False

            def alert(title, message, level='warning', desktop=True):
                if desktop:
                    notify(message, urgent=(level != 'info'))
                alerts.notify_webhook_async(
                    self.cfg.get('webhook_url', ''), title, message, level=level, log=self.log
                )
                if self.cfg.get('alert_sound'):
                    alerts.play_alert_sound()

            while not self.halt.is_set():
                if self.pause_requested.is_set():
                    if session.paused_at is None:
                        now = time.monotonic()
                        brain.release_all()
                        session.set_paused(True, now)
                        self.log('Session paused.')
                        self.report('stats', session.snapshot(brain, now))
                    self.halt.wait(0.05)
                    continue
                if watchdog.on_break:
                    now = time.monotonic()
                    brk = watchdog.check_break(session.active_time(now) - session.started, now)
                    if brk and brk[0] == 'resume':
                        session.set_paused(False, now)
                        brain.resume('idle', session.active_time(now))
                        session.refresh_wallet(now)
                        frames, last_report = 0, now
                        self.log(brk[1])
                        self.report('stats', session.snapshot(brain, now))
                    else:
                        self.halt.wait(0.2)
                        continue
                if win_mode or x11_mode:
                    frame = capture.grab()
                else:
                    if not getattr(io, 'saved', None) and time.monotonic() - last_output_check >= 1.0:
                        last_output_check = time.monotonic()
                        from gridmere_fisher.platform import niri
                        moved = niri.find_game()
                        if moved and moved.get('output') and moved['output'] != io.output:
                            io.output = moved['output']
                            self.log(f'Game moved to {io.output} - following it.')
                    if io.output != monitor['name']:  # the game moved monitor (manually or for a Quick check)
                        monitor = game_monitor(capture, io.output)
                    frame = grab(capture, monitor)
                state, data = vision.analyse(frame)
                now = time.monotonic()
                if self.halt.is_set() or self.pause_requested.is_set():
                    continue
                if session.paused_at is not None:
                    session.set_paused(False, now)
                    brain.resume(state, session.active_time(now))
                    session.refresh_wallet(now)
                    modal_since, modal_alerted = None, False
                    frames, last_report = 0, now
                    self.log('Session resumed.')
                    self.report('stats', session.snapshot(brain, now))
                if state != last_event:
                    last_event, event_at, event_kept = state, now, False
                if state == 'quick_check' and not event_kept and now - event_at >= QUICK_CHECK_CAPTURE_DELAY:
                    save_event(frame, state)
                    event_kept = True
                if state == 'idle' and brain.mode not in ('bite', 'minigame'):
                    session.read_coins(frame, now)
                waiting_for_balance = (not brain.started and state == 'idle' and session.ocr
                                       and session.coins['blue'].first is None
                                       and session.active_time(now) - session.started < 1.5)
                if (not waiting_for_balance and not self.halt.is_set()
                        and not self.pause_requested.is_set()):
                    if brain.mode != 'dialog':
                        result_kept = False
                    collections = brain.sold + brain.kept + brain.items
                    prev_mode = brain.mode
                    prev_done = brain.done
                    prev_losses = brain.losses
                    prev_checks_failed = brain.checks_failed
                    if state == 'minigame':
                        if prev_mode != 'minigame':
                            recorder.reset()
                        recorder.record(frame, data, now)
                    brain.update(state, data, session.active_time(now), frame)
                    if brain.losses > prev_losses:
                        self.log(f'Minigame summary: {recorder.summary()}')
                        recorder.dump_lost()
                        recorder.reset()
                    elif state in ('caught', 'item') and recorder.frames:
                        recorder.reset()
                    if prev_mode == 'bite' and prev_done and brain.mode == 'cast' and state != 'minigame':
                        diagnostics.save_failure_event(frame, 'missed_bite')
                    if brain.checks_failed > prev_checks_failed:
                        diagnostics.save_failure_event(frame, 'failed_check')
                        alert('Gridmere Quick check', 'Quick check needs manual answer.',
                              level='urgent', desktop=False)
                    # Use the same position check as collection. This is still
                    # the frame from before the click, even with zero delay.
                    if (state in ('caught', 'item') and brain.mode == 'dialog'
                            and brain.click_due is not None and not result_kept):
                        save_event(frame, state)
                        result_kept = True
                    if brain.sold + brain.kept + brain.items != collections:
                        session.refresh_wallet(now)
                    # Periodically check for unexpected blocking dialogs while idle.
                    if state == 'idle' and brain.mode in ('cast', 'wait'):
                        if now - last_modal_check >= 1.0:
                            last_modal_check = now
                            if vision.blocking_modal(frame) is not None:
                                if modal_since is None:
                                    modal_since = now
                                elif now - modal_since >= 3.0 and not modal_alerted:
                                    modal_alerted = True
                                    diagnostics.save_failure_event(frame, 'blocking_modal')
                                    self.log('Unexpected dialog on screen - pausing session.')
                                    alert('Gridmere Fisher paused',
                                          'Unexpected dialog detected on screen.', level='warning')
                                    self.pause_requested.set()
                                    continue
                            else:
                                modal_since, modal_alerted = None, False
                    else:
                        modal_since, modal_alerted = None, False
                    # Check watchdog limits and scheduled breaks between catches.
                    active_secs = session.active_time(now) - session.started
                    stop_reason = watchdog.check_stop(
                        active_secs,
                        brain.catches + brain.items,
                        max(session.coins['blue'].earned or 0, 0),
                        brain.consecutive_no_bites,
                    )
                    if stop_reason and brain.mode not in ('minigame', 'bite', 'result', 'dialog', 'solving'):
                        self.log(f'Stopping: {stop_reason}')
                        alert('Gridmere Fisher stopped', stop_reason, level='warning')
                        break
                    if brain.mode in ('cast', 'wait'):
                        brk = watchdog.check_break(active_secs, now)
                        if brk and brk[0] == 'pause':
                            brain.release_all()
                            session.set_paused(True, now)
                            self.log(brk[1])
                            self.report('stats', session.snapshot(brain, now))
                            continue
                frames += 1
                if now - last_report >= 0.5:
                    snap = session.snapshot(brain, now)
                    snap['fps'] = frames / (now - last_report)
                    self.report('stats', snap)
                    frames, last_report = 0, now
        except Exception as exc:  # report every failure in the window and the log
            self.log(f'Stopped: {exc}')
            notify(f'Stopped: {exc}', urgent=True)
            alerts.notify_webhook_async(
                self.cfg.get('webhook_url', ''), 'Gridmere Fisher stopped', str(exc),
                level='error', log=self.log,
            )
            if self.cfg.get('alert_sound'):
                alerts.play_alert_sound()
        finally:
            if session is not None:
                self.report('stats', session.snapshot(brain))
            if brain is not None:
                brain.release_all()
            if io is not None and getattr(io, 'saved', None):
                io.restore()  # stopped mid Quick check: put the game back
            if io is not None:
                io.release()
            if capture is not None:
                capture.close()
            if inhibitor is not None:
                inhibitor.terminate()
            self.status('Stopped')


def describe(frame, output, save_to=None):
    state, data = vision.analyse(frame)
    text = f'{output}: {frame.shape[1]}x{frame.shape[0]} -> {state}'
    if state == 'minigame':
        text += (f' | track {data.left}-{data.right}, box {data.box}, fish {data.fish}'
                 f' ({"in" if data.fish_in_box else "out"}), bar {data.progress:.0%}')
    elif hasattr(data, 'buttons'):
        text += f' | canvas {data.canvas}, buttons at ' + ', '.join(str(b.centre) for b in data.buttons)
    elif data is not None:
        buttons = data if isinstance(data, tuple) else (data,)
        if all(hasattr(b, 'centre') for b in buttons):
            text += ' | buttons at ' + ', '.join(str(b.centre) for b in buttons)
        else:
            text += f' | panel {data}'
    if save_to is not None:
        save_image(save_to, frame)
        text += f' | saved {save_to}'
    return text


def capture_game(cfg, log):
    """Grab the game frame: via Win32 on Windows, X11 in background mode, or Wayland."""
    if IS_WINDOWS:
        from gridmere_fisher.platform import win32
        game = win32.focus_game(log)
        if not game:
            raise RuntimeError('Could not find the Gridmere window. Start the game first.')
        time.sleep(0.35)  # let Windows finish bringing Gridmere to the foreground
        with win32.Win32Capture(game['hwnd']) as capture:
            return game['output'], capture.grab()
    from gridmere_fisher.platform import niri
    niri.NESTED_DISPLAY = cfg.get('x_display', ':5')
    if cfg.get('input', 'wayland') == 'x11':
        from gridmere_fisher.platform.x11 import X11Capture
        display = cfg.get('x_display', ':5')
        game = niri.find_game()
        output = (game or {}).get('output') or cfg.get('game_output') or display
        with X11Capture(display) as capture:
            return output, capture.grab()
    game = niri.focus_game(log)
    output = (game or {}).get('output') or cfg.get('game_output')
    if not output:
        raise RuntimeError('Could not find the Gridmere window in niri.')
    time.sleep(0.6)  # let niri finish scrolling the game into view
    capture = open_capture()
    try:
        return output, grab(capture, game_monitor(capture, output))
    finally:
        capture.close()


def test_cast(cfg, log):
    hwnd = None
    if IS_WINDOWS:
        from gridmere_fisher.platform import win32
        game = win32.focus_game(log)
        if not game:
            raise RuntimeError('Could not find the Gridmere window. Start the game first.')
        output, hwnd = game['output'], game['hwnd']
        time.sleep(0.35)
    else:
        output = locate_game(cfg, log)
        time.sleep(0.6)
    io = GameIO(cfg, output, log, hwnd=hwnd)
    try:
        io.click_at(*cfg['cast_point'])
    finally:
        io.release()
    log('Test cast clicked.')
