"""Largest distance between an STL and rebuilt STEP files, measured finely, both ways.

    python -B fine_distance.py STL STEP [STEP ...]

The pipeline's compare() samples a tessellation of the result at deflection min(0.01, 0.1 x max deviation): up to
10 um off curved faces, so a result that draws more true curved faces can measure a few um farther from the STL
without being so. Here the result is tessellated at 0.5 um, and probed at every STL vertex, triangle centre and edge
middle (STL -> result) and every node of that tessellation (result -> STL). Prints, per STEP, the largest distance
each way, where it is, and the surface kind of the result's face there. Uses the feature route's frlib (read-only)
for its VTK point locator.
"""
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.normpath(os.path.join(HERE, '..', '..', 'face-reduction', 'experiments', 'feature-rebuild')))
import frlib as fl  # noqa: E402
from OCP.BRep import BRep_Tool  # noqa: E402
from OCP.BRepAdaptor import BRepAdaptor_Surface  # noqa: E402
from OCP.BRepMesh import BRepMesh_IncrementalMesh  # noqa: E402
from OCP.TopAbs import TopAbs_FACE  # noqa: E402
from OCP.TopExp import TopExp_Explorer  # noqa: E402
from OCP.TopLoc import TopLoc_Location  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402


def result_mesh(path, deflection=0.0005):
    shape = fl.read_step(path)
    BRepMesh_IncrementalMesh(shape, deflection, False, 0.05, True)
    points, faces, owner, kinds = [], [], [], []
    explorer = TopExp_Explorer(shape, TopAbs_FACE)
    count = 0
    while explorer.More():
        face = TopoDS.Face_s(explorer.Current())
        explorer.Next()
        kinds.append(str(BRepAdaptor_Surface(face).GetType()).split('_')[-1])
        tri = BRep_Tool.Triangulation_s(face, TopLoc_Location())
        if tri is not None:
            base = sum(len(p) for p in points)
            points.append(np.array([[tri.Node(i).X(), tri.Node(i).Y(), tri.Node(i).Z()] for i in range(1, tri.NbNodes() + 1)]))
            faces.append(np.array([[tri.Triangle(i).Value(k) for k in (1, 2, 3)] for i in range(1, tri.NbTriangles() + 1)]) - 1 + base)
            owner += [count] * tri.NbTriangles()
        count += 1
    return np.vstack(points), np.vstack(faces), np.array(owner), kinds


def main():
    vertices, triangles = fl.read_stl(sys.argv[1])
    tri = vertices[triangles]
    probes = np.r_[vertices, tri.mean(axis=1), (tri[:, 0] + tri[:, 1]) / 2, (tri[:, 1] + tri[:, 2]) / 2,
                   (tri[:, 2] + tri[:, 0]) / 2]
    stl = fl.MeshLocator(vertices, triangles)
    for path in sys.argv[2:]:
        points, faces, owner, kinds = result_mesh(path)
        d_stl, near, _ = fl.MeshLocator(points, faces).query(probes)
        d_result, _, _ = stl.query(points)
        i, j = int(np.argmax(d_stl)), int(np.argmax(d_result))
        print(f'{path}: STL -> result {d_stl[i] * 1000:.2f} um at {probes[i].round(3).tolist()} '
              f'({kinds[owner[near[i]]]}); result -> STL {d_result[j] * 1000:.2f} um at {points[j].round(3).tolist()}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
