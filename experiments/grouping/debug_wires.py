"""Debug: plan the pass for chosen patches and print each faulty rebuilt face's wires in UV.

usage: python -I debug_wires.py <step> <reports root> <patch ids comma-separated>
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import surgery as SG  # noqa: E402
from brep_index import BrepIndex, only_solid, read_step  # noqa: E402
from grouping_pass import PartPass  # noqa: E402
from patchdata import StlPoints, stl_path_for  # noqa: E402
from OCP.BRep import BRep_Tool  # noqa: E402
from OCP.BRepTools import BRepTools_WireExplorer  # noqa: E402
from OCP.TopAbs import TopAbs_WIRE, TopAbs_REVERSED  # noqa: E402
from OCP.TopExp import TopExp_Explorer, TopExp  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402


def dump_face(face, label):
    print(label, 'orientation', face.Orientation())
    exp = TopExp_Explorer(face, TopAbs_WIRE)
    while exp.More():
        w = TopoDS.Wire_s(exp.Current())
        walk = BRepTools_WireExplorer(w, face)
        rows = []
        while walk.More():
            e = walk.Current()
            ori = walk.Orientation()
            first, last = BRep_Tool.Range_s(e)
            pc = BRep_Tool.CurveOnSurface_s(e, face, 0.0, 0.0)
            if pc is None:
                rows.append(('no pcurve',))
            else:
                a, b = pc.Value(first), pc.Value(last)
                if ori == TopAbs_REVERSED:
                    a, b = b, a
                p0 = BRep_Tool.Pnt_s(TopExp.FirstVertex_s(e, True))
                rows.append(((round(a.X(), 4), round(a.Y(), 4)), (round(b.X(), 4), round(b.Y(), 4)),
                             round(BRep_Tool.Tolerance_s(e), 9)))
            walk.Next()
        print('  wire with', len(rows), 'edges')
        prev = None
        for r in rows:
            jump = ''
            if prev is not None and len(r) > 1 and len(prev) > 1:
                d = np.hypot(r[0][0] - prev[1][0], r[0][1] - prev[1][1])
                if d > 1e-6:
                    jump = '   <-- jump %.4g' % d
            print('   ', r, jump)
            prev = r
        exp.Next()


def main():
    step, reports, ids = sys.argv[1], sys.argv[2], {int(x) for x in sys.argv[3].split(',')}
    idx = BrepIndex(only_solid(read_step(step)))
    stl = StlPoints(stl_path_for(step, reports))
    pp = PartPass(idx, stl, only=ids)
    removed, replaced, new_faces = pp.plan([pp.patches[k] for k in sorted(ids)])
    pp.apply_moves()
    pp.finalise_edges()
    for f, nf in replaced.items():
        ok = SG.BRepCheck_Analyzer(nf).IsValid()
        if not ok:
            dump_face(nf, 'replaced face %d (%s), patches %s' % (f, idx.kind[f], sorted(pp.retrim_patches[f])))
            print('  original:')
            dump_face(idx.face(f), '  face %d' % f)
    for nf in new_faces:
        if not SG.BRepCheck_Analyzer(nf).IsValid():
            dump_face(nf, 'new face of patch %d' % pp.new_face_patch[id(nf)])
    pp.rollback()


if __name__ == '__main__':
    main()
