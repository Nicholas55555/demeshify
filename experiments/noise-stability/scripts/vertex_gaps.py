"""For a face saved as BRep: every vertex the kernel finds off an edge's curve, how far off, and its tolerance.

    python -I vertex_gaps.py FACE.brep [FACE.brep ...]

Per such vertex: its point and tolerance, and per edge it bounds: the edge's kind of curve, its tolerance, the distance
from the vertex to the curve's end there (3D), and to the curve-on-surface's end mapped onto the surface.
"""
import sys

from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d, BRepAdaptor_Surface
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepTools import BRepTools
from OCP.TopAbs import TopAbs_EDGE, TopAbs_VERTEX
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Shape
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape


def main():
    for path in sys.argv[1:]:
        shape = TopoDS_Shape()
        BRepTools.Read_s(shape, path, BRep_Builder())
        face = TopoDS.Face_s(shape)
        analyzer = BRepCheck_Analyzer(face, True)
        surface = BRepAdaptor_Surface(face)
        users = TopTools_IndexedDataMapOfShapeListOfShape()
        TopExp.MapShapesAndAncestors_s(face, TopAbs_VERTEX, TopAbs_EDGE, users)
        print(path.replace('\\', '/').split('/')[-1])
        explorer = TopExp_Explorer(face, TopAbs_VERTEX)
        seen = []
        while explorer.More():
            vertex = TopoDS.Vertex_s(explorer.Current())
            explorer.Next()
            if any(vertex.IsSame(other) for other in seen):
                continue
            seen.append(vertex)
            result = analyzer.Result(vertex)
            if result is None:
                continue
            result.InitContextIterator()
            bad = False
            while result.MoreShapeInContext():
                bad |= any('InvalidPointOnCurve' in str(status) for status in result.StatusOnShape())
                result.NextShapeInContext()
            if not bad:
                continue
            point = BRep_Tool.Pnt_s(vertex)
            print(f'  vertex ({point.X():.6f}, {point.Y():.6f}, {point.Z():.6f}) tolerance {BRep_Tool.Tolerance_s(vertex):.2e}')
            edges = users.FindFromKey(vertex)
            for edge_shape in edges:
                edge = TopoDS.Edge_s(edge_shape)
                curve = BRepAdaptor_Curve(edge)
                parameter = BRep_Tool.Parameter_s(vertex, edge)
                on_curve = curve.Value(parameter)
                on_face = BRepAdaptor_Curve2d(edge, face).Value(parameter)
                on_surface = surface.Value(on_face.X(), on_face.Y())
                print(f'     edge {str(curve.GetType()).split(".")[-1]:22s} tolerance {BRep_Tool.Tolerance_s(edge):.2e}: '
                      f'vertex to curve end {point.Distance(on_curve):.3e}, to surface curve end '
                      f'{point.Distance(on_surface):.3e}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
