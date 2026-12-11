"""Build the splice prototype: splice.py's booleans built once instead of twice.

OpenCascade's two-shape constructors (BRepAlgoAPI_Cut(a, b), BRepAlgoAPI_Common(a, b)) run the boolean at once. splice.py
then sets the fuzzy value and calls Build() again, so every cut and common there is worked out twice and the first,
non-fuzzy result is thrown away: the two disagreement cuts (v0.5.16 - features, features - v0.5.16) and, for every box
in every attempt and round, the cut of the body and the common of v0.5.16's body. Here each is made with the default
constructor, given its argument, tool and fuzzy value, and built once.

Not the same by construction: OpenCascade's booleans may raise the tolerances of their arguments' edges and vertices
(the default, destructive mode), so the second build of the original starts from arguments the first build may have
changed, and those arguments (the feature body, v0.5.16's body) are used again for every box. Whether the spliced solid
comes out the same is measured (compare the hybrid STEP files); FEATURE_SPLICE_ONCE=0 gives the original.

usage: python -I make_prototype.py <snapshot or prototype folder> <new prototype folder>
Writes <new>/feature-rebuild/ and <new>/splice.patch.
"""
import difflib
import os
import shutil
import sys

HELPER = '''

ONCE = os.environ.get('FEATURE_SPLICE_ONCE', '1') != '0'   # each boolean built once (the two-shape constructor builds)


def _boolean(cls, a, b):
    """cls(a, b) with the fuzzy value. The two-shape constructor builds at once, so setting the fuzzy value after it
    and building again did the work twice; here it is built once (ONCE), else as before."""
    if not ONCE:
        op = cls(a, b)
        op.SetFuzzyValue(FUZZY)
        op.Build()
        return op
    op = cls()
    op.SetArguments(fl.shape_list([a]))
    op.SetTools(fl.shape_list([b]))
    op.SetFuzzyValue(FUZZY)
    op.Build()
    return op
'''

EDITS = [
    ("FUZZY = 1e-3\n", "FUZZY = 1e-3\n" + HELPER),
    ("                cut = BRepAlgoAPI_Cut(a_, b_)\n"
     "                cut.SetFuzzyValue(FUZZY)\n"
     "                cut.Build()\n",
     "                cut = _boolean(BRepAlgoAPI_Cut, a_, b_)\n"),
    ("                cut = BRepAlgoAPI_Cut(shape, box)\n"
     "                cut.SetFuzzyValue(FUZZY)\n"
     "                cut.Build()\n",
     "                cut = _boolean(BRepAlgoAPI_Cut, shape, box)\n"),
    ("                com = BRepAlgoAPI_Common(ref, box)\n"
     "                com.SetFuzzyValue(FUZZY)\n"
     "                com.Build()\n",
     "                com = _boolean(BRepAlgoAPI_Common, ref, box)\n"),
    ("import json\nimport sys\nimport time\n", "import json\nimport os\nimport sys\nimport time\n"),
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
    path = os.path.join(proto, 'feature-rebuild', 'splice.py')
    text, nl = read(path)
    before = text
    for old, new in EDITS:
        if text.count(old) != 1:
            raise SystemExit('splice.py: expected one match of %r, found %d' % (old[:60], text.count(old)))
        text = text.replace(old, new)
    compile(text, path, 'exec')
    open(path, 'w', encoding='utf-8', newline=nl).write(text)
    patch = difflib.unified_diff(before.splitlines(True), text.splitlines(True), 'feature-rebuild/splice.py',
                                 'feature-rebuild/splice.py')
    open(os.path.join(proto, 'splice.patch'), 'w', encoding='utf-8', newline='\n').write(''.join(patch))
    print('prototype in %s' % proto)


if __name__ == '__main__':
    main()
