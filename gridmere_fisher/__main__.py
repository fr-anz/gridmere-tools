#!/usr/bin/env python3
"""Gridmere Fisher: a screen-reading fishing macro for Gridmere (Windows & Linux).

    python gridmere_fisher.py              open the window (Tkinter on Windows, GTK4 on Linux)
    python gridmere_fisher.py --tk         force the Tkinter window on Linux
    python gridmere_fisher.py --toggle     start/stop the running window's macro (F8 bind)
    python gridmere_fisher.py --diagnose   capture the game and print what is detected

Run it with the Python that has OpenCV. On Linux, the GTK4/libadwaita window runs
under the system Python and starts gridmere_fisher/runner.py under this one.
"""
import os
import shutil
import socket
import subprocess
import sys

from gridmere_fisher.config import APP_DIR, HERE, CONTROL_PORT_FILE, CONTROL_SOCKET, IS_WINDOWS


def send_toggle():
    try:
        if IS_WINDOWS:
            port = int(CONTROL_PORT_FILE.read_text(encoding='utf-8').strip())
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
                client.settimeout(2)
                client.connect(('127.0.0.1', port))
                client.sendall(b'toggle')
        else:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.connect(str(CONTROL_SOCKET))
                client.sendall(b'toggle')
    except (OSError, ValueError):
        print('Gridmere Fisher is not running.', file=sys.stderr)
        return 1
    return 0


def diagnose():
    from gridmere_fisher import core
    from gridmere_fisher.config import load_cfg
    output, frame = core.capture_game(load_cfg(), print)
    APP_DIR.mkdir(parents=True, exist_ok=True)
    print(core.describe(frame, output, save_to=APP_DIR / 'diagnose.png'))
    return 0


def gtk_python():
    """An interpreter that can import GTK4 + libadwaita (usually the system Python)."""
    probe = "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')"
    for candidate in (sys.executable, '/usr/bin/python3', shutil.which('python3')):
        if candidate and os.path.exists(candidate):
            if subprocess.run([candidate, '-c', probe], capture_output=True).returncode == 0:
                return candidate
    return None


def main(argv):
    if '--runner' in argv:
        from gridmere_fisher import runner
        runner.main()
        return 0
    if '--toggle' in argv:
        return send_toggle()
    if '--diagnose' in argv:
        return diagnose()
    if IS_WINDOWS or '--tk' in argv:
        from gridmere_fisher.ui import tk
        if not getattr(sys, 'frozen', False):
            os.environ['GMF_BOT_PYTHON'] = sys.executable
        return tk.main()
    ui_python = gtk_python()
    if ui_python is None:
        try:
            from gridmere_fisher.ui import tk
            os.environ['GMF_BOT_PYTHON'] = sys.executable
            return tk.main()
        except ImportError:
            print('GTK4 and libadwaita for Python are needed: sudo pacman -S python-gobject libadwaita',
                  file=sys.stderr)
            return 1
    env = dict(os.environ, GMF_BOT_PYTHON=sys.executable)
    os.chdir(HERE)
    os.execve(ui_python, [ui_python, '-m', 'gridmere_fisher.ui.gtk'], env)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
