"""Merge the noise-stability work into a FlatFace tree (the live one, on the go), as v0.6.0-dev.

    python -I apply_noise_merge.py TARGET_ROOT [--check]

TARGET_ROOT is the project folder that holds flatface/ and tests/. With --check nothing is written: the script only says
whether every file it would change still holds what the work was made against, and what it would write.

What goes in (all from release/noise-stability, beside this script's folder):
- flatface/noise.py (new) and flatface/converter.py, rebuild_patches.py, rebuild_recognise.py, rebuild_repair.py from
  engine/: the noise model, the noise-aware grouping and recognition, hold_seam_end, mend_turns, the bend test;
- flatface/rebuild.py: the reopen rule (a safety net: it acts only where the reopen check would have failed) and
  VERSION 0.6.0-dev;
- tests/test_noise_stability.py (new) from engine/tests/, and tests/test_rebuild.py's rounded channel at 5 cylinder
  faces (its fillet along y = +12 is one face now, where it was two and a faceted strip).

Every file to be replaced must equal, line endings aside, engine-base/'s copy (what the work was made against), and
every new file must not exist yet; otherwise nothing is written. Each file keeps its own line endings.
"""
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent.parent          # release/noise-stability
ENGINE, BASE = HERE / 'engine', HERE / 'engine-base'
REPLACED = ['flatface/converter.py', 'flatface/rebuild_patches.py', 'flatface/rebuild_recognise.py',
            'flatface/rebuild_repair.py']
ADDED = ['flatface/noise.py', 'tests/test_noise_stability.py']

REOPEN_OLD = """            if abs(reopened['volume_mm3'] - metrics['volume_mm3']) > 1e-6 * metrics['volume_mm3'] + slack:
                raise ConversionError('the volume changed when the STEP was reopened')
            if not np.allclose(reopened['bounds_mm'], metrics['bounds_mm'], rtol=0, atol=1e-6 + widest):
"""
REOPEN_NEW = """            if abs(reopened['volume_mm3'] - metrics['volume_mm3']) > 1e-6 * metrics['volume_mm3'] + slack:
                # The file is what is delivered. When the reopened solid's volume is the nearer of the two to the STL's,
                # the solid in memory carried a face whose parameter domain was wrong, though valid to the kernel
                # (pikatinirail_lang from its 3MF, before rebuild_patches.mend_turns: a ring cylinder whose seam moved to
                # 45 degrees integrated as 72 instead of 159 mm2), and the reader, working the face out again from its
                # edges, got it right. The reopened solid is then judged as any other: against the STL, sample by
                # sample, below. A safety net: an accepted result never comes this way, and no known part needs it.
                source_volume = data['stages']['source']['volume_mm3']
                if not abs(reopened['volume_mm3'] - source_volume) < abs(metrics['volume_mm3'] - source_volume):
                    raise ConversionError('the volume changed when the STEP was reopened')
                notes.append(f"The solid in memory measured {metrics['volume_mm3']:.3f} mm3 and the STEP reopens at "
                             f"{reopened['volume_mm3']:.3f} mm3, nearer the STL's {source_volume:.3f}: the reopened "
                             'solid is the one judged and kept.')
            elif not np.allclose(reopened['bounds_mm'], metrics['bounds_mm'], rtol=0, atol=1e-6 + widest):
"""
VERSION_OLD, VERSION_NEW = "VERSION = '0.5.17-dev'\n", "VERSION = '0.6.0-dev'\n"
CHANNEL_OLD = """            'rounded channel that runs out through a free-form end': (channel.edges('|X and >Z').fillet(1.0),
                                                                     {'cylinder': 6}, 3, 150),
"""
CHANNEL_NEW = """            # one face per fillet: the one along y = +12 was two faces and a faceted strip before the noise work
            'rounded channel that runs out through a free-form end': (channel.edges('|X and >Z').fillet(1.0),
                                                                     {'cylinder': 5}, 3, 150),
"""


def text_of(path):
    """The file's text with plain newlines, and whether it uses CRLF."""
    raw = path.read_bytes()
    return raw.decode('utf-8').replace('\r\n', '\n'), b'\r\n' in raw


def as_bytes(text, crlf):
    return (text.replace('\n', '\r\n') if crlf else text).encode('utf-8')


def edited(text, pairs, name):
    for old, new in pairs:
        if text.count(old) != 1:
            raise SystemExit(f'{name}: the text to change is not there once ({old.splitlines()[0].strip()[:60]}...)')
        text = text.replace(old, new)
    return text


def main():
    target = pathlib.Path(sys.argv[1]).resolve()
    check = '--check' in sys.argv[2:]
    writes, problems = {}, []
    for name in REPLACED:
        live, crlf = text_of(target / name)
        base, _ = text_of(BASE / name)
        if live != base:
            problems.append(f'{name} has changed since the work was made: merge it by hand')
            continue
        new, _ = text_of(ENGINE / name)
        writes[name] = as_bytes(new, crlf)
    for name in ADDED:
        if (target / name).exists():
            problems.append(f'{name} exists already')
            continue
        writes[name] = (ENGINE / name).read_bytes()
    for name, pairs in (('flatface/rebuild.py', [(REOPEN_OLD, REOPEN_NEW), (VERSION_OLD, VERSION_NEW)]),
                        ('tests/test_rebuild.py', [(CHANNEL_OLD, CHANNEL_NEW)])):
        live, crlf = text_of(target / name)
        try:
            writes[name] = as_bytes(edited(live, pairs, name), crlf)
        except SystemExit as error:
            problems.append(str(error))
    if problems:
        print('NOT MERGED:')
        for problem in problems:
            print(' -', problem)
        return 1
    for name, data in writes.items():
        before = (target / name).stat().st_size if (target / name).exists() else 0
        print(f"{'would write' if check else 'writing'} {name}: {before} -> {len(data)} bytes")
        if not check:
            (target / name).write_bytes(data)
    print('check passed: every file holds what the work was made against' if check else 'merged: v0.6.0-dev')
    return 0


if __name__ == '__main__':
    sys.exit(main())
