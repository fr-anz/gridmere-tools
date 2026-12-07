#!/usr/bin/env python3
"""Gridmere Fisher: a screen-reading fishing macro for Gridmere (Windows & Linux).

    python gridmere_fisher.py              open the window (Tkinter on Windows, GTK4 on Linux)
    python gridmere_fisher.py --tk         force the Tkinter window on Linux
    python gridmere_fisher.py --toggle     start/stop the running window's macro (F8 bind)
    python gridmere_fisher.py --diagnose   capture the game and print what is detected

Run it with the Python that has OpenCV. On Linux, the GTK4/libadwaita window runs
under the system Python and starts gm_runner.py under this one.
"""
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from gm_config import APP_DIR, CONTROL_PORT_FILE, CONTROL_SOCKET, IS_WINDOWS  # noqa: E402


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
    import gm_license
    if gm_license.is_enabled():
        ok, reason = gm_license.verify_saved()
        if not ok:
            print(f'License required: {reason}', file=sys.stderr)
            return 2
    import gm_core
    from gm_config import load_cfg
    output, frame = gm_core.capture_game(load_cfg(), print)
    APP_DIR.mkdir(parents=True, exist_ok=True)
    print(gm_core.describe(frame, output, save_to=APP_DIR / 'diagnose.png'))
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
        import gm_runner
        gm_runner.main()
        return 0
    if '--toggle' in argv:
        return send_toggle()
    if '--diagnose' in argv:
        return diagnose()
    if IS_WINDOWS or '--tk' in argv:
        import gm_ui_tk
        if not getattr(sys, 'frozen', False):
            os.environ['GMF_BOT_PYTHON'] = sys.executable
        return gm_ui_tk.main()
    ui_python = gtk_python()
    if ui_python is None:
        try:
            import gm_ui_tk
            os.environ['GMF_BOT_PYTHON'] = sys.executable
            return gm_ui_tk.main()
        except ImportError:
            print('GTK4 and libadwaita for Python are needed: sudo pacman -S python-gobject libadwaita',
                  file=sys.stderr)
            return 1
    env = dict(os.environ, GMF_BOT_PYTHON=sys.executable)
    os.execve(ui_python, [ui_python, str(HERE / 'gm_ui.py')], env)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
