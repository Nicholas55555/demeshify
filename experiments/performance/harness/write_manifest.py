"""Write MANIFEST.txt: the files of this folder that go into the repository, one path per line, relative to it.

Every file except local/ (run outputs and copies of the profiled code, made from the test models), Python caches,
and anything else that is not code or text. It stops, writing nothing, if a file it would list holds an absolute
path of a machine (a drive letter, or a Users or home folder).

usage: python -I -B harness/write_manifest.py
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PERF = os.path.dirname(HERE)
LEFT_OUT_FOLDERS = {'local', '__pycache__', '.git'}
SHIPPED = {'.py', '.sh', '.md', '.patch', '.sha256', '.txt', '.rs', ''}   # '' for .gitignore
ABSOLUTE = re.compile(r'\b[A-Za-z]:[\\/]|[\\/](Users|home)[\\/]')


def listed():
    out = []
    for root, folders, files in os.walk(PERF):
        folders[:] = sorted(f for f in folders if f not in LEFT_OUT_FOLDERS)
        for name in sorted(files):
            path = os.path.join(root, name)
            if os.path.splitext(name)[1] in SHIPPED and not name.endswith('.pyc'):
                out.append(os.path.relpath(path, PERF).replace(os.sep, '/'))
    return sorted(set(out) | {'MANIFEST.txt'})


def main():
    paths = listed()
    problems = []
    for rel in paths:
        full = os.path.join(PERF, rel)
        if rel == 'MANIFEST.txt' and not os.path.exists(full):
            continue
        for number, line in enumerate(open(full, encoding='utf-8', errors='replace'), 1):
            if ABSOLUTE.search(line):
                problems.append('%s:%d: %s' % (rel, number, line.strip()[:100]))
    if problems:
        print('not written: absolute paths in\n' + '\n'.join(problems))
        sys.exit(1)
    with open(os.path.join(PERF, 'MANIFEST.txt'), 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(paths) + '\n')
    print('MANIFEST.txt: %d files' % len(paths))


if __name__ == '__main__':
    main()
