"""The bicubic refit (the trigger worker's ../bicubic/bicubic_step.refit_face, unchanged) on all B-spline faces but
those inside the given boxes: there a refit's ~1 um shift raises the edges' tolerance from nanometres to 0.15 um,
which can stop Fusion from deleting a feature (left magazine front's F2 slot-top rounds where they cross the groove).

usage: python -I refit_select.py <in.step> <out.step> [tolerance mm] --skip x0,y0,z0,x1,y1,z1 [--skip ...]
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(1, os.path.join(HERE, '..', 'bicubic'))
import numpy as np  # noqa: E402
import frlib as fl  # noqa: E402
from bicubic_step import refit_face  # noqa: E402
from OCP.BRepAdaptor import BRepAdaptor_Surface  # noqa: E402
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy  # noqa: E402
from OCP.BRepCheck import BRepCheck_Analyzer  # noqa: E402
from OCP.GeomAbs import GeomAbs_BSplineSurface  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402
from sharp import bbox  # noqa: E402


def main():
    args = sys.argv[1:]
    skips = []
    while '--skip' in args:
        k = args.index('--skip')
        v = [float(x) for x in args[k + 1].split(',')]
        skips.append((np.array(v[:3]), np.array(v[3:])))
        del args[k:k + 2]
    src, out = args[:2]
    tol = float(args[2]) if len(args) > 2 else 1e-3
    shape = fl.read_step(src)
    copy = BRepBuilderAPI_Copy(shape).Shape()
    report = []
    for f in fl.items(copy, fl.TopAbs_FACE):
        f = TopoDS.Face_s(f)
        if BRepAdaptor_Surface(f).GetType() != GeomAbs_BSplineSurface:
            continue
        lo, hi = bbox(f)
        if any(np.all(lo >= a) and np.all(hi <= b) for a, b in skips):
            report.append({'box': [lo.round(3).tolist(), hi.round(3).tolist()], 'outcome': 'skipped'})
            continue
        r = refit_face(f, tol)
        r['box'] = [lo.round(3).tolist(), hi.round(3).tolist()]
        report.append(r)
    v0, v1 = fl.volume(shape), fl.volume(copy)
    ok = BRepCheck_Analyzer(copy).IsValid()
    fl.write_step(copy if ok else shape, out, 'part')
    json.dump(fl.jsonable({'faces': report, 'valid': ok, 'volume_before': v0, 'volume_after': v1}),
              open(out + '.json', 'w'), indent=1)
    print('valid %s, volume %.6f -> %.6f; %s' % (ok, v0, v1, [(r['outcome'][:20], r.get('area_mm2')) for r in report]))


if __name__ == '__main__':
    main()
