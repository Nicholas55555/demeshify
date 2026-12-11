"""Build the compiled kernels (native/, in Rust) and put them where `import flatface._native` finds them.

usage: python scripts/build_native.py [--cargo PATH] [--check]

Run it with the Python the engine runs on: the kernels are built for that interpreter. It needs a Rust toolchain
(https://rustup.rs). Without the kernels the engine still runs, on its NumPy routes; with them it gives the same
faces, sooner. --check builds nothing and says whether flatface/_native is there and loads.
"""
import argparse
import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CRATE = ROOT / 'native'
LIBRARY = {'win32': '_native.dll', 'darwin': 'lib_native.dylib'}.get(sys.platform, 'lib_native.so')


def cargo_path(given):
    for candidate in (given, shutil.which('cargo'), str(Path.home() / '.cargo' / 'bin' / 'cargo')):
        if candidate and (Path(candidate).exists() or Path(candidate + '.exe').exists()):
            return candidate
    raise SystemExit('No Rust toolchain found: install it from https://rustup.rs or pass --cargo.')


def target():
    return ROOT / 'flatface' / ('_native' + sysconfig.get_config_var('EXT_SUFFIX'))


def check():
    sys.path.insert(0, str(ROOT))
    try:
        from flatface import _native
    except ImportError as exc:
        print(f'flatface/_native does not load: {exc}')
        return 1
    print(f'flatface/_native {_native.__version__} loads from {_native.__file__}; {_native.threads()} threads')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--cargo')
    parser.add_argument('--check', action='store_true')
    arguments = parser.parse_args()
    if arguments.check:
        return check()
    cargo = cargo_path(arguments.cargo)
    environment = {**os.environ, 'PYO3_PYTHON': sys.executable}
    command = [cargo, 'build', '--release', '--locked', '--manifest-path', str(CRATE / 'Cargo.toml')]
    print(' '.join(command), flush=True)
    subprocess.run(command, check=True, env=environment)
    built = CRATE / 'target' / 'release' / LIBRARY
    pending = target().with_name(target().name + '.incomplete')
    shutil.copyfile(built, pending)
    os.replace(pending, target())
    print(f'{built.name} -> {target().relative_to(ROOT)}', flush=True)
    return check()


if __name__ == '__main__':
    sys.exit(main())
