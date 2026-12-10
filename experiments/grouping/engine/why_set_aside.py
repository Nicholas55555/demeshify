"""why_set_aside.py <project root> <default result.step> <stl> [--out merged.step]

A merged solid set aside by the engine's final check ("self-intersections or edges too short for the kernel"): merge
the part's default result again with the project's flatface.grouping, run the engine's own self_check
(BRepAlgoAPI_Check: self-interference and edges too short for their tolerance) on the merged solid in memory and as
reopened from its STEP, and list each fault: its kind, the shapes, and whether they belong to a new fitted face, a
re-trimmed face or an untouched one.
"""
import sys
import time
from pathlib import Path


def main():
    args = sys.argv[1:]
    out = None
    if '--out' in args:
        k = args.index('--out')
        out = args[k + 1]
        del args[k:k + 2]
    root, step, stl = Path(args[0]).resolve(), Path(args[1]), Path(args[2])
    sys.path.insert(0, str(root))
    import numpy as np
    import trimesh
    from OCP.BRep import BRep_Tool
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    import flatface
    assert Path(flatface.__file__).resolve().parent.parent == root, flatface.__file__
    from flatface.grouping import merge as M
    from flatface.rebuild import _read_step, _unchecked_step_bytes
    from flatface.rebuild_kernel import self_check

    mesh = trimesh.load(str(stl), process=False)
    shape = _read_step(step.read_bytes())
    started = time.perf_counter()
    merged, stage = M.merge_smooth_patches(shape, np.asarray(mesh.vertices), np.asarray(mesh.faces))
    print('merge: %.1f s, merged %s of %s, faces %s -> %s' % (time.perf_counter() - started, stage.get('merged'),
          stage.get('patches'), stage.get('faces_before'), stage.get('faces_after')))
    if merged is None:
        print('nothing merged:', stage)
        return
    def faces_of(solid):
        found = []
        m = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(solid, TopAbs_FACE, m)
        for i in range(1, m.Extent() + 1):
            found.append(TopoDS.Face_s(m.FindKey(i)))
        return found
    before_faces = faces_of(shape)

    def describe(sub, solid):
        kind = sub.ShapeType()
        if kind == TopAbs_FACE:
            f = TopoDS.Face_s(sub)
            surface = BRep_Tool.Surface_s(f)
            props = GProp_GProps()
            BRepGProp.SurfaceProperties_s(f, props)
            c = props.CentreOfMass()
            untouched = any(f.IsSame(b) for b in before_faces)
            return 'face %s area %.4f mm2 at (%.3f, %.3f, %.3f)%s' % (
                surface.DynamicType().Name(), props.Mass(), c.X(), c.Y(), c.Z(), ' (untouched)' if untouched else '')
        if kind == TopAbs_EDGE:
            e = TopoDS.Edge_s(sub)
            props = GProp_GProps()
            BRepGProp.LinearProperties_s(e, props)
            c = props.CentreOfMass()
            return 'edge length %.6f mm tolerance %.2g at (%.3f, %.3f, %.3f)' % (
                props.Mass(), BRep_Tool.Tolerance_s(e), c.X(), c.Y(), c.Z())
        return 'shape type %s' % kind

    for name, solid in (('in memory', merged), ('reopened from STEP', _read_step(_unchecked_step_bytes(merged, 'x')))):
        check = self_check(solid)
        print('\n== %s: self_check %s' % (name, 'passes' if check.IsValid() else 'FAILS'))
        if check.IsValid():
            continue
        for r in check.Result():
            print('  status', r.GetCheckStatus())
            for label, shapes in (('1', r.GetFaultyShapes1()), ('2', r.GetFaultyShapes2())):
                for s in shapes:
                    print('   ', label, describe(s, solid))
    if out:
        Path(out).write_bytes(_unchecked_step_bytes(merged, 'merged'))
        print('wrote', out)


if __name__ == '__main__':
    main()
