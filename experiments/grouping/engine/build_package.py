"""build_package.py: copy the grouping pass's modules from the experiment folder into engine/flatface/grouping/ as a
package (imports made relative, sys.path tweaks dropped). The engine-only files (merge.py, margins.py, __init__.py)
are written by hand and are not touched here."""
import ast
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(HERE)
OUT = os.path.join(HERE, 'flatface', 'grouping')
MODULES = ['grouping_pass', 'freeform', 'curves', 'surgery', 'split', 'regions', 'patchdata', 'brep_index', 'process']
NAMES = '|'.join(MODULES)


def rewrite(text):
    out = []
    for line in text.splitlines(keepends=True):
        if re.match(r'\s*sys\.path\.insert\(0, os\.path\.dirname\(os\.path\.abspath\(__file__\)\)\)', line):
            continue
        line = re.sub(r'^(\s*)import (%s) as (\w+)' % NAMES, r'\1from . import \2 as \3', line)
        line = re.sub(r'^(\s*)import (%s)(\s*(#.*)?)$' % NAMES, r'\1from . import \2\3', line)
        line = re.sub(r'^(\s*)from (%s) import' % NAMES, r'\1from .\2 import', line)
        out.append(line)
    return ''.join(out)


def main():
    os.makedirs(OUT, exist_ok=True)
    for name in MODULES:
        text = open(os.path.join(SRC, name + '.py'), encoding='utf-8').read()
        new = rewrite(text)
        ast.parse(new)
        left = [l for l in new.splitlines() if re.match(r'\s*(import|from) (%s)\b' % NAMES, l)]
        if left:
            sys.exit('%s: imports left absolute: %s' % (name, left))
        with open(os.path.join(OUT, name + '.py'), 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(new)
        print('%-16s %5d lines' % (name, new.count('\n')))


if __name__ == '__main__':
    main()
