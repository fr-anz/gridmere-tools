#!/usr/bin/env python3
"""Build a standalone Windows GridmereFisher.exe.

Uses Nuitka by default so Python source is compiled to native C / machine code
(no readable .py or .pyc source archive inside the .exe).

Example on Windows:
    pip install -r requirements.txt nuitka ordered-set zstandard
    python scripts/build_windows.py --version 1.0.0
"""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parents[1]

INCLUDED_MODULES = (
    'gridmere_fisher.__main__', 'gridmere_fisher.ui.tk', 'gridmere_fisher.runner',
    'gridmere_fisher.platform.win32', 'gridmere_fisher.core', 'gridmere_fisher.vision',
    'gridmere_fisher.solver', 'gridmere_fisher.brain', 'gridmere_fisher.stats',
    'gridmere_fisher.config', 'gridmere_fisher.diagnostics', 'gridmere_fisher.alerts',
)
EXCLUDED_MODULES = (
    'gridmere_fisher.ui.gtk', 'gridmere_fisher.platform.niri',
    'gridmere_fisher.platform.wayland', 'gridmere_fisher.platform.x11',
    'native', 'gi', 'tests', 'bench',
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
            '--include-data-dir=assets/sprites=assets/sprites',
            '--include-data-files=assets/quick_check_header.png=assets/quick_check_header.png',
        ]
        if tesseract_dir:
            cmd.append(f'--include-data-dir={Path(tesseract_dir).resolve()}=tesseract')
        cmd.append('--include-package=gridmere_fisher')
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
            '--add-data', f'assets/sprites{sep}assets/sprites',
            '--add-data', f'assets/quick_check_header.png{sep}assets',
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
    parser.add_argument('--bundler', choices=('nuitka', 'pyinstaller'), default='nuitka',
                        help='nuitka compiles to native code (recommended); pyinstaller bundles bytecode')
    parser.add_argument('--tesseract-dir', default=None,
                        help='Optional portable Tesseract-OCR directory to embed inside the .exe')
    parser.add_argument('--output-dir', default='dist', help='Output directory (default: dist)')
    parser.add_argument('--dry-run', action='store_true',
                        help='Print the compiler command without building')
    args = parser.parse_args(argv)

    version = args.version.strip().lstrip('vV')
    if not re.match(r'^\d+\.\d+\.\d+$', version):
        parser.error('--version must use X.Y.Z format (e.g. 1.0.1).')

    if args.tesseract_dir and not Path(args.tesseract_dir).is_dir():
        parser.error(f'--tesseract-dir does not exist: {args.tesseract_dir}')

    cmd = build_command(args.bundler, args.output_dir, args.tesseract_dir)
    if args.dry_run:
        print(' '.join(cmd))
        return 0

    if sys.platform != 'win32':
        print('Warning: Windows .exe binaries must be compiled on Windows (Nuitka/PyInstaller do not cross-compile).',
              file=sys.stderr)

    print(f'Building GridmereFisher.exe v{version} with {args.bundler}...')
    subprocess.run(cmd, cwd=HERE, check=True)

    exe_path = HERE / args.output_dir / 'GridmereFisher.exe'
    print(f'Done! Output: {exe_path}')
    if exe_path.is_file():
        digest = file_sha256(exe_path)
        print(f'SHA-256: {digest}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
