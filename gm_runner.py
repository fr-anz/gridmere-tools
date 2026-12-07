#!/usr/bin/env python3
"""Headless macro process driven by the GTK window over JSON lines.

stdin  (one JSON object per line):
    {"cmd": "start", "cfg": {...}}      start fishing
    {"cmd": "pause"} / {"cmd": "resume"}   pause or resume the current session
    {"cmd": "stop"}                     stop fishing
    {"cmd": "capture", "purpose": "cast"|"diagnose", "cfg": {...}}
    {"cmd": "test_cast", "cfg": {...}}
stdout (one JSON object per line):
    {"type": "log", "line": "..."}
    {"type": "running", "value": bool}
    {"type": "stats", "data": {...}}
    {"type": "capture", "purpose": ..., "path": ..., "output": ..., "text": ...}
The process exits when stdin closes, i.e. when the window goes away.
"""
import json
import sys
import threading
import time

import gm_core
from gm_config import APP_DIR, CAPTURE_FILE, IS_WINDOWS, LOG_FILE

_out_lock = threading.Lock()


def emit(kind, **fields):
    with _out_lock:
        sys.stdout.write(json.dumps({'type': kind, **fields}) + '\n')
        sys.stdout.flush()


def log(message):
    line = time.strftime('%H:%M:%S ') + message
    try:
        with LOG_FILE.open('a', encoding='utf-8') as fh:
            fh.write(line + '\n')
    except OSError:
        pass
    emit('log', line=line)


def report(kind, value):
    if kind == 'stats':
        emit('stats', data=value)


class Runner:
    def __init__(self):
        self.bot = None
        self.watch = None

    def start(self, cfg):
        if self.bot is not None and self.bot.is_alive():
            return
        if not cfg.get('cast_point'):
            log('Pick a cast spot first.')
            return
        self.bot = gm_core.Bot(cfg, log, lambda text: None, report)
        emit('running', value=True)
        self.bot.start()
        log('Started.')
        self.watch = threading.Thread(target=self._wait_for_bot, args=(self.bot,), daemon=True)
        self.watch.start()

    def _wait_for_bot(self, bot):
        bot.join()
        if self.bot is bot:
            self.bot = None
            emit('running', value=False)

    def stop(self):
        if self.bot is not None:
            log('Stopping...')
            self.bot.stop()

    def set_paused(self, paused):
        if self.bot is not None:
            self.bot.set_paused(paused)

    def capture(self, purpose, cfg):
        def work():
            try:
                output, frame = gm_core.capture_game(cfg, log)
                gm_core.save_image(CAPTURE_FILE, frame)
                text = gm_core.describe(frame, output, save_to=APP_DIR / 'diagnose.png') \
                    if purpose == 'diagnose' else ''
                emit('capture', purpose=purpose, path=str(CAPTURE_FILE), output=output, text=text,
                     width=frame.shape[1], height=frame.shape[0])
            except Exception as exc:
                log(f'Capture failed: {exc}')
        threading.Thread(target=work, daemon=True).start()

    def test_cast(self, cfg):
        if self.bot is not None:
            log('Stop the macro first.')
            return

        def work():
            try:
                gm_core.test_cast(cfg, log)
            except Exception as exc:
                log(f'Test cast failed: {exc}')
        threading.Thread(target=work, daemon=True).start()


def main():
    if hasattr(sys.stdin, 'reconfigure'):
        sys.stdin.reconfigure(encoding='utf-8', errors='replace')
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    if IS_WINDOWS:
        import gm_win32
        gm_win32.enable_dpi_awareness()
    else:
        import gm_x11
        gm_x11.init_threads()
    APP_DIR.mkdir(parents=True, exist_ok=True)
    import gm_license
    if gm_license.is_enabled():
        ok, reason = gm_license.verify_saved()
        if not ok:
            log(f'License check failed: {reason}')
            emit('running', value=False)
            sys.exit(2)
    gm_core.group_events()
    runner = Runner()
    emit('running', value=False)
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        cmd = msg.get('cmd')
        if cmd == 'start':
            runner.start(msg['cfg'])
        elif cmd == 'stop':
            runner.stop()
        elif cmd in ('pause', 'resume'):
            runner.set_paused(cmd == 'pause')
        elif cmd == 'capture':
            runner.capture(msg.get('purpose', 'cast'), msg['cfg'])
        elif cmd == 'test_cast':
            runner.test_cast(msg['cfg'])
    # The window closed: stop fishing and let the bot release keys and the game.
    runner.stop()
    if runner.bot is not None:
        runner.bot.join(timeout=3)


if __name__ == '__main__':
    main()
