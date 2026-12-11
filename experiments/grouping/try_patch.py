"""Replace one facet patch of a v0.5.16 STEP by a free-form face with exact borders; check and report.

usage: python -I try_patch.py <step> <reports root> <patch rank> [out.step] [--png out.png]
"""
import os
import sys
import time
import traceback

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import regions as R  # noqa: E402
import surgery as SG  # noqa: E402
from brep_index import BrepIndex, only_solid, read_step  # noqa: E402
from patchdata import StlPoints, stl_path_for  # noqa: E402
from process import FreeformPatch, PatchRefused  # noqa: E402


def main():
    args = [a for a in sys.argv[1:]]
    png = None
    if '--png' in args:
        k = args.index('--png')
        png = args[k + 1]
        del args[k:k + 2]
    step, reports, rank = args[0], args[1], int(args[2])
    out = args[3] if len(args) > 3 else None
    t0 = time.perf_counter()
    idx = BrepIndex(only_solid(read_step(step)))
    stl = StlPoints(stl_path_for(step, reports))
    groups = R.group(idx, R.candidates(idx))
    reg = R.Region(idx, groups[rank])
    print('patch %d: %d faces, loops %d, euler %d (%.1f s to index)' % (rank, len(reg.faces), len(reg.loops), reg.euler,
                                                                       time.perf_counter() - t0))
    fp = FreeformPatch(idx, reg, stl)
    try:
        new_face, replaced, removed = fp.build()
    except PatchRefused as exc:
        print('REFUSED:', exc)
        return
    except Exception:
        traceback.print_exc()
        return
    d = fp.fit_dist
    print('fit: %d points, median %.2e p95 %.2e max %.2e mm; poles %d x %d degree %d x %d; curve dev %.1e; edge dev %.1e;'
          ' junction gap %.1e; %.1f s' % (len(d), np.median(d), np.percentile(d, 95), d.max(), fp.surf.nu, fp.surf.nv,
                                          fp.surf.du, fp.surf.dv, fp.curve_dev, fp.edge_dev, fp.junction_gap, fp.seconds))
    print('tangent sides:', [(t[0], len(t[1])) for t in fp.tangent])
    worst = np.argsort(-d)[:6]
    inside = set(np.flatnonzero(fp.on_face))
    for k in worst:
        print('   worst point %d: %.2e mm, %s, uv %s' % (k, d[k], 'on face' if k in inside else 'off face', np.round(fp.uv[k], 4)))
    print('border curves:', [(c['face'], round(c['angle'], 1), c['curve'].c3d.NbPoles(), '%.1e' % c['curve'].dev) for c in fp.curves])
    print('sides:', [s.NbPoles() for s in (fp.surf.bottom, fp.surf.right, fp.surf.top, fp.surf.left)])
    solid = SG.assemble(idx, removed, replaced, [new_face])
    valid, closed, bad, vol = SG.check(solid)
    _, _, _, vol0 = SG.check(idx.shape)
    if not valid:
        for kind, st, s in SG.check_details(solid):
            print('   check:', kind, st)
    print('result: valid %s, closed %s (%d bad edges), faces %d -> %d, volume %.4f -> %.4f (%+.4f)' % (
        valid, closed, bad, idx.nf, idx.nf - len(removed) + 1, vol0, vol, vol - vol0))
    if out:
        from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
        w = STEPControl_Writer()
        w.Transfer(solid, STEPControl_AsIs)
        w.Write(out)
        back = only_solid(read_step(out))
        print('re-read:', SG.check(back))
    if png:
        from render import render
        idx2 = BrepIndex(solid)
        newf = [k for k in range(idx2.nf) if idx2.kind[k] == 'bspline' and idx2.face(k).IsSame(new_face)]
        n = (idx.normal[reg.faces] * idx.area[reg.faces][:, None]).sum(0)
        render(solid, png, [newf], (n / np.linalg.norm(n)).tolist(), focus=idx.point[reg.vertices].mean(0).tolist(),
               reach=float(np.ptp(idx.point[reg.vertices], axis=0).max()) * 2.5, kinds=idx2.kind, edges=True)


if __name__ == '__main__':
    main()
