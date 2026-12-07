"""Signed auto-updater for packaged Gridmere Fisher Windows executables.

Checks GET /api/update on the Cloudflare Worker, verifies the Ed25519 signature
using the same embedded public key as licensing, streams the new binary with
SHA-256 verification, and launches a detached swap-and-restart helper on Windows.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.request

import gm_build_config
from gm_config import APP_DIR, IS_WINDOWS, is_frozen
import gm_license

UPDATES_DIR = APP_DIR / 'updates'
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')


class UpdateError(Exception):
    """Raised when checking, verifying, downloading, or applying an update fails."""


def current_version():
    return str(getattr(gm_build_config, 'APP_VERSION', '1.0.0')).strip().lstrip('vV')


def parse_version(text):
    clean = str(text or '').strip().lstrip('vV')
    parts = clean.split('.')
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise ValueError(f'Invalid version: {text!r}')
    return tuple(int(p) for p in parts)


def is_newer(latest, current=None):
    return parse_version(latest) > parse_version(current_version() if current is None else current)


def can_self_update():
    """True only when running as a packaged Windows .exe (never overwrites python.exe)."""
    return IS_WINDOWS and is_frozen()


def _b64url_decode(text):
    padded = text.replace('-', '+').replace('_', '/') + '=' * ((4 - len(text) % 4) % 4)
    return base64.b64decode(padded.encode('ascii'))


def verify_manifest(resp, public_key=None):
    """Verify an Ed25519-signed /api/update response and return the release dict or None."""
    if not isinstance(resp, dict) or not resp.get('ok'):
        raise UpdateError(str((resp or {}).get('error') or 'Update check failed.'))
    if not resp.get('available'):
        return None
    payload_b64 = resp.get('payload')
    sig_b64 = resp.get('sig')
    if not payload_b64 or not sig_b64:
        raise UpdateError('Malformed update manifest.')

    try:
        payload_bytes = _b64url_decode(payload_b64)
    except (ValueError, TypeError) as exc:
        raise UpdateError('Corrupt update payload.') from exc

    pub = gm_license.get_public_key() if public_key is None else public_key
    if pub:
        try:
            gm_license.verify_ed25519(pub, payload_bytes, sig_b64)
        except gm_license.LicenseError as exc:
            raise UpdateError(f'Update signature rejected: {exc}') from exc
    elif gm_license.is_required():
        raise UpdateError('Build is missing embedded signing public key.')

    try:
        manifest = json.loads(payload_bytes.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UpdateError('Unreadable update manifest.') from exc

    version = str(manifest.get('version', '')).strip().lstrip('vV')
    try:
        parse_version(version)
    except ValueError as exc:
        raise UpdateError(f'Invalid release version: {version!r}') from exc

    url = str(manifest.get('download_url', '')).strip()
    allowed_scheme = url.startswith('https://') or (not gm_license.is_required() and url.startswith('http://'))
    if not allowed_scheme:
        raise UpdateError('Update download URL must use HTTPS.')

    sha256 = str(manifest.get('sha256', '')).strip().lower()
    if not _SHA256_RE.match(sha256):
        raise UpdateError('Update manifest contains an invalid SHA-256 checksum.')

    return {
        'version': version,
        'download_url': url,
        'sha256': sha256,
        'notes': str(manifest.get('notes', '')),
        'mandatory': bool(manifest.get('mandatory', False)),
        'published_at': int(manifest.get('published_at', 0)),
    }


def check_for_update(api_url=None, public_key=None, current=None, timeout=10):
    """Query GET /api/update and return the signed manifest if a newer version exists, else None."""
    url = (gm_license.get_api_url() if api_url is None else api_url).strip().rstrip('/')
    if not url:
        return None
    cur = current_version() if current is None else current
    req = urllib.request.Request(
        f'{url}/api/update',
        headers={
            'Accept': 'application/json',
            'User-Agent': f'GridmereFisher/{cur}',
        },
        method='GET',
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode('utf-8', errors='replace'))
    except urllib.error.HTTPError as exc:
        with exc:
            code = exc.code
        raise UpdateError(f'Update server returned HTTP {code}.') from exc
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        raise UpdateError(f'Could not check for updates: {exc}') from exc

    manifest = verify_manifest(data, public_key=public_key)
    if manifest is None:
        return None
    return manifest if is_newer(manifest['version'], cur) else None


def download_update(manifest, dest_dir=None, on_progress=None, cancel=None, timeout=60):
    """Download the release binary and verify its SHA-256 against the signed manifest."""
    target_dir = UPDATES_DIR if dest_dir is None else Path(dest_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    version = manifest['version']
    part_path = target_dir / f'GridmereFisher-{version}.exe.part'
    final_path = target_dir / f'GridmereFisher-{version}.exe'

    req = urllib.request.Request(
        manifest['download_url'],
        headers={'User-Agent': f'GridmereFisher/{current_version()}'},
        method='GET',
    )
    hasher = hashlib.sha256()
    downloaded = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total = int(resp.headers.get('Content-Length') or 0)
            with part_path.open('wb') as fh:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise UpdateError('Update download cancelled.')
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    fh.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, total)
    except UpdateError:
        part_path.unlink(missing_ok=True)
        raise
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        part_path.unlink(missing_ok=True)
        raise UpdateError(f'Update download failed: {exc}') from exc

    actual = hasher.hexdigest().lower()
    if actual != manifest['sha256'].lower():
        part_path.unlink(missing_ok=True)
        raise UpdateError('Downloaded update failed SHA-256 integrity check.')

    os.replace(part_path, final_path)
    return final_path


def _cmd_escape(path):
    return str(path).replace('%', '%%')


def render_windows_swap_script(pid, staged_exe, target_exe):
    """Build a self-deleting .cmd script that waits for `pid`, swaps the .exe, and relaunches."""
    staged = _cmd_escape(staged_exe)
    target = _cmd_escape(target_exe)
    return (
        '@echo off\r\n'
        'setlocal\r\n'
        f'set "PID={int(pid)}"\r\n'
        f'set "STAGED={staged}"\r\n'
        f'set "TARGET={target}"\r\n'
        'set /a WAIT=0\r\n'
        ':wait_exit\r\n'
        'tasklist /FI "PID eq %PID%" 2>nul | find "%PID%" >nul\r\n'
        'if %ERRORLEVEL%==0 (\r\n'
        '  set /a WAIT+=1\r\n'
        '  if %WAIT% GEQ 30 goto replace\r\n'
        '  ping -n 2 127.0.0.1 >nul\r\n'
        '  goto wait_exit\r\n'
        ')\r\n'
        ':replace\r\n'
        'set /a TRIES=0\r\n'
        ':retry_move\r\n'
        'move /Y "%STAGED%" "%TARGET%" >nul 2>&1\r\n'
        'if %ERRORLEVEL%==0 goto launch\r\n'
        'set /a TRIES+=1\r\n'
        'if %TRIES% GEQ 20 goto cleanup\r\n'
        'ping -n 2 127.0.0.1 >nul\r\n'
        'goto retry_move\r\n'
        ':launch\r\n'
        'start "" "%TARGET%"\r\n'
        ':cleanup\r\n'
        'del /F /Q "%~f0" >nul 2>&1\r\n'
    )


def apply_windows_update(staged_exe, target_exe=None, pid=None):
    """Spawn the detached Windows updater script; caller should exit immediately afterward."""
    staged = Path(staged_exe).resolve()
    if not staged.is_file():
        raise UpdateError(f'Staged update file not found: {staged}')
    if target_exe is None:
        if not can_self_update():
            raise UpdateError('Automatic self-replacement is only supported in the packaged Windows .exe.')
        target = Path(sys.executable).resolve()
    else:
        target = Path(target_exe).resolve()

    script = staged.parent / 'apply_update.cmd'
    script.write_text(
        render_windows_swap_script(os.getpid() if pid is None else pid, staged, target),
        encoding='utf-8',
    )
    flags = (
        getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        | getattr(subprocess, 'DETACHED_PROCESS', 0)
        | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
    )
    subprocess.Popen(
        ['cmd.exe', '/c', str(script)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
    )
    return script


def cleanup_old_updates(updates_dir=None):
    """Remove stale partial downloads and old staged binaries on startup."""
    folder = UPDATES_DIR if updates_dir is None else Path(updates_dir)
    if not folder.is_dir():
        return
    for entry in folder.iterdir():
        if entry.suffix.lower() in ('.part', '.exe', '.cmd'):
            try:
                entry.unlink(missing_ok=True)
            except OSError:
                pass
