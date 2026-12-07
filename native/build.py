"""Build the bundled Wayland bridge with installed system libraries, without downloads."""
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent


def build():
    files = [ROOT / 'maw_wayland.c', Path(__file__).resolve(), *sorted((ROOT / 'protocols').glob('*.xml'))]
    digest = hashlib.sha256(b''.join(p.read_bytes() for p in files)).hexdigest()[:16]
    directory = ROOT / '.build'
    target = directory / f'libmaw-wayland-{digest}.so'
    if target.exists():
        return target
    for command in ('cc', 'pkg-config', 'wayland-scanner'):
        if not shutil.which(command):
            raise RuntimeError(f'Native Wayland support needs {command}; install the C/Wayland development tools.')
    directory.mkdir(exist_ok=True)
    try:
        flags = shlex.split(subprocess.check_output(
            ['pkg-config', '--cflags', '--libs', 'wayland-client', 'xkbcommon'], text=True, stderr=subprocess.PIPE))
        with tempfile.TemporaryDirectory(dir=directory) as temporary:
            staging = Path(temporary)
            sources = [str(ROOT / 'maw_wayland.c')]
            for xml in files[2:]:
                header = staging / f'{xml.stem}-client.h'
                source = staging / f'{xml.stem}-protocol.c'
                for mode, output in [('client-header', header), ('private-code', source)]:
                    subprocess.run(['wayland-scanner', mode, str(xml), str(output)], check=True, capture_output=True)
                sources.append(str(source))
            result = staging / 'bridge.so'
            subprocess.run(['cc', '-std=c11', '-O2', '-fPIC', '-shared', '-Wall', '-Wextra',
                            '-Werror', '-Wno-unused-parameter', f'-I{staging}', *sources,
                            '-o', str(result), *flags], check=True, capture_output=True)
            os.replace(result, target)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError('Could not build native Wayland support: ' + exc.stderr.decode(errors='replace')) from exc
    return target


if __name__ == '__main__':
    print(build())
