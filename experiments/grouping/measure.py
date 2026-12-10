"""Measure a STEP against its STL (and optionally against another STEP of the same part).

usage: python -I measure.py <stl> <step> [<step> ...] [--json out.json]

Per STEP: faces, planar 3-edge faces, curved faces by kind, B-spline faces, OpenCascade validity, solids, shells,
edges bordered by other than two faces, edges whose tolerance is above 1e-6 mm (edges stating a gap) and their
largest tolerance, slivers (faces under 0.03 mm wide), zero-length edges, volume, and the distance of every STL
vertex to the faces (largest, p95, median).
"""
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from brep_index import BrepIndex, only_solid, read_step, mapped  # noqa: E402
from patchdata import load_stl_vertices  # noqa: E402
import surgery as SG  # noqa: E402
from OCP.Bnd import Bnd_Box  # noqa: E402
from OCP.BRepBndLib import BRepBndLib  # noqa: E402
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex  # noqa: E402
from OCP.BRepExtrema import BRepExtrema_DistShapeShape  # noqa: E402
from OCP.BRep import BRep_Builder  # noqa: E402
from OCP.TopAbs import TopAbs_SHELL, TopAbs_SOLID  # noqa: E402
from OCP.TopoDS import TopoDS_Compound  # noqa: E402
from OCP.gp import gp_Pnt  # noqa: E402

GAP = 1e-6
SLIVER = 0.03
PAD = 0.02


def distances(idx, pts):
    """Distance of each point to the nearest face, testing only faces whose box (padded) holds the point."""
    boxes = np.zeros((idx.nf, 6))
    for fi in range(idx.nf):
        b = Bnd_Box()
        BRepBndLib.AddOptimal_s(idx.face(fi), b, False, False)
        x0, y0, z0, x1, y1, z1 = b.Get()
        boxes[fi] = (x0 - PAD, y0 - PAD, z0 - PAD, x1 + PAD, y1 + PAD, z1 + PAD)
    out = np.full(len(pts), np.inf)
    B = BRep_Builder()
    for k, p in enumerate(pts):
        hit = np.flatnonzero((boxes[:, 0] <= p[0]) & (p[0] <= boxes[:, 3]) & (boxes[:, 1] <= p[1]) & (p[1] <= boxes[:, 4])
                             & (boxes[:, 2] <= p[2]) & (p[2] <= boxes[:, 5]))
        if len(hit) == 0:
            continue
        comp = TopoDS_Compound()
        B.MakeCompound(comp)
        for fi in hit:
            B.Add(comp, idx.face(fi))
        d = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex(), comp)
        if d.IsDone():
            out[k] = d.Value()
    return out


def measure(step, stl_pts):
    t0 = time.perf_counter()
    shape = read_step(step)
    solid = only_solid(shape)
    idx = BrepIndex(solid)
    valid, closed, bad, vol = SG.check(solid)
    kinds = {}
    for k in idx.kind:
        kinds[k] = kinds.get(k, 0) + 1
    tri = sum(1 for fi in range(idx.nf) if idx.kind[fi] == 'plane' and len(idx.face_edges[fi]) == 3)
    slivers = 0
    for fi in range(idx.nf):
        per = sum(idx.edge_length[e] for e in idx.face_edges[fi])
        if per > 0 and 2 * idx.area[fi] / per < SLIVER:
            slivers += 1
    zero = int((idx.edge_length < 1e-6).sum())
    gap = idx.edge_tol > GAP
    d = distances(idx, stl_pts)
    finite = d[np.isfinite(d)]
    return dict(step=os.path.basename(step), faces=idx.nf, triangles=tri, kinds=kinds, valid=bool(valid),
                closed=bool(closed), solids=mapped(shape, TopAbs_SOLID).Extent(), shells=mapped(shape, TopAbs_SHELL).Extent(),
                edges=idx.ne, edges_gap=int(gap.sum()), edge_tol_max=float(idx.edge_tol.max()),
                vertex_tol_max=float(idx.vertex_tol.max()), slivers=slivers, zero_length_edges=zero, volume=vol,
                stl_vertices=len(stl_pts), unmeasured=int((~np.isfinite(d)).sum()),
                dist_max=float(finite.max()), dist_p95=float(np.percentile(finite, 95)), dist_median=float(np.median(finite)),
                seconds=round(time.perf_counter() - t0, 1))


def main():
    args = sys.argv[1:]
    js = None
    if '--json' in args:
        k = args.index('--json')
        js = args[k + 1]
        del args[k:k + 2]
    stl, steps = args[0], args[1:]
    pts, _ = load_stl_vertices(stl)
    rows = [measure(s, pts) for s in steps]
    for r in rows:
        print(json.dumps(r, default=float))
    if js:
        with open(js, 'w', encoding='utf-8') as fh:
            json.dump(rows, fh, indent=1, default=float)


if __name__ == '__main__':
    main()
