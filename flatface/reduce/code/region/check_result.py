"""Independent whole-part check of a region-loop result against its 0.6.1 input and the STL.

Usage: python -I -B check_result.py <stl> <input step> <result step> <out.json>
- every STL vertex: exact distance to each solid's faces (frlib.points_to_faces_exact: nearest face by a fine
  tessellation, then BRepExtrema on it and its neighbours); never worse = no vertex farther than max(5 um, input);
- validity, closed shell, solids, faces, facets left, face kinds;
- the kernel's self-check (BRepAlgoAPI_Check: small edges, self-interference), as flatface.rebuild_kernel;
- edges stating a gap over 1e-6 mm (count, largest), volume (adaptive integration).
"""
import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'vendor'))

import frlib  # noqa: E402
import regionlib as RL  # noqa: E402
import rr_loop as L  # noqa: E402

TOL = 0.005


def mesh_volume(shape, deflection=5e-4):
    """Volume from a fine tessellation (signed tetrahedra about the origin). Faces present unchanged in two solids get
    the same triangulation, so the difference of two solids' mesh volumes is that of their changed faces."""
    p, t, _ = frlib.tessellate(shape, deflection, 0.1)
    a, b, c = p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]
    return float(np.einsum('ij,ij->i', a, np.cross(b, c)).sum() / 6.0)


def facts(shape):
    ix = RL.BrepIndex(shape)
    facet = RL.facet_mask(ix)
    valid, closed, nbad = L.solid_ok(shape)
    gaps, worst = frlib.stated_gaps(shape)
    return {'valid': valid, 'closed': closed, 'faces': ix.nf, 'facets': int(facet.sum()),
            'kinds': frlib.kind_counts(shape), 'self_check': L.self_check(shape), 'gap_edges': gaps,
            'worst_gap': worst, 'volume': L.precise_volume(shape), 'volume_mesh': mesh_volume(shape),
            'solids': frlib.mapped(shape, frlib.TopAbs_SOLID).Extent()}


def main():
    stl, inp, res, out = sys.argv[1:5]
    t0 = time.time()
    v, _ = frlib.read_stl(stl)
    a = RL.only_solid(frlib.read_step(inp))
    b = RL.only_solid(frlib.read_step(res))
    fa, fb = facts(a), facts(b)
    da, _ = frlib.points_to_faces_exact(v, a)
    db, _ = frlib.points_to_faces_exact(v, b)
    worse = np.flatnonzero(db > np.maximum(TOL, da + 1e-6))
    rep = {'stl': stl, 'input': inp, 'result': res, 'input_facts': fa, 'result_facts': fb,
           'vertices': int(len(v)),
           'input_vertices': frlib.summary(da), 'result_vertices': frlib.summary(db),
           'worse_vertices': int(len(worse)),
           'worse_examples': [[float(x) for x in v[k]] + [float(da[k]), float(db[k])] for k in worse[:10]],
           'never_worse': bool(len(worse) == 0 and fb['valid'] and fb['closed'] and (fb['self_check'] or
                                                                                      not fa['self_check'])),
           'seconds': round(time.time() - t0, 1)}
    json.dump(frlib.jsonable(rep), open(out, 'w'), indent=1)
    print('%s: faces %d -> %d, facets %d -> %d; vertices max %.4f -> %.4f mm (over 5 um %d -> %d), worse %d; '
          'valid %s closed %s self-check %s -> %s; gap edges %d (%.2e) -> %d (%.2e); volume %+.4f (mesh %+.4f) mm3; '
          'never worse %s'
          % (os.path.basename(os.path.dirname(res)), fa['faces'], fb['faces'], fa['facets'], fb['facets'],
             da.max(), db.max(), int((da > TOL).sum()), int((db > TOL).sum()), len(worse), fb['valid'], fb['closed'],
             fa['self_check'], fb['self_check'], fa['gap_edges'], fa['worst_gap'], fb['gap_edges'], fb['worst_gap'],
             fb['volume'] - fa['volume'], fb['volume_mesh'] - fa['volume_mesh'], rep['never_worse']))


if __name__ == '__main__':
    main()
