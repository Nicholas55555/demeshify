"""Build the block-pool prototype: a runnable copy of a feature-rebuild snapshot (harness/snapshot_feature.py, or
another prototype's folder) whose blocks.py runs the blocks on long-lived workers (blockpool.py).

usage: python -I make_prototype.py <snapshot or prototype folder> <new prototype folder>
Writes <new>/feature-rebuild/ (blocks.py changed, blockpool.py added) and <new>/blocks.patch (unified diff).
FEATURE_BLOCK_POOL=0 runs the copy as the original (one process per block); FEATURE_BLOCK_REUSE=0 keeps the pool
but carves every block of the second wave again.
"""
import difflib
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

EDITS = [
    ('import frlib as fl  # noqa: E402\nimport geom  # noqa: E402\n',
     'import frlib as fl  # noqa: E402\nimport geom  # noqa: E402\nimport blockpool  # noqa: E402\n\n'
     "POOL = os.environ.get('FEATURE_BLOCK_POOL', '1') != '0'     # long-lived block workers (blockpool.py)\n"
     "REUSE = os.environ.get('FEATURE_BLOCK_REUSE', '1') != '0'   # second-wave blocks no blend comes near keep the first wave's\n"),
    ("        pending = [k for k in range(len(blocks)) if k not in replaced]\n        for rnd in range(3):\n",
     "        pending = [k for k in range(len(blocks)) if k not in replaced]\n"
     "        reuse = []\n"
     "        if POOL and REUSE and first_path is not None:\n"
     "            stl_v, stl_t = fl.read_stl(stl)\n"
     "            quiet = blockpool.no_blend_near(blocks, base['design'], stl_v, stl_t)\n"
     "            reuse = [k for k in pending if quiet[k]]\n"
     "            wn['reused_from_first_wave'] = len(reuse)\n"
     "        for rnd in range(3):\n"),
    ("                for k, code, secs, peak in ex.map(build, pending):\n",
     "                for k, code, secs, peak in (blockpool.run_round(tag, state, pending, bdir, jobs, tools, rnd,\n"
     "                                                                 reuse if rnd == 0 else ())\n"
     "                                            if POOL else ex.map(build, pending)):\n"),
    ("    if sys.argv[1] == '--worker':\n        worker(sys.argv[2], int(sys.argv[3]), sys.argv[4])\n",
     "    if sys.argv[1] == '--worker':\n        worker(sys.argv[2], int(sys.argv[3]), sys.argv[4])\n"
     "    elif sys.argv[1] == '--serve':\n        blockpool.serve(*sys.argv[2:7])\n"),
]


def read(path):
    raw = open(path, encoding='utf-8', newline='').read()
    crlf = chr(13) + chr(10)
    return raw.replace(crlf, chr(10)), (crlf if crlf in raw else chr(10))


def main():
    src, proto = (os.path.abspath(p) for p in sys.argv[1:3])
    if os.path.exists(proto):
        raise SystemExit('exists: ' + proto)
    shutil.copytree(src, proto)
    fr = os.path.join(proto, 'feature-rebuild')
    shutil.copyfile(os.path.join(HERE, 'blockpool.py'), os.path.join(fr, 'blockpool.py'))
    path = os.path.join(fr, 'blocks.py')
    text, nl = read(path)
    before = text
    for old, new in EDITS:
        if text.count(old) != 1:
            raise SystemExit('blocks.py: expected one match of %r, found %d' % (old[:60], text.count(old)))
        text = text.replace(old, new)
    compile(text, path, 'exec')
    open(path, 'w', encoding='utf-8', newline=nl).write(text)
    patch = list(difflib.unified_diff(before.splitlines(True), text.splitlines(True),
                                      'feature-rebuild/blocks.py', 'feature-rebuild/blocks.py'))
    patch += difflib.unified_diff([], open(os.path.join(HERE, 'blockpool.py'), encoding='utf-8').read().splitlines(True),
                                  '/dev/null', 'feature-rebuild/blockpool.py')
    open(os.path.join(proto, 'blocks.patch'), 'w', encoding='utf-8', newline='\n').write(''.join(patch))
    print('prototype in %s' % proto)


if __name__ == '__main__':
    main()
