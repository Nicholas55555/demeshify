"""Copy the feature-rebuild route's scripts (and ../bicubic) into a snapshot folder that the profiler can run without
touching the worker's own folder, and make two changes to the copy only:

1. batch.py's ROOT (the package root: the venv's python and the working folder of every stage) comes from
   PERF_PACKAGE_ROOT, since the copy sits two folders deeper than the original.
2. Every process batch.run starts (the stages, the block workers, the blend-fit workers, the splice) and every
   process post.py starts runs under harness/jobrun.py when PERF_JOBRUN names it: its CPU, process count and peak
   memory are written beside its log as <log>.job-<script>-<n>.json. Without PERF_JOBRUN the copy runs as the
   original.

usage: python -I snapshot_feature.py <feature-rebuild folder> <snapshot folder>
Writes <snapshot>/feature-rebuild/*.py, <snapshot>/bicubic/*.py and <snapshot>/SOURCE.sha256 (the originals' hashes).
"""
import hashlib
import os
import shutil
import sys

RUN_PATCH = '''
def _job_wrapped(cmd, log):
    """the command under harness/jobrun.py (performance profiling), its facts beside the log."""
    jobrun = os.environ.get('PERF_JOBRUN')
    if not jobrun:
        return cmd
    script = os.path.basename(cmd[2]) if len(cmd) > 2 else 'cmd'
    k = 0
    while os.path.exists('%s.job-%s-%d.json' % (log, script, k)):
        k += 1
    return [PY, '-I', jobrun, '--out', '%s.job-%s-%d.json' % (log, script, k), '--tag', script, '--'] + list(cmd)


def run(cmd, log, timeout):
    cmd = _job_wrapped(cmd, log)
'''

POST_PATCH = '''

def _run(cmd, check=False):
    """subprocess.run, under harness/jobrun.py when PERF_JOBRUN names it (performance profiling)."""
    jobrun = os.environ.get('PERF_JOBRUN')
    if jobrun:
        script = os.path.basename(cmd[2])
        here = os.environ.get('PERF_POST_DIR', '.')
        k = 0
        while os.path.exists(os.path.join(here, 'post.job-%s-%d.json' % (script, k))):
            k += 1
        cmd = [cmd[0], '-I', jobrun, '--out', os.path.join(here, 'post.job-%s-%d.json' % (script, k)), '--tag', script,
               '--'] + list(cmd)
    return subprocess.run(cmd, check=check)

'''


def sha(path):
    return hashlib.sha256(open(path, 'rb').read()).hexdigest()


def read_text(path):
    raw = open(path, encoding='utf-8', newline='').read()
    crlf = chr(13) + chr(10)
    return raw.replace(crlf, chr(10)), (crlf if crlf in raw else chr(10))


def write_text(path, text, nl):
    open(path, 'w', encoding='utf-8', newline=nl).write(text)


def main():
    src, dst = sys.argv[1:3]
    src = os.path.abspath(src)
    fr, bi = os.path.join(dst, 'feature-rebuild'), os.path.join(dst, 'bicubic')
    os.makedirs(fr, exist_ok=False)
    os.makedirs(bi)
    lines = []
    for folder, out in ((src, fr), (os.path.join(src, '..', 'bicubic'), bi)):
        for name in sorted(os.listdir(folder)):
            p = os.path.join(folder, name)
            if name.endswith(('.py', '.ps1', '.sh')) and os.path.isfile(p):
                shutil.copyfile(p, os.path.join(out, name))
                lines.append('%s  %s/%s' % (sha(p), os.path.basename(out), name))
    open(os.path.join(dst, 'SOURCE.sha256'), 'w').write('\n'.join(lines) + '\n')
    b = os.path.join(fr, 'batch.py')
    text, nl_b = read_text(b)
    old_root = "ROOT = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))"
    assert text.count(old_root) == 1
    text = text.replace(old_root, "ROOT = os.environ.get('PERF_PACKAGE_ROOT') or os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))")
    old_run = '\ndef run(cmd, log, timeout):\n'
    assert text.count(old_run) == 1
    text = text.replace(old_run, RUN_PATCH)
    write_text(b, text, nl_b)
    p = os.path.join(fr, 'post.py')
    text, nl_p = read_text(p)
    n = text.count('subprocess.run(')
    text = text.replace('subprocess.run(', '_run(')
    text = text.replace('\n\ndef main():', POST_PATCH + '\ndef main():', 1)
    text = text.replace("    d, stl, v516, name = sys.argv[1:5]\n",
                        "    d, stl, v516, name = sys.argv[1:5]\n    os.environ['PERF_POST_DIR'] = d\n", 1)
    write_text(p, text, nl_p)
    for f in (b, p):
        compile(open(f, encoding='utf-8').read(), f, 'exec')
    print('snapshot of %d files in %s; post.py: %d subprocess calls wrapped' % (len(lines), dst, n))


if __name__ == '__main__':
    main()
