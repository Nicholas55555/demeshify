"""edge_diff.py (release/fusion-test-pack/scripts) for parts with thousands of faces: the same matching and the same
output, but a face is looked for only among the faces whose bounding box, widened by the matching limit, holds the
point (edge_diff measures the distance to every face, which takes hours at 5,000 faces).

usage: python -I fast_edge_diff.py <scripts dir with pack_diag.py> <step A> <step B>
"""
import sys

sys.path.insert(0, sys.argv[1])
import numpy as np                                                    # noqa: E402

import cad_picks                                                      # noqa: E402
import pack_diag                                                      # noqa: E402
from OCP.Bnd import Bnd_Box                                           # noqa: E402
from OCP.BRep import BRep_Tool                                        # noqa: E402
from OCP.BRepAdaptor import BRepAdaptor_Curve                         # noqa: E402
from OCP.BRepBndLib import BRepBndLib                                 # noqa: E402
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex              # noqa: E402
from OCP.BRepExtrema import BRepExtrema_DistShapeShape                # noqa: E402
from OCP.BRepGProp import BRepGProp                                   # noqa: E402
from OCP.GProp import GProp_GProps                                    # noqa: E402
from OCP.gp import gp_Pnt                                             # noqa: E402
from OCP.TopAbs import TopAbs_EDGE                                    # noqa: E402
from OCP.TopExp import TopExp                                         # noqa: E402
from OCP.TopTools import TopTools_IndexedMapOfShape                   # noqa: E402
from OCP.TopoDS import TopoDS                                         # noqa: E402

KIND = {0: 'line', 1: 'circle', 2: 'ellipse', 6: 'bspline'}
WIDEN = 1e-2                                                          # the larger of edge_diff's two matching limits


def edges_of(part, i, mapping):
    """Sorted (kind, length, gap, face across) for the edges of face i; faces across mapped through `mapping`
    (as edge_diff.py)."""
    edges = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(part.face(i), TopAbs_EDGE, edges)
    rows = []
    for j in range(1, edges.Size() + 1):
        edge = TopoDS.Edge_s(edges.FindKey(j))
        if BRep_Tool.Degenerated_s(edge):
            continue
        kind = KIND.get(int(BRepAdaptor_Curve(edge).GetType()), 'other')
        tolerance = BRep_Tool.Tolerance_s(edge)
        across = [part.faces.FindIndex(f) for f in pack_diag.items(part.edge_faces.FindFromKey(edge))]
        across = [mapping.get(k, f'?{k}') for k in across if k != i]
        rows.append((kind, round(pack_diag.Part.length(edge), 4),
                     f'gap {tolerance:.1e}' if tolerance > 1e-6 else 'exact', tuple(across)))
    return sorted(rows, key=str)


class Finder:
    """face_at with a bounding-box filter: (distance, face index), or (inf, None) when no face is within WIDEN."""

    def __init__(self, part):
        self.part = part
        boxes = []
        for i in range(1, part.faces.Size() + 1):
            box = Bnd_Box()
            BRepBndLib.Add_s(part.face(i), box, False)
            boxes.append(box.Get() if not box.IsVoid() else (np.inf,) * 3 + (-np.inf,) * 3)
        boxes = np.asarray(boxes, dtype=float)
        self.low, self.high = boxes[:, :3] - WIDEN, boxes[:, 3:] + WIDEN

    def __call__(self, point):
        point = np.asarray(point, dtype=float)
        inside = np.nonzero(np.all((self.low <= point) & (point <= self.high), axis=1))[0]
        vertex = BRepBuilderAPI_MakeVertex(gp_Pnt(*point.tolist())).Vertex()
        best = (np.inf, None)
        for index in inside:
            d = BRepExtrema_DistShapeShape(vertex, self.part.face(int(index) + 1)).Value()
            if d < best[0]:
                best = (d, int(index) + 1)
        return best


def main():
    a, b = pack_diag.Part(sys.argv[2]), pack_diag.Part(sys.argv[3])
    find = Finder(b)
    a_to_b = {}
    for i in range(1, a.faces.Size() + 1):
        found = cad_picks.inner_point(a.face(i))
        if found is not None:
            d, j = find(cad_picks.xyz(found[0]))
            if d < 1e-3:
                a_to_b[i] = j
                continue
        props = GProp_GProps()                       # a sliver with no inner point: match by its centre of area
        BRepGProp.SurfaceProperties_s(a.face(i), props)
        c = props.CentreOfMass()
        d, j = find((c.X(), c.Y(), c.Z()))
        if j is not None and d < 1e-2 and a.kind(i) == b.kind(j) and abs(a.area(i) - b.area(j)) <= 0.05 * max(
                a.area(i), 1e-4):
            a_to_b[i] = j
    identity = {j: j for j in range(1, b.faces.Size() + 1)}
    images = set(a_to_b.values())

    def unknown(rows, known):
        """A neighbour across an edge that was not matched (a sliver with no inner point, say) is unknown on both sides:
        without this, a file differs from itself wherever such a sliver lies (edge_diff.py does)."""
        return sorted(((kind, length, gap, tuple(x if known(x) else '?' for x in across))
                       for kind, length, gap, across in rows), key=str)

    changed = 0
    for i, j in sorted(a_to_b.items()):
        ea = unknown(edges_of(a, i, a_to_b), lambda x: not isinstance(x, str))
        eb = unknown(edges_of(b, j, identity), lambda x: x in images)
        if ea == eb:
            continue
        changed += 1
        gaps_a = sum(r[2] != 'exact' for r in ea)
        gaps_b = sum(r[2] != 'exact' for r in eb)
        print(f'face A{i} = B{j} {pack_diag.describe(a, i)}: {len(ea)} -> {len(eb)} edges, gap edges '
              f'{gaps_a} -> {gaps_b}')
        for r in [r for r in ea if r not in eb]:
            print(f'    A only: {r}')
        for r in [r for r in eb if r not in ea]:
            print(f'    B only: {r}')
    print(f'{len(a_to_b)} faces matched, {changed} with different edges; unmatched in A: '
          f'{a.faces.Size() - len(a_to_b)}')


if __name__ == '__main__':
    main()
