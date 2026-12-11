"""Collect the licence texts of the Rust code compiled into flatface/_native into docs/third_party_licenses/rust.

usage: python scripts/rust_licenses.py [--cargo PATH] [--check]

Every crate of native/Cargo.lock that the kernels link or build with gets a folder <name>-<version> with the
licence files it ships; INDEX.txt lists each crate with the licence expression its Cargo.toml declares. The Rust
standard library, linked in statically, is covered by the toolchain's own MIT and Apache-2.0 texts. --check only
reports whether the folder matches Cargo.lock.
"""
import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CRATE = ROOT / 'native'
TARGET = ROOT / 'docs' / 'third_party_licenses' / 'rust'
NAMES = ('LICENSE', 'LICENCE', 'COPYING', 'NOTICE', 'COPYRIGHT', 'UNLICENSE')


def cargo_path(given):
    for candidate in (given, shutil.which('cargo'), str(Path.home() / '.cargo' / 'bin' / 'cargo')):
        if candidate and (Path(candidate).exists() or Path(candidate + '.exe').exists()):
            return candidate
    raise SystemExit('No Rust toolchain found: install it from https://rustup.rs or pass --cargo.')


def crates(cargo):
    """(name, version, licence, source folder) of every crate the kernels link or build with."""
    used = set()
    tree = subprocess.run([cargo, 'tree', '-e', 'normal,build', '--prefix', 'none', '--no-dedupe', '--locked',
                           '--manifest-path', str(CRATE / 'Cargo.toml')], check=True, capture_output=True, text=True)
    for line in tree.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].startswith('v'):
            used.add((parts[0], parts[1][1:]))
    metadata = json.loads(subprocess.run([cargo, 'metadata', '--format-version', '1', '--locked', '--manifest-path',
                                          str(CRATE / 'Cargo.toml')], check=True, capture_output=True, text=True).stdout)
    found = []
    for package in metadata['packages']:
        key = (package['name'], package['version'])
        if key in used and package['source']:
            found.append((*key, package.get('license') or package.get('license_file') or 'not declared',
                          Path(package['manifest_path']).parent))
    return sorted(found)


def toolchain_licences(cargo):
    sysroot = Path(subprocess.run([str(Path(cargo).with_name('rustc')), '--print', 'sysroot'], check=True,
                                  capture_output=True, text=True).stdout.strip())
    folder = sysroot / 'share' / 'doc' / 'rust' / 'licenses'
    return {name: folder / name for name in ('MIT.txt', 'Apache-2.0.txt')}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--cargo')
    parser.add_argument('--check', action='store_true')
    arguments = parser.parse_args()
    cargo = cargo_path(arguments.cargo)
    listed = crates(cargo)
    wanted = {f'{name}-{version}' for name, version, _, _ in listed}
    if arguments.check:
        present = {path.name for path in TARGET.iterdir() if path.is_dir()} if TARGET.is_dir() else set()
        if present != wanted:
            print(f'docs/third_party_licenses/rust does not match native/Cargo.lock: missing {sorted(wanted - present)}, '
                  f'extra {sorted(present - wanted)}; run python scripts/rust_licenses.py')
            return 1
        print(f'docs/third_party_licenses/rust matches native/Cargo.lock ({len(wanted)} crates)')
        return 0
    if TARGET.exists():
        shutil.rmtree(TARGET)
    TARGET.mkdir(parents=True)
    lines = ['Rust code compiled into flatface/_native (Demeshify\'s compiled kernels)', '',
             'Rust standard library, linked statically: MIT OR Apache-2.0 (Rust-std-MIT.txt, Rust-std-Apache-2.0.txt).',
             'https://www.rust-lang.org/policies/licenses', '', 'Crates (name, version, licence as declared, files):']
    for name, path in toolchain_licences(cargo).items():
        shutil.copyfile(path, TARGET / f'Rust-std-{name}')
    for name, version, licence, source in listed:
        folder = TARGET / f'{name}-{version}'
        folder.mkdir()
        copied = []
        for path in sorted(source.iterdir()):
            if path.is_file() and path.name.upper().startswith(NAMES):
                shutil.copyfile(path, folder / path.name)
                copied.append(path.name)
        if not copied:
            (folder / 'LICENSE-DECLARED.txt').write_text(
                f'{name} {version} ships no licence file. Its Cargo.toml declares: {licence}.\n'
                'The standard texts are in ../Rust-std-MIT.txt and ../Rust-std-Apache-2.0.txt.\n', encoding='utf-8')
            copied.append('LICENSE-DECLARED.txt')
        lines.append(f'  {name} {version}  {licence}  {", ".join(copied)}')
    (TARGET / 'INDEX.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(f'{len(listed)} crates written to {TARGET.relative_to(ROOT)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
