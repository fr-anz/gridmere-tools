"""One-time-use license activation and HWID verification client.

Talks to the Cloudflare Worker (`license-worker/`) over HTTPS using only the
standard library for HTTP and `cryptography` for Ed25519 signature verification.
"""
import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import time
import urllib.error
import urllib.request
import uuid

import gm_build_config
from gm_config import APP_DIR, IS_WINDOWS, LICENSE_FILE


class LicenseError(Exception):
    """Raised when license activation or verification fails."""


def is_required():
    return bool(gm_build_config.LICENSE_REQUIRED)


def get_api_url():
    if gm_build_config.LICENSE_REQUIRED:
        return gm_build_config.LICENSE_API_URL.strip().rstrip('/')
    return (gm_build_config.LICENSE_API_URL or os.environ.get('GMF_LICENSE_API_URL', '')).strip().rstrip('/')


def get_public_key():
    if gm_build_config.LICENSE_REQUIRED:
        return gm_build_config.LICENSE_PUBLIC_KEY.strip()
    return (gm_build_config.LICENSE_PUBLIC_KEY or os.environ.get('GMF_LICENSE_PUBLIC_KEY', '')).strip()


def is_enabled():
    return is_required() or bool(get_api_url())


def normalize_key(raw):
    return ''.join(str(raw or '').strip().upper().split())


def key_hash(raw_key):
    return hashlib.sha256(normalize_key(raw_key).encode('utf-8')).hexdigest()


def _b64url_decode(text):
    padded = text.replace('-', '+').replace('_', '/') + '=' * ((4 - len(text) % 4) % 4)
    return base64.b64decode(padded.encode('ascii'))


def _windows_machine_parts():
    guid = ''
    try:
        import winreg
        access = winreg.KEY_READ | getattr(winreg, 'KEY_WOW64_64KEY', 0)
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Cryptography', 0, access) as key:
            guid, _ = winreg.QueryValueEx(key, 'MachineGuid')
    except OSError:
        pass

    vol_serial = ''
    try:
        kernel32 = ctypes.WinDLL('kernel32')
        serial = ctypes.c_uint32(0)
        drive = os.environ.get('SystemDrive', 'C:') + '\\'
        if kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(drive), None, 0, ctypes.byref(serial), None, None, None, 0
        ):
            vol_serial = f'{serial.value:08x}'
    except OSError:
        pass

    if not guid and not vol_serial:
        guid = f'mac:{uuid.getnode():012x}'
    return f'gmf-win-v1:{guid.strip().lower()}:{vol_serial}'


def _linux_machine_parts():
    for candidate in (Path('/etc/machine-id'), Path('/var/lib/dbus/machine-id')):
        try:
            text = candidate.read_text(encoding='utf-8').strip()
            if text:
                return f'gmf-linux-v1:{text.lower()}'
        except OSError:
            continue
    return f'gmf-linux-v1:mac:{uuid.getnode():012x}'


def machine_id():
    """Return a stable 64-char hex SHA-256 hardware identifier for this machine."""
    raw = _windows_machine_parts() if IS_WINDOWS else _linux_machine_parts()
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def verify_ed25519(public_key_b64url, message_bytes, sig_b64url):
    """Verify an Ed25519 signature over `message_bytes`."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise LicenseError('The cryptography package is required to verify license signatures.') from exc
    try:
        pub = Ed25519PublicKey.from_public_bytes(_b64url_decode(public_key_b64url))
        pub.verify(_b64url_decode(sig_b64url), message_bytes)
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise LicenseError('Invalid license signature.') from exc


def verify_signed_response(resp, expected_key_hash, expected_hwid, expected_nonce,
                           public_key=None, now=None):
    """Validate a Worker response payload, Ed25519 signature, nonce, HWID, and expiry."""
    if not isinstance(resp, dict) or not resp.get('ok'):
        raise LicenseError(str((resp or {}).get('error') or 'License check failed.'))
    payload_b64 = resp.get('payload')
    sig_b64 = resp.get('sig')
    if not payload_b64 or not sig_b64:
        raise LicenseError('Malformed license server response.')

    try:
        payload_bytes = _b64url_decode(payload_b64)
    except (ValueError, TypeError) as exc:
        raise LicenseError('Corrupt license payload.') from exc

    pub = get_public_key() if public_key is None else public_key
    if pub:
        verify_ed25519(pub, payload_bytes, sig_b64)
    elif is_required():
        raise LicenseError('Build is missing embedded license public key.')

    try:
        claims = json.loads(payload_bytes.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise LicenseError('Unreadable license payload.') from exc

    now_ts = int(time.time()) if now is None else int(now)
    if claims.get('key_hash') != expected_key_hash:
        raise LicenseError('License key mismatch.')
    if claims.get('hwid') != expected_hwid:
        raise LicenseError('License is bound to a different machine.')
    if claims.get('nonce') != expected_nonce:
        raise LicenseError('License response nonce mismatch.')
    if int(claims.get('exp', 0)) <= now_ts:
        raise LicenseError('License token has expired.')
    if int(claims.get('iat', 0)) > now_ts + 300:
        raise LicenseError('System clock appears out of sync with license server.')
    return claims


def _post_json(url, payload, timeout=12):
    body = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'User-Agent': 'GridmereFisher/1.0',
        },
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8', errors='replace')
            return resp.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        with exc:
            raw = exc.read().decode('utf-8', errors='replace')
            code = exc.code
        try:
            data = json.loads(raw)
        except ValueError:
            data = {'ok': False, 'error': f'License server returned HTTP {code}.'}
        return code, data
    except urllib.error.URLError as exc:
        raise LicenseError(f'Could not reach license server ({exc.reason}).') from exc
    except (OSError, TimeoutError, ValueError) as exc:
        raise LicenseError(f'License request failed: {exc}') from exc


def load_saved_key(path=None):
    target = LICENSE_FILE if path is None else Path(path)
    try:
        data = json.loads(target.read_text(encoding='utf-8'))
        return normalize_key(data.get('key', ''))
    except (OSError, ValueError, AttributeError):
        return ''


def save_key(raw_key, hwid, path=None):
    target = LICENSE_FILE if path is None else Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps({'key': normalize_key(raw_key), 'hwid': hwid}, indent=2),
        encoding='utf-8',
    )


def clear_saved_key(path=None):
    target = LICENSE_FILE if path is None else Path(path)
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass


def activate(raw_key, api_url=None, public_key=None, path=None, hwid=None):
    """Redeem a 1-time license key on the Worker, bind it to this HWID, and save locally."""
    url = (get_api_url() if api_url is None else api_url).rstrip('/')
    if not url:
        raise LicenseError('License server URL is not configured.')
    key = normalize_key(raw_key)
    if len(key) < 8:
        raise LicenseError('Please enter a valid license key.')
    hw = machine_id() if hwid is None else hwid
    nonce = secrets.token_hex(16)
    status, data = _post_json(f'{url}/api/activate', {'key': key, 'hwid': hw, 'nonce': nonce})
    if status != 200 or not data.get('ok'):
        raise LicenseError(str(data.get('error') or f'Activation failed (HTTP {status}).'))
    claims = verify_signed_response(data, key_hash(key), hw, nonce, public_key=public_key)
    save_key(key, hw, path=path)
    return claims


def verify_saved(api_url=None, public_key=None, path=None, hwid=None):
    """Verify the locally saved license key against the Worker. Returns (ok, message)."""
    if api_url is None and not is_enabled():
        return True, 'Licensing disabled.'
    url = (get_api_url() if api_url is None else api_url).rstrip('/')
    if not url:
        return False, 'License server URL is not configured.'
    key = load_saved_key(path=path)
    if not key:
        return False, 'Enter your license key to activate Gridmere Fisher.'
    hw = machine_id() if hwid is None else hwid
    nonce = secrets.token_hex(16)
    try:
        status, data = _post_json(f'{url}/api/verify', {'key': key, 'hwid': hw, 'nonce': nonce})
        if status != 200 or not data.get('ok'):
            return False, str(data.get('error') or f'Verification failed (HTTP {status}).')
        verify_signed_response(data, key_hash(key), hw, nonce, public_key=public_key)
        return True, 'License verified.'
    except LicenseError as exc:
        return False, str(exc)
