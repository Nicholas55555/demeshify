"""What BRepCheck finds wrong in a face saved as BRep, including the statuses of its wires and edges within it.

    python -I check_face.py FACE.brep [FACE.brep ...]
"""
import math
import sys

from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepTools import BRepTools
from OCP.TopAbs import TopAbs_EDGE, TopAbs_VERTEX, TopAbs_WIRE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Shape


def names(statuses):
    return [str(status).split('.')[-1] for status in statuses if 'NoError' not in str(status)]


def main():
    for path in sys.argv[1:]:
        shape = TopoDS_Shape()
        BRepTools.Read_s(shape, path, BRep_Builder())
        face = TopoDS.Face_s(shape)
        analyzer = BRepCheck_Analyzer(face, True)
        print(f'{path.split("/")[-1]}: valid {analyzer.IsValid()}, face {names(analyzer.Result(face).Status())}')
        for kind, label in ((TopAbs_WIRE, 'wire'), (TopAbs_EDGE, 'edge'), (TopAbs_VERTEX, 'vertex')):
            explorer = TopExp_Explorer(face, kind)
            shown = 0
            while explorer.More():
                sub = explorer.Current()
                explorer.Next()
                result = analyzer.Result(sub)
                if result is None:
                    continue
                own = names(result.Status())
                try:
                    in_face = names(result.StatusOnShape(face))
                except Exception:
                    in_face = []
                if own or in_face:
                    extra = ''
                    if kind == TopAbs_EDGE:
                        edge = TopoDS.Edge_s(sub)
                        first, last = BRep_Tool.Range_s(edge)
                        extra = f' tolerance {BRep_Tool.Tolerance_s(edge):.2e} length range {last - first:.6f}'
                    print(f'   {label}: own {own}, in the face {in_face}{extra}')
                    shown += 1
                    if shown >= 8:
                        break
    return 0


if __name__ == '__main__':
    sys.exit(main())
