"""Build one part on the STL surface and say why the kernel refused each curved face it refused.

    python -I rejected_faces.py ENGINE_ROOT FILE OUT_FOLDER

Switches on rebuild_patches._DEBUG_REJECTED, builds as build_one.py does, then for every refused face: its band
number and kind, its surface's numbers, what BRepCheck_Analyzer finds wrong in the face and in each of its wires and
edges, and its wires' curves on the surface (u, v at the ends). Each refused face is also saved as a BRep file.
"""
import math
import pathlib
import sys

sys.path.insert(0, sys.argv[1])

from OCP.BRepAdaptor import BRepAdaptor_Curve2d, BRepAdaptor_Surface  # noqa: E402
from OCP.BRepCheck import BRepCheck_Analyzer, BRepCheck_ListOfStatus  # noqa: E402
from OCP.BRepTools import BRepTools, BRepTools_WireExplorer  # noqa: E402
from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Torus  # noqa: E402
from OCP.TopAbs import TopAbs_EDGE, TopAbs_WIRE  # noqa: E402
from OCP.TopExp import TopExp_Explorer  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402

from flatface import rebuild_patches  # noqa: E402
from flatface import rebuild_recognise as rr  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402


def statuses(analyzer, shape):
    result = analyzer.Result(shape)
    if result is None:
        return []
    out = []
    for status in result.Status():
        name = str(status).split('.')[-1]
        if name != 'BRepCheck_NoError':
            out.append(name)
    return out


def main():
    path, folder = sys.argv[2], pathlib.Path(sys.argv[3])
    folder.mkdir(parents=True, exist_ok=True)
    mesh, _ = rr.load_mesh(path)
    if mesh.volume < 0:
        mesh.invert()
    threads = find_threads(mesh) if len(mesh.faces) >= 500 else []
    found = rr.recognise(mesh, 0.1, threads)
    rebuild_patches._DEBUG_REJECTED = []
    shape, facts = rebuild_patches.build_on_mesh(mesh, found, 0.1, {})
    print('faces built', facts.get('faces'), 'refused', len(rebuild_patches._DEBUG_REJECTED), flush=True)
    for index, (number, kind, face) in enumerate(rebuild_patches._DEBUG_REJECTED):
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() == GeomAbs_Torus:
            numbers = f'torus R {surface.Torus().MajorRadius():.5f} r {surface.Torus().MinorRadius():.5f}'
        elif surface.GetType() == GeomAbs_Cylinder:
            numbers = f'cylinder R {surface.Cylinder().Radius():.5f}'
        else:
            numbers = str(surface.GetType())
        analyzer = BRepCheck_Analyzer(face, True)
        u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
        print(f'#{index} band {number} {kind} {numbers}: face {statuses(analyzer, face)}, '
              f'u [{math.degrees(u0):.3f}, {math.degrees(u1):.3f}] v [{v0:.4f}, {v1:.4f}]', flush=True)
        wires = TopExp_Explorer(face, TopAbs_WIRE)
        while wires.More():
            wire = TopoDS.Wire_s(wires.Current())
            wires.Next()
            print(f'   wire {statuses(analyzer, wire)}')
            walker = BRepTools_WireExplorer(wire, face)
            while walker.More():
                edge = walker.Current()
                walker.Next()
                curve = BRepAdaptor_Curve2d(edge, face)
                a, b = curve.FirstParameter(), curve.LastParameter()
                start, end = curve.Value(a), curve.Value(b)
                if int(edge.Orientation()) == 1:
                    start, end = end, start
                print(f'     edge {statuses(analyzer, edge)} ({math.degrees(start.X()):.3f}, {start.Y():.4f}) -> '
                      f'({math.degrees(end.X()):.3f}, {end.Y():.4f})')
        BRepTools.Write_s(face, str(folder / f'refused-{index}-band{number}.brep'))
        if index >= 7:
            break
    return 0


if __name__ == '__main__':
    sys.exit(main())
