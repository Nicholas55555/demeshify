"""Census of the STL-surface route's rounds: every whole-part assembly, and why each rejected one was rejected.

    python -B census_run.py ENGINE_ROOT OUT_JSONL FILE [FILE ...]

For each file: load and recognise as the route does, then build_on_mesh, with the engine's own functions wrapped (no
source edited) to record one event per thing that costs or ends a round:
- 'tier': a tier starts (each builds a fresh _State);
- 'plan' / 'assemble': each call, with seconds;
- 'reject': a _NoBand out of _assemble: reason, the raise site's line, the bands it names with their kinds, the
  detail, and the kernel's statuses for the last shape BRepCheck refused in that assembly (sub-shape:status counts,
  and for vertices off their curves the largest gap against the tolerances in force);
- 'give_up': every _State.give_up call, with its caller's function and line;
- 'set_aside': a solid that failed shape_metrics, and whether _set_aside found something to give up;
- 'touching': the self-check's vertices where the surface met itself;
- 'done': the facts (faces, triangle faces, patches left faceted by reason) and the seconds.
Writes one JSON object per line to OUT_JSONL (appending), one 'file' line per file first.
"""
import json
import math
import os
import pathlib
import sys
import time
import traceback

sys.path.insert(0, sys.argv[1])

import numpy as np  # noqa: E402

from OCP.BRep import BRep_Tool  # noqa: E402
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d, BRepAdaptor_Surface  # noqa: E402
from OCP.BRepCheck import BRepCheck_Analyzer as _Analyzer  # noqa: E402
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL, TopAbs_VERTEX, TopAbs_WIRE  # noqa: E402
from OCP.TopExp import TopExp, TopExp_Explorer  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape  # noqa: E402

from flatface import rebuild_patches as rp  # noqa: E402
from flatface import rebuild_recognise as rr  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402

OUT = None
LAST_REFUSED = []                       # the kernel's findings for shapes refused since the last assembly began
KINDS = {TopAbs_FACE: 'face', TopAbs_WIRE: 'wire', TopAbs_EDGE: 'edge', TopAbs_VERTEX: 'vertex', TopAbs_SHELL: 'shell'}


def emit(**record):
    OUT.write(json.dumps(record, default=str) + '\n')
    OUT.flush()


def status_names(statuses):
    return [str(status).split('.')[-1].replace('BRepCheck_', '') for status in statuses if 'NoError' not in str(status)]


def vertex_gaps(face):
    """For a face: the largest distance from a vertex to the end of an edge's curve there (3D and on the surface),
    against max(vertex, edge tolerance), over the vertices where that is exceeded."""
    worst = None
    users = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(face, TopAbs_VERTEX, TopAbs_EDGE, users)
    surface = BRepAdaptor_Surface(face) if face.ShapeType() == TopAbs_FACE else None
    for index in range(1, users.Extent() + 1):
        vertex = TopoDS.Vertex_s(users.FindKey(index))
        point = BRep_Tool.Pnt_s(vertex)
        vertex_tol = BRep_Tool.Tolerance_s(vertex)
        for edge_shape in users.FindFromIndex(index):
            edge = TopoDS.Edge_s(edge_shape)
            try:
                parameter = BRep_Tool.Parameter_s(vertex, edge)
                curve = BRepAdaptor_Curve(edge)
                gap = point.Distance(curve.Value(parameter))
                if surface is not None:
                    on_face = BRepAdaptor_Curve2d(edge, TopoDS.Face_s(face)).Value(parameter)
                    gap = max(gap, point.Distance(surface.Value(on_face.X(), on_face.Y())))
            except Exception:
                continue
            allowed = max(vertex_tol, BRep_Tool.Tolerance_s(edge))
            if gap > allowed and (worst is None or gap - allowed > worst[0] - worst[1]):
                worst = (gap, allowed, vertex_tol, BRep_Tool.Tolerance_s(edge), str(curve.GetType()).split('_')[-1])
    if worst is None:
        return None
    return {'gap': worst[0], 'allowed': worst[1], 'vertex_tol': worst[2], 'edge_tol': worst[3], 'curve': worst[4]}


def findings(analyzer, shape):
    """What the kernel finds wrong in a refused shape: counts of sub-shape:status, own and in context."""
    found = {}
    for kind, label in KINDS.items():
        explorer = TopExp_Explorer(shape, kind)
        seen = 0
        while explorer.More() and seen < 5000:
            sub = explorer.Current()
            explorer.Next()
            seen += 1
            result = analyzer.Result(sub)
            if result is None:
                continue
            names = status_names(result.Status())
            try:
                result.InitContextIterator()
                while result.MoreShapeInContext():
                    names += status_names(result.StatusOnShape())
                    result.NextShapeInContext()
            except Exception:
                pass
            for name in set(names):
                found[f'{label}:{name}'] = found.get(f'{label}:{name}', 0) + 1
    if shape.ShapeType() == TopAbs_FACE:
        names = status_names(analyzer.Result(shape).Status()) if analyzer.Result(shape) is not None else []
        for name in set(names):
            found[f'face:{name}'] = found.get(f'face:{name}', 0) + 1
    return found


class CheckedAnalyzer:
    """BRepCheck_Analyzer as rebuild_patches uses it, recording what it finds wrong in a shape it refuses."""

    def __init__(self, shape, *args):
        self._inner = _Analyzer(shape, *args)
        self._shape = shape

    def IsValid(self):
        valid = self._inner.IsValid()
        if not valid:
            try:
                record = {'kind': KINDS.get(self._shape.ShapeType(), str(self._shape.ShapeType())),
                          'statuses': findings(self._inner, self._shape)}
                if self._shape.ShapeType() == TopAbs_FACE:
                    surface = BRepAdaptor_Surface(TopoDS.Face_s(self._shape))
                    record['surface'] = str(surface.GetType()).split('_')[-1]
                    record['vertex_gap'] = vertex_gaps(TopoDS.Face_s(self._shape))
                LAST_REFUSED.append(record)
            except Exception as error:
                LAST_REFUSED.append({'error': repr(error)})
        return valid

    def __getattr__(self, name):
        return getattr(self._inner, name)


def raise_site(error):
    """The line in rebuild_patches where an exception was raised, and its function."""
    site = None
    for frame in traceback.extract_tb(error.__traceback__):
        if frame.filename.endswith('rebuild_patches.py'):
            site = (frame.lineno, frame.name)
    return site


def instrument():
    rp.BRepCheck_Analyzer = CheckedAnalyzer
    original_plan, original_assemble = rp._plan, rp._assemble
    original_give_up, original_init = rp._State.give_up, rp._State.__init__
    original_set_aside, original_interfering = rp._set_aside, rp._interfering
    state_kinds = {}

    def plan(mesh, groups, planes, candidates, across, table, state):
        started = time.perf_counter()
        result = original_plan(mesh, groups, planes, candidates, across, table, state)
        state_kinds.clear()
        state_kinds.update({number: candidate[0] for number, candidate in enumerate(candidates)})
        emit(event='plan', seconds=round(time.perf_counter() - started, 3), bands=len(result[1]), flats=len(result[0]))
        return result

    def assemble(mesh, flats, bands, owner, points, table, shells):
        started = time.perf_counter()
        LAST_REFUSED.clear()
        try:
            result = original_assemble(mesh, flats, bands, owner, points, table, shells)
        except rp._NoBand as error:
            kinds = {band.number: band.kind for band in bands}
            line, function = raise_site(error) or (None, None)
            emit(event='reject', seconds=round(time.perf_counter() - started, 3), reason=str(error),
                 numbers=list(error.numbers), kinds=[kinds.get(number, state_kinds.get(number)) for number in error.numbers],
                 detail={key: (value if isinstance(value, (int, float, str, bool, type(None), list, dict)) else str(value))
                         for key, value in (error.detail or {}).items()},
                 line=line, function=function, refused=LAST_REFUSED[-3:])
            raise
        emit(event='assemble', seconds=round(time.perf_counter() - started, 3), faces=len(result[2]))
        return result

    def give_up(self, number, reason, *args, **kwargs):
        caller = sys._getframe(1)
        kind = self.candidates[number][0] if self.candidates is not None and number < len(self.candidates) else None
        triangles = len(self.candidates[number][2]) if self.candidates is not None and number < len(self.candidates) else None
        emit(event='give_up', number=number, reason=reason, kind=kind, triangles=triangles,
             caller=f'{caller.f_code.co_name}:{caller.f_lineno}', fresh=number in self.fresh,
             flags={key: (len(value) if isinstance(value, (list, set, tuple)) else value) for key, value in kwargs.items()})
        return original_give_up(self, number, reason, *args, **kwargs)

    def init(self, mesh, groups):
        emit(event='tier', groups=len(groups))
        return original_init(self, mesh, groups)

    def set_aside(solid, made, flats, bands, state):
        found = original_set_aside(solid, made, flats, bands, state)
        emit(event='set_aside', gave_up=bool(found))
        return found

    def interfering(solid, points):
        touching = original_interfering(solid, points)
        emit(event='touching', vertices=len(touching))
        return touching

    rp._plan, rp._assemble, rp._set_aside, rp._interfering = plan, assemble, set_aside, interfering
    rp._State.give_up, rp._State.__init__ = give_up, init


def main():
    global OUT
    OUT = open(sys.argv[2], 'a', encoding='utf-8')
    instrument()
    for path in sys.argv[3:]:
        emit(event='file', file=pathlib.Path(path).name)
        started = time.perf_counter()
        try:
            mesh, _ = rr.load_mesh(path)
            if mesh.volume < 0:
                mesh.invert()
            weld_eps = float(os.environ.get('CENSUS_WELD_MM', '0') or 0)
            if weld_eps > 0:                       # experiment: weld micro edges before recognition
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                from weld import weld_micro_edges
                before = len(mesh.faces)
                mesh, welded = weld_micro_edges(mesh, weld_eps)
                emit(event='weld', eps=weld_eps, triangles_before=before, triangles_after=int(len(mesh.faces)), **welded)
            sliver_eps = float(os.environ.get('CENSUS_SLIVER_MM', '0') or 0)
            if sliver_eps > 0:                     # experiment: slivers' apexes onto their opposite edges, after the weld
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                from weld import collapse_slivers
                mesh, slivers = collapse_slivers(mesh, sliver_eps)
                emit(event='slivers', eps=sliver_eps, triangles_after=int(len(mesh.faces)), **slivers)
            threads = find_threads(mesh) if len(mesh.faces) >= 500 else []
            found = rr.recognise(mesh, 0.1, threads)
            solid, facts = rp.build_on_mesh(mesh, found, 0.1, {})
            keep = ('faces', 'flat_faces', 'cylinder_faces', 'cone_faces', 'torus_faces', 'sphere_faces', 'triangle_faces',
                    'curved_patches_left_faceted', 'curved_triangles_left_faceted', 'triangles_given_up_by_flat_faces',
                    'drawn_whole_on_straight_edges', 'edges_stating_a_gap', 'self_check_repairs', 'tier',
                    'earlier_tiers_failed')
            emit(event='done', seconds=round(time.perf_counter() - started, 3), triangles=int(len(mesh.faces)),
                 facts={key: facts.get(key) for key in keep})
        except Exception as error:
            emit(event='failed', seconds=round(time.perf_counter() - started, 3), error=f'{type(error).__name__}: {error}'[:500])
    OUT.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
