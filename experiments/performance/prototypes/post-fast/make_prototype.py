"""Build the post-stage prototype in a copy of a feature-rebuild snapshot (or of another prototype):

1. post.py starts its last three steps at once: handoff.py blends, handoff.py faces and checkpart.py read only files
   that exist by then and write a file each (blends.json, faces.json, check.json), so they need not wait for each
   other. FEATURE_POST_PARALLEL=0 runs them one after the other, as before.
2. checkpart.py keeps its measurement of the reference (v0.5.16's STEP, which does not change between runs) in a cache
   folder (FEATURE_CHECK_CACHE, default check-cache/ beside checkpart.py), under
   the SHA-256 of the reference file, of the STL and of checkpart.py and frlib.py: the same file measured by the same
   code gives the same numbers, so a later run reads them instead of measuring again. 'seconds' then says how long the
   measurement took when it was made. FEATURE_CHECK_CACHE=off measures every time.

usage: python -I make_prototype.py <snapshot or prototype folder> <new prototype folder>
Writes <new>/feature-rebuild/ and <new>/post.patch.
"""
import difflib
import os
import shutil
import sys

POST_EDITS = [
    ("    _run([py, '-I', os.path.join(HERE, 'handoff.py'), 'blends',",
     "    together = os.environ.get('FEATURE_POST_PARALLEL', '1') != '0'   # the last three steps at once\n"
     "    started = []\n"
     "    _run_or_start = (lambda cmd, check=False: started.append(_start(cmd))) if together else _run\n"
     "    _run_or_start([py, '-I', os.path.join(HERE, 'handoff.py'), 'blends',"),
    ("    _run([py, '-I', os.path.join(HERE, 'handoff.py'), 'faces',",
     "    _run_or_start([py, '-I', os.path.join(HERE, 'handoff.py'), 'faces',"),
    ("    _run([py, '-I', os.path.join(HERE, 'checkpart.py'),",
     "    _run_or_start([py, '-I', os.path.join(HERE, 'checkpart.py'),"),
    ("\n\nif __name__ == '__main__':\n",
     "\n    for process in started:\n        process.wait()\n\n\nif __name__ == '__main__':\n"),
]
# the same three for the original post.py (no performance wrapper): subprocess.run
POST_EDITS_PLAIN = [(old.replace('    _run(', '    subprocess.run('), new.replace('if together else _run\n',
                                                                                 'if together else subprocess.run\n'))
                    for old, new in POST_EDITS[:3]] + POST_EDITS[3:]

START_HELPER = '''

def _start(cmd):
    """subprocess.Popen of a step (under harness/jobrun.py when PERF_JOBRUN names it, as _run does)."""
    jobrun = os.environ.get('PERF_JOBRUN')
    if jobrun:
        script = os.path.basename(cmd[2])
        here = os.environ.get('PERF_POST_DIR', '.')
        k = 0
        while os.path.exists(os.path.join(here, 'post.job-%s-%d.json' % (script, k))):
            k += 1
        open(os.path.join(here, 'post.job-%s-%d.json' % (script, k)), 'w').close()   # taken
        cmd = [cmd[0], '-I', jobrun, '--out', os.path.join(here, 'post.job-%s-%d.json' % (script, k)), '--tag', script,
               '--'] + list(cmd)
    return subprocess.Popen(cmd)

'''

CHECK_EDITS = [
    ("    for label, path in (('result', result), ('reference', reference)):\n"
     "        if path is None:\n"
     "            continue\n"
     "        t0 = time.perf_counter()\n",
     "    for label, path in (('result', result), ('reference', reference)):\n"
     "        if path is None:\n"
     "            continue\n"
     "        cached = _cached(label, path, stl, where)\n"
     "        if cached is not None:\n"
     "            report[label] = cached\n"
     "            fl.log('%s: %s (measured before: %s)' % (label, path, _cache_path(path, stl)))\n"
     "            continue\n"
     "        t0 = time.perf_counter()\n"),
    ("        report[label] = row\n",
     "        report[label] = row\n"
     "        if label == 'reference':\n"
     "            _keep(path, stl, row, where)\n"),
    ("\n\ndef main():\n",
     '''


CODE = [__file__.replace('\\\\', '/'), __file__.replace('\\\\', '/').rsplit('/', 1)[0] + '/frlib.py']


SHOWN = ('worst_vertices', 'worst_result_points')     # the only parts of a row that depend on --where


def _cache_path(path, stl):
    """the cache file of a reference measured against an STL by this code (None: no cache)."""
    folder = os.environ.get('FEATURE_CHECK_CACHE')
    if folder == 'off':
        return None
    if not folder:
        folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'check-cache')
    import hashlib
    key = hashlib.sha256()
    for p in [path, stl] + CODE:
        key.update(open(p, 'rb').read())
    return os.path.join(folder, key.hexdigest() + '.json')


def _cached(label, path, stl, shown):
    """the reference's row as a measurement listing `shown` worst places gives it: the lists of a measurement that
    listed at least as many, cut to `shown` (they come from one sort, so the shorter list is the longer one's start)."""
    if label != 'reference':
        return None
    where = _cache_path(path, stl)
    if where is None or not os.path.exists(where):
        return None
    kept = json.load(open(where))
    if kept['shown'] < shown:
        return None
    row = kept['row']
    for key in SHOWN:
        row[key] = row[key][:shown]
    return row


def _keep(path, stl, row, shown):
    where = _cache_path(path, stl)
    if where is None:
        return
    if os.path.exists(where) and json.load(open(where))['shown'] >= shown:
        return
    os.makedirs(os.path.dirname(where), exist_ok=True)
    temporary = where + '.%d' % os.getpid()
    json.dump({'shown': shown, 'row': fl.jsonable(row)}, open(temporary, 'w'), indent=1)
    os.replace(temporary, where)


def main():
'''),
    ("import json\nimport sys\nimport time\n", "import json\nimport os\nimport sys\nimport time\n"),
]


def read(path):
    raw = open(path, encoding='utf-8', newline='').read()
    crlf = chr(13) + chr(10)
    return raw.replace(crlf, chr(10)), (crlf if crlf in raw else chr(10))


def edit(path, edits, extra=None):
    text, nl = read(path)
    before = text
    for old, new in edits:
        if text.count(old) != 1:
            raise SystemExit('%s: expected one match of %r, found %d' % (path, old[:70], text.count(old)))
        text = text.replace(old, new)
    if extra:
        text = text.replace('\n\ndef main():', extra + '\ndef main():', 1)
    compile(text, path, 'exec')
    open(path, 'w', encoding='utf-8', newline=nl).write(text)
    return list(difflib.unified_diff(before.splitlines(True), text.splitlines(True),
                                     'feature-rebuild/' + os.path.basename(path), 'feature-rebuild/' + os.path.basename(path)))


def main():
    src, proto = (os.path.abspath(p) for p in sys.argv[1:3])
    if os.path.exists(proto):
        raise SystemExit('exists: ' + proto)
    shutil.copytree(src, proto)
    fr = os.path.join(proto, 'feature-rebuild')
    post = os.path.join(fr, 'post.py')
    wrapped = '_run(' in open(post, encoding='utf-8').read()
    patch = edit(post, POST_EDITS if wrapped else POST_EDITS_PLAIN, START_HELPER)
    patch += edit(os.path.join(fr, 'checkpart.py'), CHECK_EDITS)
    open(os.path.join(proto, 'post.patch'), 'w', encoding='utf-8', newline='\n').write(''.join(patch))
    print('prototype in %s' % proto)


if __name__ == '__main__':
    main()
