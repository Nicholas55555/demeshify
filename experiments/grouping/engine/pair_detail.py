"""pair_detail.py <project root> <merged.step>

For each pair of faces the engine's self_check flags in a merged STEP (as why_set_aside.py writes it): do the two
faces share an edge, how far apart they are, and where they cross (BRepAlgoAPI_Section of the two faces: length and
how far the crossing lies from the edges they share). A crossing that hugs a shared edge points at the fitted face
overshooting its own border; one away from it, at a surface that passes through a wall.
"""
import sys
from pathlib import Path


def main():
    root, step = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    sys.path.insert(0, str(root))
    from OCP.BRep import BRep_Tool
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    from flatface.rebuild import _read_step
    from flatface.rebuild_kernel import self_check

    solid = _read_step(step.read_bytes())
    check = self_check(solid)
    print('self_check', 'passes' if check.IsValid() else 'fails')

    def items(shape, kind):
        m = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(shape, kind, m)
        return [m.FindKey(i) for i in range(1, m.Extent() + 1)]

    def length(shape):
        props = GProp_GProps()
        BRepGProp.LinearProperties_s(shape, props)
        return props.Mass()

    def name(face):
        f = TopoDS.Face_s(face)
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(f, props)
        c = props.CentreOfMass()
        return '%s %.4g mm2 at (%.2f, %.2f, %.2f)' % (BRep_Tool.Surface_s(f).DynamicType().Name().replace('Geom_', ''),
                                                    props.Mass(), c.X(), c.Y(), c.Z())
    for r in check.Result():
        shapes = [s for s in r.GetFaultyShapes1()] + [s for s in r.GetFaultyShapes2()]
        faces = [s for s in shapes if s.ShapeType() == TopAbs_FACE]
        print('\n%s: %s' % (r.GetCheckStatus(), ' | '.join(name(f) for f in faces)))
        if len(faces) != 2:
            continue
        a, b = faces
        edges_a = items(a, TopAbs_EDGE)
        shared = [e for e in items(b, TopAbs_EDGE) if any(e.IsSame(x) for x in edges_a)]
        dist = BRepExtrema_DistShapeShape(a, b)
        print('  shared edges: %d (total %.4f mm); distance between the faces %.3g mm' % (
            len(shared), sum(length(e) for e in shared), dist.Value()))
        section = BRepAlgoAPI_Section(a, b)
        section.Build()
        cut = section.Shape()
        pieces = items(cut, TopAbs_EDGE)
        total = sum(length(e) for e in pieces)
        print('  they cross along %d curve piece(s), %.4f mm in all' % (len(pieces), total))
        for e in pieces[:6]:
            props = GProp_GProps()
            BRepGProp.LinearProperties_s(e, props)
            c = props.CentreOfMass()
            far = min((BRepExtrema_DistShapeShape(e, s).Value() for s in shared), default=float('nan'))
            print('    piece %.4f mm at (%.3f, %.3f, %.3f), %.4g mm from the shared edges at most-near point' % (
                props.Mass(), c.X(), c.Y(), c.Z(), far))
            # how far the crossing gets from the shared border: sample its points
            if shared:
                from OCP.BRepAdaptor import BRepAdaptor_Curve
                from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
                adaptor = BRepAdaptor_Curve(TopoDS.Edge_s(e))
                u0, u1 = adaptor.FirstParameter(), adaptor.LastParameter()
                worst = 0.0
                for k in range(11):
                    v = BRepBuilderAPI_MakeVertex(adaptor.Value(u0 + (u1 - u0) * k / 10)).Vertex()
                    worst = max(worst, min(BRepExtrema_DistShapeShape(v, s).Value() for s in shared))
                print('      the crossing strays at most %.4g mm from the shared edges' % worst)


if __name__ == '__main__':
    main()
