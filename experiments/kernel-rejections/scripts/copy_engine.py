"""Copy an engine folder without bytecode, then optionally lay other folders' files over it.

    python -I -B copy_engine.py SOURCE DESTINATION [OVERLAY ...]

DESTINATION must not exist. Files keep fresh dates (no copystat: Windows' temp cleanup goes by age). Each OVERLAY's
files replace or join DESTINATION's, so an engine copy that holds only the package (flatface/ and the top-level
modules) can borrow scripts/, tests/ and examples/ from a full copy.
"""
import shutil
import sys
from pathlib import Path


def copy_tree(source, destination):
    for path in sorted(source.rglob('*')):
        if '__pycache__' in path.parts or path.suffix == '.pyc':
            continue
        target = destination / path.relative_to(source)
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)


def main(source, destination, *overlays):
    source, destination = Path(source), Path(destination)
    if destination.exists():
        raise SystemExit(f'{destination} exists already')
    copy_tree(source, destination)
    for overlay in overlays:
        copy_tree(Path(overlay), destination)
    print(f'{destination}: {sum(1 for p in destination.rglob("*") if p.is_file())} files')


if __name__ == '__main__':
    main(*sys.argv[1:])
