"""Build the blend-fit prototype as a runnable copy of a feature-rebuild snapshot (harness/snapshot_feature.py):

1. blendfit.fit_radius solves the spine points of all the blend vertices of a trial radius at once (fastspine.py;
   the same floating-point results). FEATURE_FAST_FIT=0 gives the original one-point-at-a-time loop.
2. blendfit_par.py hands the edges out on demand instead of every n-th edge to worker n: each worker takes the next
   edge not yet taken (a claim file made with O_EXCL), heaviest first (blend vertices x surface pairs), so no worker
   is left with several slow edges while the others wait. The merged JSON is the same: rows are sorted by edge.
   Without --claims, blendfit.py works through its edges in edge order, as before.

usage: python -I make_prototype.py <snapshot folder> <prototype folder>
Writes <prototype>/feature-rebuild/ (the snapshot's scripts with the two changes, plus fastspine.py),
<prototype>/bicubic/ and <prototype>/blendfit.patch (the change to the original scripts, as a unified diff).
"""
import difflib
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

FIT_RADIUS_OLD = 'def fit_radius(points, si, sj, signs, convex, r0):\n    """least-squares rolling-ball radius for blend vertices between surfaces si, sj."""\n'
FIT_RADIUS_NEW = '''def fit_radius(points, si, sj, signs, convex, r0):
    """least-squares rolling-ball radius for blend vertices between surfaces si, sj."""
    if FAST_FIT:
        return fastspine.fit_radius(points, si, sj, signs, convex, r0)
    return fit_radius_one_by_one(points, si, sj, signs, convex, r0)


def fit_radius_one_by_one(points, si, sj, signs, convex, r0):
    """fit_radius as before: each vertex's spine point on its own (the reference for fastspine)."""
'''

IMPORT_OLD = 'from blendfind import classify_triangles, load_surfaces  # noqa: E402\n'
IMPORT_NEW = '''from blendfind import classify_triangles, load_surfaces  # noqa: E402
import os  # noqa: E402
import fastspine  # noqa: E402

FAST_FIT = __import__('os').environ.get('FEATURE_FAST_FIT', '1') != '0'   # the spine solve for all vertices at once
'''

PART_OLD = '''    if '--part' in sys.argv:
        part_i, part_n = map(int, sys.argv[sys.argv.index('--part') + 1].split('/'))
'''
PART_NEW = '''    if '--part' in sys.argv:
        part_i, part_n = map(int, sys.argv[sys.argv.index('--part') + 1].split('/'))
    claims = sys.argv[sys.argv.index('--claims') + 1] if '--claims' in sys.argv else None   # blendfit_par.py
'''

LOOP_OLD = '''    rows = []
    for k, e in enumerate(edges):
        if k % part_n != part_i:
            continue
'''
LOOP_NEW = '''    rows = []
    order = range(len(edges))
    if claims:
        # the workers take the edges on demand, heaviest first: the blend vertices an edge fits, times its pairs
        def weight(k):
            e = edges[k]
            if not (e['stl_distance'].max() > BLENDED and min(e['surfaces']) >= 0):
                return 0
            pairs = 1 + len(tangent_nb.get(e['faces'][0], ())) + len(tangent_nb.get(e['faces'][1], ()))
            return min(int(((near == k) & (ndist <= NEAR_EDGE)).sum()), 120) * pairs
        order = sorted(range(len(edges)), key=lambda k: (-weight(k), k))

    def take_edge(k):
        if not claims:
            return k % part_n == part_i
        try:
            os.close(os.open(os.path.join(claims, str(k)), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except FileExistsError:
            return False
    for k in order:
        e = edges[k]
        if not take_edge(k):
            continue
'''

PAR_OLD = '''    def one(i):
        part = '%s.part%d' % (out, i)
'''
PAR_NEW = '''    claims = out + '.claims'                 # one empty file per edge taken (blendfit.py --claims)
    on_demand = os.environ.get('FEATURE_FIT_CLAIMS', '1') != '0'   # else every n-th edge to worker n, as before
    if os.path.isdir(claims):
        shutil.rmtree(claims)
    if on_demand:
        os.makedirs(claims)

    def one(i):
        part = '%s.part%d' % (out, i)
'''
PAR_CMD_OLD = "'--part', '%d/%d' % (i, jobs)], log, 3000)"
PAR_CMD_NEW = "'--part', '%d/%d' % (i, jobs)] + (['--claims', claims] if on_demand else []), log, 3000)"
PAR_END_OLD = "    print('merged %d edges from %d workers in %.1f s' % (len(rows), jobs, time.perf_counter() - t0))\n"
PAR_END_NEW = ("    shutil.rmtree(claims, ignore_errors=True)\n"
               "    print('merged %d edges from %d workers in %.1f s' % (len(rows), jobs, time.perf_counter() - t0))\n")


TOANALYTIC_IMPORT_OLD = 'from blendfit import face_surface_index, uv_normal  # noqa: E402\n'
TOANALYTIC_IMPORT_NEW = '''from blendfit import face_surface_index, uv_normal  # noqa: E402
import fastspine  # noqa: E402

FAST_SPINE = __import__('os').environ.get('FEATURE_FAST_FIT', '1') != '0'   # a face's samples' spine points at once
'''
TOANALYTIC_LOOP_OLD = '''                cs, res = [], []
                for p in pts:
                    c = geom.spine_point(p, sa, sb, ta, tb)
                    if c is None:
                        break
                    cs.append(c)
                    res.append(np.linalg.norm(p - c) - r)
                if len(cs) < len(pts):
                    continue
'''
TOANALYTIC_LOOP_NEW = '''                if FAST_SPINE and len(pts):
                    cs, dead = fastspine.spine_points(pts, sa, sb, ta, tb, return_dead=True)
                    if dead.any():
                        continue            # a sample without a spine point: as the loop below breaks off there
                    res = np.linalg.norm(pts - cs, axis=1) - r
                else:
                    cs, res = [], []
                    for p in pts:
                        c = geom.spine_point(p, sa, sb, ta, tb)
                        if c is None:
                            break
                        cs.append(c)
                        res.append(np.linalg.norm(p - c) - r)
                    if len(cs) < len(pts):
                        continue
'''


def read(path):
    raw = open(path, encoding='utf-8', newline='').read()
    crlf = chr(13) + chr(10)
    return raw.replace(crlf, chr(10)), (crlf if crlf in raw else chr(10))


def replace_once(text, old, new, what):
    if text.count(old) != 1:
        raise SystemExit('%s: expected one match, found %d' % (what, text.count(old)))
    return text.replace(old, new)


def main():
    snap, proto = (os.path.abspath(p) for p in sys.argv[1:3])
    if os.path.exists(proto):
        raise SystemExit('exists: ' + proto)
    shutil.copytree(snap, proto)
    fr = os.path.join(proto, 'feature-rebuild')
    shutil.copyfile(os.path.join(HERE, 'fastspine.py'), os.path.join(fr, 'fastspine.py'))
    patches = []
    for name, edits in (('blendfit.py', [(IMPORT_OLD, IMPORT_NEW), (FIT_RADIUS_OLD, FIT_RADIUS_NEW), (PART_OLD, PART_NEW),
                                         (LOOP_OLD, LOOP_NEW)]),
                        ('blendfit_par.py', [(PAR_OLD, PAR_NEW), (PAR_CMD_OLD, PAR_CMD_NEW), (PAR_END_OLD, PAR_END_NEW),
                                             ('import os\n', 'import os\nimport shutil\n')]),
                        ('toanalytic.py', [(TOANALYTIC_IMPORT_OLD, TOANALYTIC_IMPORT_NEW),
                                           (TOANALYTIC_LOOP_OLD, TOANALYTIC_LOOP_NEW)])):
        path = os.path.join(fr, name)
        text, nl = read(path)
        before = text
        for old, new in edits:
            text = replace_once(text, old, new, name)
        compile(text, path, 'exec')
        open(path, 'w', encoding='utf-8', newline=nl).write(text)
        patches += difflib.unified_diff(before.splitlines(True), text.splitlines(True),
                                        'feature-rebuild/' + name, 'feature-rebuild/' + name)
    fast = open(os.path.join(HERE, 'fastspine.py'), encoding='utf-8').read()
    patches += difflib.unified_diff([], fast.splitlines(True), '/dev/null', 'feature-rebuild/fastspine.py')
    open(os.path.join(proto, 'blendfit.patch'), 'w', encoding='utf-8', newline='\n').write(''.join(patches))
    print('prototype in %s; patch %s' % (proto, os.path.join(proto, 'blendfit.patch')))


if __name__ == '__main__':
    main()
