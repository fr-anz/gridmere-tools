#!/usr/bin/env python3
"""Build a standalone Windows GridmereFisher.exe with embedded license config.

Uses Nuitka by default so Python source is compiled to native C / machine code
(no readable .py or .pyc source archive inside the .exe).

Example on Windows:
    pip install -r requirements.txt nuitka ordered-set zstandard
    python build_windows.py ^
        --api-url https://gridmere-fisher-license.<subdomain>.workers.dev ^
        --public-key <LICENSE_PUBLIC_KEY_FROM_KEYGEN>
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
BUILD_CONFIG = HERE / 'gm_build_config.py'

INCLUDED_MODULES = (
    'gm_ui_tk', 'gm_runner', 'gm_win32', 'gm_core', 'gm_vision', 'gm_solver',
    'gm_brain', 'gm_stats', 'gm_config', 'gm_license', 'gm_updater',
    'gm_build_config', 'gm_niri',
)
EXCLUDED_MODULES = ('gm_ui', 'gm_wayland', 'gm_x11', 'gi', 'tests', 'bench')


def render_build_config(required, api_url, public_key, version='1.0.0'):
    return (
        '"""Generated at build time by build_windows.py."""\n'
        f'APP_VERSION = {version.strip().lstrip("vV")!r}\n'
        f'LICENSE_REQUIRED = {bool(required)!r}\n'
        f'LICENSE_API_URL = {api_url.strip().rstrip("/")!r}\n'
        f'LICENSE_PUBLIC_KEY = {public_key.strip()!r}\n'
    )


def file_sha256(path):
    hasher = hashlib.sha256()
    with Path(path).open('rb') as fh:
        for chunk in iter(lambda: fh.read(65536), b''):
            hasher.update(chunk)
    return hasher.hexdigest()


def build_command(bundler, output_dir, tesseract_dir=None):
    out = Path(output_dir)
    if bundler == 'nuitka':
        cmd = [
            sys.executable, '-m', 'nuitka',
            '--onefile',
            '--assume-yes-for-downloads',
            '--windows-console-mode=disable',
            '--enable-plugin=tk-inter',
            f'--output-dir={out}',
            '--output-filename=GridmereFisher.exe',
            '--include-data-dir=sprites=sprites',
            '--include-data-files=quick_check_header.png=quick_check_header.png',
        ]
        if tesseract_dir:
            cmd.append(f'--include-data-dir={Path(tesseract_dir).resolve()}=tesseract')
        for mod in INCLUDED_MODULES:
            cmd.append(f'--include-module={mod}')
        for mod in EXCLUDED_MODULES:
            cmd.append(f'--nofollow-import-to={mod}')
        cmd.append('gridmere_fisher.py')
        return cmd

    if bundler == 'pyinstaller':
        sep = ';' if sys.platform == 'win32' else ':'
        cmd = [
            sys.executable, '-m', 'PyInstaller',
            '--onefile',
            '--noconsole',
            '--clean',
            '--name', 'GridmereFisher',
            '--distpath', str(out),
            '--add-data', f'sprites{sep}sprites',
            '--add-data', f'quick_check_header.png{sep}.',
        ]
        if tesseract_dir:
            cmd += ['--add-data', f'{Path(tesseract_dir).resolve()}{sep}tesseract']
        for mod in INCLUDED_MODULES:
            cmd += ['--hidden-import', mod]
        for mod in EXCLUDED_MODULES:
            cmd += ['--exclude-module', mod]
        cmd.append('gridmere_fisher.py')
        return cmd

    raise ValueError(f'Unknown bundler: {bundler}')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Package Gridmere Fisher as a Windows .exe')
    parser.add_argument('--version', default='1.0.0',
                        help='Release version in X.Y.Z format (default: 1.0.0)')
    parser.add_argument('--api-url', default=os.environ.get('LICENSE_API_URL', ''),
                        help='Cloudflare Worker base URL (https://...workers.dev)')
    parser.add_argument('--public-key', default=os.environ.get('LICENSE_PUBLIC_KEY', ''),
                        help='Base64url Ed25519 public key from license-worker/scripts/keygen.mjs')
    parser.add_argument('--bundler', choices=('nuitka', 'pyinstaller'), default='nuitka',
                        help='nuitka compiles to native code (recommended); pyinstaller bundles bytecode')
    parser.add_argument('--tesseract-dir', default=None,
                        help='Optional portable Tesseract-OCR directory to embed inside the .exe')
    parser.add_argument('--output-dir', default='dist', help='Output directory (default: dist)')
    parser.add_argument('--no-license', action='store_true',
                        help='Build an unlicensed test binary (skips --api-url/--public-key)')
    parser.add_argument('--dry-run', action='store_true',
                        help='Print the compiler command without building')
    args = parser.parse_args(argv)

    version = args.version.strip().lstrip('vV')
    if not re.match(r'^\d+\.\d+\.\d+$', version):
        parser.error('--version must use X.Y.Z format (e.g. 1.0.1).')

    if not args.no_license:
        if not args.api_url.startswith('https://'):
            parser.error('--api-url must be an https:// Cloudflare Worker URL (or pass --no-license for local testing).')
        if not args.public_key:
            parser.error('--public-key is required for licensed builds (run `node license-worker/scripts/keygen.mjs`).')

    if args.tesseract_dir and not Path(args.tesseract_dir).is_dir():
        parser.error(f'--tesseract-dir does not exist: {args.tesseract_dir}')

    cmd = build_command(args.bundler, args.output_dir, args.tesseract_dir)
    if args.dry_run:
        print(' '.join(cmd))
        return 0

    if sys.platform != 'win32':
        print('Warning: Windows .exe binaries must be compiled on Windows (Nuitka/PyInstaller do not cross-compile).',
              file=sys.stderr)

    original = BUILD_CONFIG.read_text(encoding='utf-8')
    try:
        BUILD_CONFIG.write_text(
            render_build_config(not args.no_license, args.api_url, args.public_key, version=version),
            encoding='utf-8',
        )
        print(f'Building GridmereFisher.exe v{version} with {args.bundler}...')
        subprocess.run(cmd, cwd=HERE, check=True)
    finally:
        BUILD_CONFIG.write_text(original, encoding='utf-8')

    exe_path = Path(args.output_dir) / 'GridmereFisher.exe'
    print(f'Done! Output: {exe_path}')
    if exe_path.is_file():
        digest = file_sha256(exe_path)
        print(f'SHA-256: {digest}')
        print('To publish this update after uploading the .exe:')
        print(f'  node license-worker/scripts/admin.mjs release {version} https://YOUR_HOST/GridmereFisher.exe {digest} "Release notes"')
    return 0


if __name__ == '__main__':
    sys.exit(main())
