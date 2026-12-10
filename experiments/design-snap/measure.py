"""Measure STEP files against their STL: validity, solids, faces by kind, edges stating a gap (tolerance above 1e-6 mm)
and the largest, volume, and the distance of every STL vertex to the solid's faces (largest, p95, p99).

usage: python -I measure.py <stl> <step> [<step> ...] [--json OUT]
"""
import argparse
import hashlib
import json
import time
from collections import Counter

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.GeomAbs import GeomAbs_BSplineSurface, GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_Sphere, \
    GeomAbs_SurfaceOfRevolution, GeomAbs_Torus
from OCP.gp import gp_Pnt
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedMapOfShape

KINDS = {GeomAbs_Plane: 'plane', GeomAbs_Cylinder: 'cylinder', GeomAbs_Cone: 'cone', GeomAbs_Sphere: 'sphere',
         GeomAbs_Torus: 'torus', GeomAbs_BSplineSurface: 'bspline', GeomAbs_SurfaceOfRevolution: 'revolution'}


def read(path):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise SystemExit(f'cannot read {path}')
    reader.TransferRoots()
    return reader.OneShape()


def mapped(shape, kind):
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, found)
    return found


def stl_vertices(path):
    import trimesh
    mesh = trimesh.load(path, force='mesh', process=False)
    return np.unique(np.asarray(mesh.vertices, dtype=float), axis=0)


def measure(step, points):
    started = time.perf_counter()
    shape = read(step)
    faces = mapped(shape, TopAbs_FACE)
    kinds = Counter(KINDS.get(BRepAdaptor_Surface(TopoDS.Face_s(faces.FindKey(i))).GetType(), 'other')
                    for i in range(1, faces.Extent() + 1))
    edges = mapped(shape, TopAbs_EDGE)
    tolerances = np.array([BRep_Tool.Tolerance_s(TopoDS.Edge_s(edges.FindKey(i))) for i in range(1, edges.Extent() + 1)])
    gaps = tolerances[tolerances > 1e-6]
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    shells = mapped(shape, TopAbs_SHELL)
    # to the nearest shell (a solid would give 0 for a point inside it); a part of several bodies has several
    distances = np.full(len(points), np.inf)
    for index in range(1, shells.Extent() + 1):
        target = shells.FindKey(index)
        distances = np.minimum(distances, [BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*p)).Vertex(),
                                                                      target).Value() for p in points])
    with open(step, 'rb') as handle:
        digest = hashlib.sha256(handle.read()).hexdigest()
    return {'step': str(step), 'sha256': digest, 'valid': bool(BRepCheck_Analyzer(shape).IsValid()),
            'solids': mapped(shape, TopAbs_SOLID).Extent(), 'shells': shells.Extent(), 'faces': faces.Extent(),
            'face_kinds': dict(kinds), 'edges': edges.Extent(), 'gap_edges': int(len(gaps)),
            'largest_gap_mm': float(gaps.max()) if len(gaps) else 0.0, 'volume_mm3': float(props.Mass()),
            'vertices': int(len(points)), 'vertex_max_mm': float(distances.max()),
            'vertex_p95_mm': float(np.percentile(distances, 95)), 'vertex_p99_mm': float(np.percentile(distances, 99)),
            'vertex_mean_mm': float(distances.mean()), 'seconds': round(time.perf_counter() - started, 1)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('stl')
    parser.add_argument('steps', nargs='+')
    parser.add_argument('--json')
    args = parser.parse_args()
    points = stl_vertices(args.stl)
    rows = [measure(step, points) for step in args.steps]
    for row in rows:
        print(f"{row['step']}\n   valid {row['valid']} solids {row['solids']} faces {row['faces']} {row['face_kinds']}\n"
              f"   gap edges {row['gap_edges']} (largest {row['largest_gap_mm'] * 1000:.4f} um) of {row['edges']}; "
              f"volume {row['volume_mm3']:.4f} mm3\n   STL vertices ({row['vertices']}): max {row['vertex_max_mm'] * 1000:.4f} um, "
              f"p95 {row['vertex_p95_mm'] * 1000:.4f} um, p99 {row['vertex_p99_mm'] * 1000:.4f} um; sha256 {row['sha256'][:16]}... "
              f"({row['seconds']} s)")
    if args.json:
        with open(args.json, 'w', encoding='utf-8') as handle:
            json.dump(rows, handle, indent=1)
