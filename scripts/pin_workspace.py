#!/usr/bin/env python3
"""Keep one niri monitor showing one named workspace.

niri has no workspace lock, so this listens to niri's event stream and, whenever
the monitor's active workspace stops being the pinned one, switches it back and
returns focus to the window you were using. run_game.sh runs it while the game
is open:

    pin_workspace.py fishing eDP-1
"""
import json
import subprocess
import sys
import time


def niri(*args):
    return subprocess.run(['niri', 'msg', *args], capture_output=True, text=True, timeout=3)


def state():
    workspaces = json.loads(niri('--json', 'workspaces').stdout)
    focused = json.loads(niri('--json', 'focused-window').stdout or 'null')
    return workspaces, focused


def restore(name, output):
    workspaces, focused = state()
    pinned = next((w for w in workspaces if w.get('name') == name), None)
    if pinned is None or pinned['output'] != output or pinned['is_active']:
        return
    niri('action', 'focus-workspace', name)
    if focused and focused.get('workspace_id') != pinned['id']:
        # Hand focus back so typing elsewhere isn't interrupted.
        niri('action', 'focus-window', '--id', str(focused['id']))


def main(name, output):
    restore(name, output)
    stream = subprocess.Popen(['niri', 'msg', '--json', 'event-stream'], stdout=subprocess.PIPE, text=True)
    try:
        for line in stream.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if 'WorkspaceActivated' in event or 'WorkspacesChanged' in event:
                time.sleep(0.05)  # let a burst of events settle
                restore(name, output)
    finally:
        stream.terminate()


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit('usage: pin_workspace.py WORKSPACE_NAME OUTPUT')
    try:
        main(*sys.argv[1:])
    except KeyboardInterrupt:
        pass
