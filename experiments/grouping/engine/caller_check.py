"""caller_check.py <project root> <stl> <facets.step> <grouped.step> [--after X.step ...] [--radii 0.5,1,2,3]
                  [--remerge [--write-merged DIR]] [--no-fillets] [--single] [--only-ending] [--trial-timeout S]

For a route that calls flatface.grouping.merge_smooth_patches on its own solid (the feature route's carve, whose
blend patches are facet sheets): what the pass's figures mean on that solid, and how the merged solid takes
OpenCascade's own operations afterwards. Reads only; prints a report.

1. the chord estimate on facets.step, face by face: the pass lets a new face stray from the STL's triangles between
   vertices by 1.5 x this figure (at least 10 um);
2. --remerge: merge facets.step again as the caller does, and once more with ONE_SPLIT_PER_TURN on (--write-merged
   DIR writes both: merged.step, merged-one-split.step);
3. the new faces in grouped.step: surface, degrees, poles, C0 knot lines and their kinks (Fusion splits a face along
   a line kinked more than about 4 deg), and each edge: its neighbour, length, bend angle and whether it is convex;
4. the engine's final check (self_check: BRepAlgoAPI_Check, self-interference and edges too short for their
   tolerance) on grouped.step and each --after file, as read and after a STEP round trip;
5. OpenCascade fillets (BRepFilletAPI_MakeFillet), whole chains as a route picks them (every edge between two faces):
   the sharp edges between the new faces and each neighbour, and the edges between two faces whose edge ends at a new
   face; --single adds one piece of a chain alone. Each radius in its own process under --trial-timeout seconds
   (default 180; a fillet can run on without end): built or not, valid, self_check after a STEP round trip.
   --no-fillets skips them.
"""
import subprocess
import sys
import time
from pathlib import Path


def fillet_one(root, step, edge_indices, radius, expect_lens):
    """One trial fillet (one radius on the given edges) in a process of its own: prints one line starting RESULT."""
    sys.path.insert(0, str(Path(root).resolve()))
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    from flatface.rebuild import _read_step, _unchecked_step_bytes
    from flatface.rebuild_kernel import self_check

    solid = _read_step(Path(step).read_bytes())
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(solid, TopAbs_EDGE, m)
    mk = BRepFilletAPI_MakeFillet(solid)
    for i, expect in zip(edge_indices, expect_lens):
        edge = TopoDS.Edge_s(m.FindKey(i))
        props = GProp_GProps()
        BRepGProp.LinearProperties_s(edge, props)
        if expect >= 0 and abs(props.Mass() - expect) > 1e-6:      # a negative length: no check (by hand)
            print('RESULT edge mismatch (E%d: %.6f, not %.6f mm)' % (i, props.Mass(), expect))
            return
        mk.Add(radius, edge)
    chain = sum(mk.NbEdges(i) for i in range(1, mk.NbContours() + 1))
    started = time.perf_counter()
    try:
        mk.Build()
        done, err = mk.IsDone(), 'not done'
    except Exception as exc:          # OCC raises Standard_Failure subclasses on some fillets
        done, err = False, type(exc).__name__
    secs = time.perf_counter() - started
    if not done:
        why = []                           # the fillet builder's own account: which contour failed, and how
        try:
            for i in range(1, mk.NbFaultyContours() + 1):
                ic = mk.FaultyContour(i)
                why.append('contour %d: %s' % (ic, str(mk.StripeStatus(ic)).split('.')[-1]))
            if mk.NbFaultyVertices():
                why.append('%d faulty vertices' % mk.NbFaultyVertices())
            if mk.HasResult():
                why.append('a partial result')
        except Exception as exc:
            why.append('no status (%s)' % type(exc).__name__)
        print('RESULT NOT BUILT (%s; %s), chain %d edges, %.1f s' % (err, ', '.join(why) or 'no faulty contour',
                                                                     chain, secs))
        return
    print('STAGE built in %.1f s, checking' % secs, flush=True)
    out = mk.Shape()
    valid = BRepCheck_Analyzer(out).IsValid()
    passes = self_check(_read_step(_unchecked_step_bytes(out, 'x'))).IsValid()
    faces = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(out, TopAbs_FACE, faces)
    print('RESULT built / %s / %s / %d faces / %.1f s, chain %d edges' % (
        'valid' if valid else 'INVALID', 'self_check passes' if passes else 'self_check FAILS', faces.Extent(), secs,
        chain))


def main():
    args = sys.argv[1:]
    if args and args[0] == '--fillet-one':
        fillet_one(args[1], args[2], [int(x) for x in args[3].split(',')], float(args[4]),
                   [float(x) for x in args[5].split(',')])
        return
    radii, after, remerge, fillets, trial_timeout = [0.5, 1.0, 2.0, 3.0], [], False, True, 180.0
    single = '--single' in args
    if single:
        args.remove('--single')
    only_ending = '--only-ending' in args          # fillet trials only on edges ending at a new face
    if only_ending:
        args.remove('--only-ending')
    write_dir = None
    if '--write-merged' in args:           # with --remerge: write both merged solids into this folder
        k = args.index('--write-merged')
        write_dir = Path(args[k + 1])
        del args[k:k + 2]
    if '--radii' in args:
        k = args.index('--radii')
        radii = [float(x) for x in args[k + 1].split(',')]
        del args[k:k + 2]
    if '--trial-timeout' in args:
        k = args.index('--trial-timeout')
        trial_timeout = float(args[k + 1])
        del args[k:k + 2]
    if '--no-fillets' in args:
        args.remove('--no-fillets')
        fillets = False
    while '--after' in args:
        k = args.index('--after')
        after.append(Path(args[k + 1]))
        del args[k:k + 2]
    if '--remerge' in args:
        args.remove('--remerge')
        remerge = True
    root, stl, facets, grouped = Path(args[0]).resolve(), Path(args[1]), Path(args[2]), Path(args[3])
    sys.path.insert(0, str(root))
    import numpy as np
    import trimesh
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d, BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.BRepTools import BRepTools
    from OCP.GeomLProp import GeomLProp_SLProps
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_REVERSED, TopAbs_VERTEX
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape
    from OCP.gp import gp_Pnt2d

    import flatface
    assert Path(flatface.__file__).resolve().parent.parent == root, flatface.__file__
    from flatface.grouping import grouping_pass as GP
    from flatface.grouping import merge as M
    from flatface.grouping.brep_index import BrepIndex, only_solid
    from flatface.rebuild import _read_step, _unchecked_step_bytes
    from flatface.rebuild_kernel import self_check

    mesh = trimesh.load(str(stl), process=False)
    V, F = np.asarray(mesh.vertices, dtype=float), np.asarray(mesh.faces)
    stl_points = M._stl_points(V, F)

    def items(shape, kind):
        m = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(shape, kind, m)
        return m

    def area_centre(face):
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props)
        c = props.CentreOfMass()
        return props.Mass(), (c.X(), c.Y(), c.Z())

    def length(edge):
        props = GProp_GProps()
        BRepGProp.LinearProperties_s(edge, props)
        return props.Mass()

    def kind(face):
        return BRep_Tool.Surface_s(face).DynamicType().Name().replace('Geom_', '')

    def roundtrip(shape):
        return _read_step(_unchecked_step_bytes(shape, 'x'))

    # 1. the chord estimate, as GP.PartPass._chord_error takes it, face by face
    shape = _read_step(facets.read_bytes())
    idx = BrepIndex(only_solid(shape))
    curved = [f for f in range(idx.nf) if idx.kind[f] in ('cylinder', 'cone', 'torus', 'sphere') and idx.area[f] > 0.5]
    curved = sorted(curved, key=lambda f: -idx.area[f])[:40]
    rows, every = [], []
    for f in curved:
        face = idx.face(f)
        s = BRep_Tool.Surface_s(face)
        u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
        pts = []
        for a in np.linspace(0.05, 0.95, 8):
            for b in np.linspace(0.05, 0.95, 8):
                u, v = u0 + a * (u1 - u0), v0 + b * (v1 - v0)
                if BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-9).State() == TopAbs_IN:
                    p = s.Value(u, v)
                    pts.append((p.X(), p.Y(), p.Z()))
        if pts:
            d = stl_points.to_mesh(np.array(pts))
            every.append(d)
            rows.append((f, idx.kind[f], idx.area[f], idx.centre[f], len(d), float(np.median(d)), float(d.max()),
                         float((d > 0.02).mean())))
    chord = float(np.percentile(np.concatenate(every), 99)) if every else 0.0
    print('== 1. chord estimate on %s: %.5f mm (99th percentile of %d samples on %d curved faces); a new face may '
          'stray %.4f mm from the STL between vertices' % (facets.name, chord, sum(len(d) for d in every), len(rows),
                                                           max(GP.MESH_TOL_MIN, 1.5 * chord)))
    print('   faces with samples more than 0.02 mm off the STL (face, kind, area mm2, centre, samples, median, max, '
          'share > 0.02):')
    for f, k, a, c, n, med, mx, share in sorted(rows, key=lambda r: -r[6]):
        if mx > 0.02:
            print('   %4d %-8s %8.2f (%8.2f %7.2f %7.2f) %3d %.4f %.4f %.2f' % (f, k, a, *c, n, med, mx, share))

    # 2. the merge again, as the caller runs it, and with one run start per sharp turn
    if remerge:
        for label, flag in (('as called', False), ('ONE_SPLIT_PER_TURN on', True)):
            GP.ONE_SPLIT_PER_TURN = flag
            started = time.perf_counter()
            merged, stage = M.merge_smooth_patches(shape, V, F)
            keys = ('patches', 'merged', 'new_faces', 'faces_before', 'faces_after', 'refused', 'face_to_stl_max_mm',
                    'chord_error_mm', 'creased_faces', 'fusion_split_estimate', 'new_edges', 'new_edges_stating_gap',
                    'wall_faces_at_delete_risk', 'surface_margins')
            print('\n== 2. merge %s: %.1f s; %s' % (label, time.perf_counter() - started,
                                                    {k: stage.get(k) for k in keys if k in stage}))
            if merged is not None:
                a, b = self_check(merged).IsValid(), self_check(roundtrip(merged)).IsValid()
                print('   self_check in memory: %s; after a STEP round trip: %s' % (
                    'passes' if a else 'FAILS', 'passes' if b else 'FAILS'))
                if write_dir is not None:
                    out = write_dir / ('merged-one-split.step' if flag else 'merged.step')
                    out.write_bytes(_unchecked_step_bytes(merged, out.stem))
                    print('   written: %s' % out)
        GP.ONE_SPLIT_PER_TURN = False

    # 3. the new faces of grouped.step
    solid = _read_step(grouped.read_bytes())
    fmap = items(solid, TopAbs_FACE)
    faces = [TopoDS.Face_s(fmap.FindKey(i)) for i in range(1, fmap.Extent() + 1)]
    emap = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(solid, TopAbs_EDGE, TopAbs_FACE, emap)
    vmap = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(solid, TopAbs_VERTEX, TopAbs_EDGE, vmap)

    def name(face):
        a, c = area_centre(face)
        return 'F%d %s %.2f mm2 at (%.2f, %.2f, %.2f)' % (fmap.FindIndex(face), kind(face), a, *c)

    def normal(face, edge, t):
        uv = BRepAdaptor_Curve2d(edge, face).Value(t)
        pr = BRepLProp_SLProps(BRepAdaptor_Surface(face), uv.X(), uv.Y(), 1, 1e-9)
        if not pr.IsNormalDefined():
            return None
        d = pr.Normal()
        n = np.array([d.X(), d.Y(), d.Z()])
        return -n if face.Orientation() == TopAbs_REVERSED else n

    def bend(edge, f1, f2):
        """Angles between the two faces' normals at 20/50/80 % along the edge, and whether it is convex there; `edge`
        as f1 holds it (its orientation in f1)."""
        c = BRepAdaptor_Curve(edge)
        t0, t1 = c.FirstParameter(), c.LastParameter()
        out = []
        for a in (0.2, 0.5, 0.8):
            t = t0 + a * (t1 - t0)
            n1, n2 = normal(f1, edge, t), normal(f2, edge, t)
            if n1 is None or n2 is None:
                continue
            d = c.DN(t, 1)
            T = np.array([d.X(), d.Y(), d.Z()])
            T /= np.linalg.norm(T) or 1.0
            if edge.Orientation() == TopAbs_REVERSED:
                T = -T
            out.append((float(np.degrees(np.arccos(np.clip(n1 @ n2, -1.0, 1.0)))), float(np.cross(T, n2) @ n1) < 0))
        return out

    def others(edge, face):
        return [TopoDS.Face_s(s) for s in emap.FindFromKey(edge) if not s.IsSame(face)]

    new = [f for f in faces if kind(f) == 'BSplineSurface']
    print('\n== 3. %s: %d faces, %d B-spline' % (grouped.name, len(faces), len(new)))
    sharp, ending = [], []
    for face in new:
        g = BRepAdaptor_Surface(face).BSpline()

        def knots(n, knot, mult):
            return ' '.join('%.3g%s' % (knot(i), '' if mult(i) == 1 else 'x%d' % mult(i)) for i in range(1, n + 1))
        print('\n%s: degree %d x %d, %d x %d poles, %srational' % (
            name(face), g.UDegree(), g.VDegree(), g.NbUPoles(), g.NbVPoles(),
            '' if g.IsURational() or g.IsVRational() else 'non-'))
        print('   u knots: %s' % knots(g.NbUKnots(), g.UKnot, g.UMultiplicity))
        print('   v knots: %s' % knots(g.NbVKnots(), g.VKnot, g.VMultiplicity))
        (worst, _, _), lines = GP._worst_crease(g, with_lines=True)
        kinked = [(('u' if a else 'v'), k, ang) for a, k, ang in lines if ang > GP.CREASE_REPORT_DEG]
        print('   C0 knot lines: %d, kinked over %.0f deg: %s' % (
            len(lines), GP.CREASE_REPORT_DEG, ', '.join('%s=%.3g (%.1f deg)' % x for x in kinked) or 'none'))
        # the same lines inside the face's own domain only (the surface runs 1 mm on past its edges: margins)
        fu0, fu1, fv0, fv1 = BRepTools.UVBounds_s(face)
        su0, su1, sv0, sv1 = g.Bounds()

        def snormal(u, v):
            pr = GeomLProp_SLProps(g, u, v, 1, 1e-12)
            if not pr.IsNormalDefined():
                return None
            d = pr.Normal()
            return np.array([d.X(), d.Y(), d.Z()])
        inside = []
        for along_u in (True, False):
            n, deg = (g.NbUKnots(), g.UDegree()) if along_u else (g.NbVKnots(), g.VDegree())
            lo, hi = (fv0, fv1) if along_u else (fu0, fu1)
            klo, khi = (fu0, fu1) if along_u else (fv0, fv1)
            eps = 1e-7 * ((su1 - su0) if along_u else (sv1 - sv0))
            for i in range(2, n):
                k, m_ = (g.UKnot(i), g.UMultiplicity(i)) if along_u else (g.VKnot(i), g.VMultiplicity(i))
                if m_ < deg or not klo + 1e-9 < k < khi - 1e-9:
                    continue
                ts = np.linspace(lo, hi, 51)[1:-1]
                angs = []
                for t in ts:
                    a, b = (snormal(k - eps, t), snormal(k + eps, t)) if along_u else (snormal(t, k - eps),
                                                                                   snormal(t, k + eps))
                    angs.append(np.nan if a is None or b is None else
                                float(np.degrees(np.arccos(np.clip(a @ b, -1.0, 1.0)))))
                angs = np.array(angs)
                if np.nanmax(angs) > GP.CREASE_REPORT_DEG:
                    j = int(np.nanargmax(angs))
                    inside.append('%s=%.4g: up to %.1f deg (at %s=%.3g), over %.0f%% of it more than %.0f deg' % (
                        'u' if along_u else 'v', k, angs[j], 'v' if along_u else 'u', ts[j],
                        100 * np.nanmean(angs > GP.CREASE_REPORT_DEG), GP.CREASE_REPORT_DEG))
        print('   inside the face (u %.3g..%.3g, v %.3g..%.3g): %s' % (fu0, fu1, fv0, fv1, '; '.join(inside) or
                                                                     'no knot line kinked over 4 deg'))
        exp = TopExp_Explorer(face, TopAbs_EDGE)
        seen = []
        while exp.More():
            e = TopoDS.Edge_s(exp.Current())
            exp.Next()
            if any(e.IsSame(x) for x in seen):
                continue
            seen.append(e)
            nb = others(e, face)
            if not nb:
                continue
            b = bend(e, face, nb[0])
            angs = [x[0] for x in b]
            convex = [x[1] for x in b]
            print('   edge %.3f mm, tol %.1e, to %s: bend %s deg, %s' % (
                length(e), BRep_Tool.Tolerance_s(e), name(nb[0]), '/'.join('%.1f' % a for a in angs),
                'convex' if all(convex) else 'concave' if not any(convex) else 'mixed'))
            if angs and max(angs) > 10.0 and not any(e.IsSame(x[0]) for x in sharp):
                sharp.append((e, face, nb[0], max(angs), all(convex)))
        # sharp edges that end at a vertex of the new face without being one of its edges
        vexp = TopExp_Explorer(face, TopAbs_VERTEX)
        while vexp.More():
            v = vexp.Current()
            vexp.Next()
            for s in vmap.FindFromKey(v):
                e = TopoDS.Edge_s(s)
                if any(e.IsSame(x) for x in seen) or any(e.IsSame(x[0]) for x in sharp + ending):
                    continue
                pair = [TopoDS.Face_s(x) for x in emap.FindFromKey(e)]
                if len(pair) != 2:
                    continue
                exp2 = TopExp_Explorer(pair[0], TopAbs_EDGE)
                held = None
                while exp2.More():
                    if exp2.Current().IsSame(e):
                        held = TopoDS.Edge_s(exp2.Current())
                        break
                    exp2.Next()
                b = bend(held, pair[0], pair[1]) if held is not None else []
                if b and max(x[0] for x in b) > 10.0:
                    ending.append((e, pair[0], pair[1], max(x[0] for x in b), all(x[1] for x in b)))

    # an edge of one new face can end at a vertex of the other: only edges between two other faces count as ending
    new_edges = [items(f, TopAbs_EDGE) for f in new]
    ending = [x for x in ending if not any(m.Contains(x[0]) for m in new_edges)]

    # 4. the engine's final check
    print('\n== 4. self_check (the engine\'s final check)')
    for path in [grouped] + after:
        sh = _read_step(path.read_bytes())
        started = time.perf_counter()
        a = self_check(sh)
        b = self_check(roundtrip(sh))
        print('%s: as read %s, after a STEP round trip %s (%.1f s)' % (
            path.name, 'passes' if a.IsValid() else 'FAILS', 'passes' if b.IsValid() else 'FAILS',
            time.perf_counter() - started))
        for r in (a if not a.IsValid() else b).Result() if not (a.IsValid() and b.IsValid()) else []:
            shapes = [s for s in r.GetFaultyShapes1()] + [s for s in r.GetFaultyShapes2()]

            def describe(s):
                if s.ShapeType() != TopAbs_FACE:
                    return str(s.ShapeType())
                f = TopoDS.Face_s(s)
                a_, c_ = area_centre(f)
                return '%s %.3f mm2 at (%.2f, %.2f, %.2f)' % (kind(f), a_, *c_)
            print('   %s: %s' % (r.GetCheckStatus(), ' | '.join(describe(s) for s in shapes)))

    # 5. OpenCascade fillets beside the new faces, each in its own process with a time limit
    if not fillets:
        return
    print('\n== 5. fillets, each trial in a process of its own (%.0f s limit); a route picks every edge between two '
          'faces, so each trial fillets a whole chain' % trial_timeout)
    edge_map = items(solid, TopAbs_EDGE)

    def shared(f1, f2):
        theirs = items(f2, TopAbs_EDGE)
        mine = items(f1, TopAbs_EDGE)
        return [TopoDS.Edge_s(mine.FindKey(i)) for i in range(1, mine.Extent() + 1) if theirs.Contains(mine.FindKey(i))]
    trials, keys = [], set()
    by_neighbour = {}
    for e, f1, f2, ang, convex in ([] if only_ending else sharp):
        by_neighbour.setdefault(fmap.FindIndex(f2), []).append((e, ang, convex))
    for n, group in by_neighbour.items():
        trials.append(('every sharp edge between the new faces and %s (%s)' % (
            name(faces[n - 1]), ', '.join('%.1f deg %s' % (a, 'convex' if c else 'concave') for _, a, c in group)),
            [g[0] for g in group]))
    for e, f1, f2, ang, convex in ending:
        trials.append(('edges between %s and %s, which end at a new face (%.1f deg %s)' % (
            name(f1), name(f2), ang, 'convex' if convex else 'concave'), shared(f1, f2)))
    if single and sharp:
        trials.append(('one piece of a chain alone: %s' % name(sharp[0][2]), [sharp[0][0]]))
    for label, edges in trials:
        key = frozenset(edge_map.FindIndex(e) for e in edges)
        if key in keys:
            continue
        keys.add(key)
        print('%s: %d edges, %.3f mm (%s)' % (label, len(edges), sum(length(e) for e in edges),
                                               ', '.join('E%d' % edge_map.FindIndex(e) for e in edges)))
        for r in radii:
            cmd = [sys.executable, '-I', '-B', '-u', str(Path(__file__).resolve()), '--fillet-one', str(root),
                   str(grouped.resolve()), ','.join(str(edge_map.FindIndex(e)) for e in edges), repr(r),
                   ','.join(repr(length(e)) for e in edges)]
            started = time.perf_counter()
            try:
                run = subprocess.run(cmd, capture_output=True, text=True, timeout=trial_timeout)
                lines = [x[7:] for x in run.stdout.splitlines() if x.startswith('RESULT ')]
                outcome = lines[-1] if lines else 'no result (exit %s): %s' % (
                    run.returncode, (run.stderr.strip().splitlines() or [''])[-1][:120])
            except subprocess.TimeoutExpired as exc:
                so_far = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or '')
                stage = [x[6:] for x in so_far.splitlines() if x.startswith('STAGE ')]
                outcome = 'STILL RUNNING after %.0f s (%s): stopped' % (
                    time.perf_counter() - started, stage[-1] if stage else 'in the fillet build')
            print('   r %.2f: %s' % (r, outcome))


if __name__ == '__main__':
    main()
