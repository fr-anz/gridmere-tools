"""Find and focus the Gridmere (Wine) window on niri and map output pixels to pointer space."""
import json
import os
import shutil
import subprocess

NESTED_DISPLAY = ':5'  # updated by the app from its config


def available():
    return bool(os.environ.get('NIRI_SOCKET')) and shutil.which('niri') is not None


def request(name):
    return json.loads(subprocess.check_output(['niri', 'msg', '--json', name], text=True, timeout=3))


def game_window(windows):
    """The Wine client reports app_id 'gridmere.exe' and title 'Gridmere'. In a Wine
    virtual desktop (`wine explorer /desktop=Gridmere,...`) the window is
    'explorer.exe' titled 'Gridmere - Wine desktop'."""
    def score(window):
        app = (window.get('app_id') or '').lower()
        title = (window.get('title') or '').lower()
        if title == 'gridmere - wine desktop':
            return 20 + (1 if window.get('is_focused') else 0)
        if app == 'org.freedesktop.xwayland' and title == f'xwayland on {NESTED_DISPLAY}':
            return 30 + (1 if window.get('is_focused') else 0)  # run_game.sh's own X server
        if app != 'gridmere.exe' and not (app.endswith('.exe') and title == 'gridmere'):
            return 0
        return 10 + (1 if window.get('is_focused') else 0)
    ranked = [(score(w), w) for w in windows]
    ranked = [entry for entry in ranked if entry[0]]
    return max(ranked, key=lambda entry: entry[0])[1] if ranked else None


def find_game(log=None):
    """Locate the game without changing focus: {'id', 'output', 'workspace', 'visible'}."""
    if not available():
        return None
    try:
        window = game_window(request('windows'))
        if window is None:
            if log:
                log('Gridmere window not found. Start the game first.')
            return None
        workspace = next((w for w in request('workspaces') if w['id'] == window.get('workspace_id')), {})
        return {'id': window['id'], 'output': workspace.get('output'), 'workspace': workspace.get('idx'),
                'visible': bool(workspace.get('is_active'))}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        if log:
            log(f'Could not query niri: {exc}')
        return None


def focus_game(log=None):
    """Focus the game and return {'id', 'output', 'workspace'}; None if niri or the game is missing."""
    if not available():
        return None
    try:
        window = game_window(request('windows'))
        if window is None:
            if log:
                log('Gridmere window not found. Start the game first.')
            return None
        if not window.get('is_focused'):
            subprocess.run(['niri', 'msg', 'action', 'focus-window', '--id', str(int(window['id']))],
                           check=True, capture_output=True, text=True, timeout=3)
        workspace = next((w for w in request('workspaces') if w['id'] == window.get('workspace_id')), {})
        return {'id': window['id'], 'output': workspace.get('output'), 'workspace': workspace.get('idx')}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        if log:
            log(f'Could not focus Gridmere through niri: {exc}')
        return None


def layout(outputs):
    """Return ({name: (x, y, scale)}, (width, height)) of niri's global pointer space."""
    placed, right, bottom = {}, 0, 0
    left = top = None
    for name, info in outputs.items():
        logical = info.get('logical')
        if not logical:
            continue  # disabled output
        x, y, w, h = logical['x'], logical['y'], logical['width'], logical['height']
        placed[name] = (x, y, logical.get('scale', 1.0))
        left = x if left is None else min(left, x)
        top = y if top is None else min(top, y)
        right, bottom = max(right, x + w), max(bottom, y + h)
    if not placed:
        raise RuntimeError('niri reported no active outputs')
    # Absolute virtual-pointer motion spans the bounding box of every output.
    shifted = {n: (x - left, y - top, s) for n, (x, y, s) in placed.items()}
    return shifted, (right - left, bottom - top)


def pointer_target(output, px, py, outputs=None):
    """Map a pixel in an output's capture to (x, y, width, height) for absolute pointer motion."""
    placed, extent = layout(outputs if outputs is not None else request('outputs'))
    if output not in placed:
        raise RuntimeError(f'Output {output} is not active')
    ox, oy, scale = placed[output]
    return round(ox + px / scale), round(oy + py / scale), extent[0], extent[1]


def _action(*args):
    subprocess.run(['niri', 'msg', 'action', *map(str, args)], check=True, capture_output=True,
                   text=True, timeout=3)


def bring_game_to(output, log=None):
    """Move the game onto `output` and focus it, e.g. so the user can answer a
    Quick check on the main monitor. Returns what send_game_back() needs."""
    if not available():
        return None
    try:
        windows = request('windows')
        game = game_window(windows)
        if game is None:
            return None
        workspaces = {w['id']: w for w in request('workspaces')}
        home = workspaces.get(game.get('workspace_id'), {})
        focused = next((w['id'] for w in windows if w.get('is_focused')), None)
        moved = home.get('output') != output
        if moved:
            _action('move-window-to-monitor', '--id', game['id'], output)
        _action('focus-window', '--id', game['id'])
        return {'id': game['id'], 'workspace': home.get('name') or home.get('idx'),
                'output': home.get('output'), 'focused': focused, 'moved': moved}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        if log:
            log(f'Could not bring the game over: {exc}')
        return None


def send_game_back(saved, log=None):
    """Undo bring_game_to(): return the game to its workspace and refocus what you had."""
    if not saved:
        return
    try:
        if saved.get('moved', True) and saved.get('output'):
            _action('move-window-to-monitor', '--id', saved['id'], saved['output'])
        if saved.get('moved', True) and isinstance(saved.get('workspace'), str):  # a named workspace such as "fishing"
            _action('move-window-to-workspace', '--window-id', saved['id'], '--focus', 'false',
                    saved['workspace'])
        alive = {w['id'] for w in request('windows')}
        if saved.get('focused') in alive and saved['focused'] != saved['id']:
            _action('focus-window', '--id', saved['focused'])
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        if log:
            log(f'Could not send the game back: {exc}')
