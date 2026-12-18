"""A faster point classifier for the zone pass's cell samples (zone_fix, guard classifier "mesh").

The zone pass samples points inside its cells: sharp.cell_samples' 12 (the centre of mass, then up to 300 candidates
in the cell's box) and zone_fix.dense_samples' 64 (rounds of 64 candidates, up to 40 rounds). Every candidate goes to
OCC's BRepClass3d_SolidClassifier: 0.02-0.07 ms a call on ordinary cells, up to 1-12 ms on thin cells bounded by
cylinders, which may need all 2,560 candidates for their 64 points. On 018 the two samplers took 394 of the v4 pass's
~600 s.

OCC's classifier is also wrong in cells that hold INTERNAL faces (tool faces the splitter leaves inside a cell): it
takes the face nearest along its ray for the cell's boundary, so points behind an INTERNAL face come out OUT (in a
2 x 1 x 0.5 box holding a 0.6 x 0.3 INTERNAL square, 594 of 4000 points). Every disagreement between OCC and a meshed
copy in the earlier audit of 017 and 018 (104, exact rays siding with the copy 87 times) was in such a cell, and the
rays were unclear (13) where they counted the INTERNAL faces' hits. So OCC is asked about a cell's bounding faces:
bounding_solid() leaves the INTERNAL and EXTERNAL faces out (the cell itself where it has none, so ordinary cells
get exactly the classifier they had).

CellClassifier(cell) answers from a meshed copy of the cell's bounding faces (CellMesh: BRepMesh at DEFLECTION on a
copy, so the cell keeps no triangulation) by the generalised winding number, wherever that answer is sure:
- the copy is closed: its triangles' nodes merged where they coincide (within MERGE), every edge is used as often in
  one direction as in the other (no hole, no flipped triangle; a cell pinched along an edge is closed), it is outward
  (positive volume) and encloses the cell's volume within its chord error (2 x area x DEFLECTION + 1e-9 mm3). Faces
  BRepMesh leaves without triangles may be left out when they are tiny (HOLE_AREA in all, the open edges no longer
  than their perimeters: 018's cell 676, a sliver whose 2.7e-7 mm2 end face gets none and which OCC took 48 s on);
- every face's triangles match the face (face_astray): area and first moment (area x centre) within what chords
  and edge polylines at DEFLECTION allow of GProp's (a closed copy can still be wrong: in 018's cell 697 BRepMesh put
  a cone's triangles over another part of the cone, centre 55 um off, every other face within 0.4 um; that copy held
  5.5 mm3 more than the cell, exact rays siding with OCC);
- the candidate lies farther than NEAR (5 x DEFLECTION) from the copy, so it is on the same side of the true surface;
- its winding number is within CLEAR of 0 or 1, and VTK's signed distance (angle-weighted normals) has the same sign.
Elsewhere OCC's classifier (on the bounding faces) answers, called as before (Perform(point, 1e-7), IN or not):
candidates near the surface, an unclear winding number, the two signs disagreeing, a copy that fails a check, any
meshing trouble. Candidates are classified in the order drawn and OCC only where one is needed, so the points
accepted are those OCC would accept wherever both agree.

A cell is meshed only once it has needed more than FIRST_OCC candidates (counted, not timed: the same cells whatever
the machine's load): cells whose samples OCC finishes sooner are sampled as before (on their bounding faces).
"""
from __future__ import annotations

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.TopAbs import TopAbs_EXTERNAL, TopAbs_FACE, TopAbs_IN, TopAbs_INTERNAL, TopAbs_REVERSED
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Pnt

DEFLECTION = 0.001      # mm: the copy's chord error
ANGULAR = 0.1           # rad: the copy's angular deflection
NEAR = 0.005            # mm: candidates nearer the copy than this go to OCC
CLEAR = 0.05            # a winding number farther than this from 0 and 1 goes to OCC
MERGE = 1e-5            # mm: nodes of the copy this close are one node (shared edges mostly give identical nodes;
                        # the splitter's sub-nanometre micro-edges leave some 1-2 nm apart: 017's cells 422, 1238)
FIRST_OCC = 16          # candidates a cell is given OCC's answers for before it is meshed
PAIRS = 200_000         # candidates x triangles per winding-number chunk (memory)
BLOCK = 32              # candidates put to the copy at a time
FACE_AREA = 0.01        # a face's triangles may differ from its area by this share (chords: deflection / 3 radius)
HOLE_AREA = 1e-6        # mm2: faces BRepMesh leaves without triangles may be left out up to this area in all (the
                        # hole moves winding numbers 5 um away by under 1e-6 / (4 pi 4e-6^2) = 0.005; 018's cell 676)


def triangles_of(cell, faces=None):
    """(m x 3 x 3) outward triangles of a meshed copy of the cell's bounding faces (INTERNAL and EXTERNAL faces, which
    the splitter leaves inside some cells, bound nothing), or None where a face has no triangulation. faces: a list
    that receives each bounding face's (face of the copy, its triangles) in order; with it, a face without triangles
    gets (face, None) and the others' triangles are returned"""
    copy = BRepBuilderAPI_Copy(cell, True, False).Shape()
    BRepMesh_IncrementalMesh(copy, DEFLECTION, False, ANGULAR, False)
    tris = []
    ex = TopExp_Explorer(copy, TopAbs_FACE)
    while ex.More():
        face = TopoDS.Face_s(ex.Current())
        if face.Orientation() in (TopAbs_INTERNAL, TopAbs_EXTERNAL):
            ex.Next()
            continue
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None or tri.NbTriangles() == 0:
            if faces is None:
                return None
            faces.append((face, None))
            ex.Next()
            continue
        trsf = loc.Transformation()
        nodes = np.array([[p.X(), p.Y(), p.Z()] for p in
                          (tri.Node(i).Transformed(trsf) for i in range(1, tri.NbNodes() + 1))], float)
        idx = np.array([tri.Triangle(i).Get() for i in range(1, tri.NbTriangles() + 1)], int).reshape(-1, 3) - 1
        if face.Orientation() == TopAbs_REVERSED:
            idx = idx[:, [0, 2, 1]]
        tris.append(nodes[idx].reshape(-1, 3, 3))
        if faces is not None:
            faces.append((face, tris[-1]))
        ex.Next()
    return np.concatenate(tris) if tris else None


def face_astray(face, t):
    """why a face's triangles t stray from the face, or None: their area differs from GProp's by more than FACE_AREA
    of it plus 2 x perimeter x DEFLECTION (the edges' polylines), or their first moment (area x centre) by more than
    2 x (area + perimeter x size) x DEFLECTION, the moment taken about GProp's centre of the face (chords and
    polylines move each bit of area by at most the deflection; size: the extent of the triangles). Tiny sliver faces
    (0.0004 mm2, 1-2 um wide) differ by percents of their area and microns of their centre, legitimately; 018's cell
    697 has a cone's triangles over another part of the cone: first moment 5.4 mm3 off, allowed 2.2."""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    lin = GProp_GProps()
    BRepGProp.LinearProperties_s(face, lin)
    area, perimeter = props.Mass(), lin.Mass()
    a = 0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1)
    if abs(a.sum() - area) > FACE_AREA * area + 2 * perimeter * DEFLECTION:
        return 'area %.6g mm2, the face %.6g' % (a.sum(), area)
    g = props.CentreOfMass()
    moment = ((t.mean(axis=1) - np.array([g.X(), g.Y(), g.Z()])) * a[:, None]).sum(axis=0)     # about the face's
    size = float(np.linalg.norm(np.ptp(t.reshape(-1, 3), axis=0))) if len(t) else 0.0         # centre: no origin
    allowed = 2 * (area + perimeter * size) * DEFLECTION
    if float(np.linalg.norm(moment)) > allowed:
        return 'first moment %.3g mm3 off (allowed %.3g)' % (float(np.linalg.norm(moment)), allowed)
    return None


def bounding_solid(cell):
    """(the cell's bounding faces as a solid, the number of INTERNAL and EXTERNAL faces left out): the cell itself
    where it has none. OCC's classifier mistakes points behind an INTERNAL face for outside: in a 2 x 1 x 0.5 box
    holding a 0.6 x 0.3 INTERNAL square, 594 of 4000 points (x > 1, behind the square) come out OUT; on the box's
    bounding faces alone all 4000 come out IN."""
    from OCP.BRep import BRep_Builder
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopoDS import TopoDS_Iterator, TopoDS_Shell, TopoDS_Solid
    inner = 0
    ex = TopExp_Explorer(cell, TopAbs_FACE)
    while ex.More():
        inner += int(ex.Current().Orientation() in (TopAbs_INTERNAL, TopAbs_EXTERNAL))
        ex.Next()
    if not inner:
        return cell, 0
    bb = BRep_Builder()
    out = TopoDS_Solid()
    bb.MakeSolid(out)
    ex = TopExp_Explorer(cell, TopAbs_SHELL)
    while ex.More():
        shell = TopoDS_Shell()
        bb.MakeShell(shell)
        n = 0
        it = TopoDS_Iterator(ex.Current())          # faces with their orientation in the cell
        while it.More():
            if it.Value().Orientation() not in (TopAbs_INTERNAL, TopAbs_EXTERNAL):
                bb.Add(shell, it.Value())
                n += 1
            it.Next()
        if n:
            shell.Closed(ex.Current().Closed())
            bb.Add(out, shell)
        ex.Next()
    return out, inner


def merged(tris, tol=MERGE):
    """(nodes, index triangles) with the triangles' corners merged within tol; triangles that lose a corner to the
    merge (two corners one node) are dropped"""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    corners = tris.reshape(-1, 3)
    pairs = cKDTree(corners).query_pairs(tol, output_type='ndarray')
    n = len(corners)
    if len(pairs):
        graph = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(n, n))
        _, label = connected_components(graph, directed=False)
    else:
        label = np.arange(n)
    _, first, node_of = np.unique(label, return_index=True, return_inverse=True)
    idx = node_of.reshape(-1, 3)
    keep = (idx[:, 0] != idx[:, 1]) & (idx[:, 1] != idx[:, 2]) & (idx[:, 2] != idx[:, 0])
    return corners[first], idx[keep]


def closed(idx):
    """whether index triangles form a closed surface: every edge used as often in one direction as in the other
    (no hole, no flipped triangle). An edge may be used more than once each way: a cell pinched along an edge (a
    sliver between tangent faces, 017's cell 1375) is closed, and the winding number is 1 inside it, 0 outside."""
    if not len(idx):
        return False
    e = np.concatenate([idx[:, [0, 1]], idx[:, [1, 2]], idx[:, [2, 0]]]).astype(np.int64)
    m = int(idx.max()) + 1
    fwd = e[:, 0] * m + e[:, 1]
    rev = e[:, 1] * m + e[:, 0]
    fwd.sort()
    rev.sort()
    return bool(np.array_equal(fwd, rev))


def open_length(nodes, idx):
    """the length of the edges index triangles leave open: each edge counted as often as it is used more in one
    direction than in the other (0 for a closed surface)"""
    if not len(idx):
        return 0.0
    e = np.concatenate([idx[:, [0, 1]], idx[:, [1, 2]], idx[:, [2, 0]]]).astype(np.int64)
    lo, hi = np.minimum(e[:, 0], e[:, 1]), np.maximum(e[:, 0], e[:, 1])
    m = int(idx.max()) + 1
    keys, inv = np.unique(lo * m + hi, return_inverse=True)
    net = np.zeros(len(keys), np.int64)
    np.add.at(net, inv, np.where(e[:, 0] < e[:, 1], 1, -1))
    a, b = np.divmod(keys, m)
    return float((np.abs(net) * np.linalg.norm(nodes[a] - nodes[b], axis=1)).sum())


def winding(q, tris, pairs=PAIRS):
    """generalised winding numbers of points q (p x 3) for triangles tris (m x 3 x 3), in chunks of points"""
    q = np.asarray(q, float).reshape(-1, 3)
    out = np.empty(len(q))
    step = max(1, pairs // max(len(tris), 1))
    for s in range(0, len(q), step):
        p = q[s:s + step, None, :]
        a = tris[None, :, 0, :] - p
        b = tris[None, :, 1, :] - p
        c = tris[None, :, 2, :] - p
        la, lb, lc = (np.linalg.norm(v, axis=2) for v in (a, b, c))
        det = np.einsum('pmi,pmi->pm', a, np.cross(b, c))
        den = la * lb * lc + np.einsum('pmi,pmi->pm', a, b) * lc + np.einsum('pmi,pmi->pm', b, c) * la \
            + np.einsum('pmi,pmi->pm', c, a) * lb
        out[s:s + step] = np.arctan2(det, den).sum(axis=1) / (2 * np.pi)
    return out


class CellMesh:
    """a cell's meshed copy and whether it can stand in for the cell (ok; why not); volume: the cell's (GProp's)"""

    def __init__(self, cell, volume=None):
        self.ok, self.why, self.size = False, None, 0
        self.tris = None
        faces = []
        try:
            tris = triangles_of(cell, faces)
        except Exception as error:      # noqa: BLE001 - any meshing trouble: OCC alone, as before
            self.why = 'meshing failed (%s)' % type(error).__name__
            return
        hole_area = hole_perimeter = 0.0
        for face, t in faces:
            if t is None:                   # a face BRepMesh left without triangles: a hole, if it is tiny
                from OCP.BRepGProp import BRepGProp
                from OCP.GProp import GProp_GProps
                pa, pl = GProp_GProps(), GProp_GProps()
                BRepGProp.SurfaceProperties_s(face, pa)
                BRepGProp.LinearProperties_s(face, pl)
                hole_area += abs(pa.Mass())
                hole_perimeter += pl.Mass()
        if tris is None or not len(tris) or hole_area > HOLE_AREA:
            self.why = 'a face without triangles'
            return
        self.size = len(tris)
        self.hole_area = hole_area
        nodes, idx = merged(tris)
        if not closed(idx) and not (hole_area and open_length(nodes, idx) <= 1.01 * hole_perimeter + 1e-6):
            self.why = 'not closed'
            return
        for face, t in faces:
            if t is None:
                continue
            astray = face_astray(face, t)
            if astray:
                self.why = 'a face astray: ' + astray
                return
        t = nodes[idx]
        c0 = 0.5 * (nodes.min(axis=0) + nodes.max(axis=0))          # about the copy's centre: a tiny hole's flux
        t0 = t - c0                                                     # depends on the origin
        vol = float(np.einsum('ij,ij->i', t0[:, 0], np.cross(t0[:, 1], t0[:, 2])).sum() / 6.0)
        area = float(0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum())
        if volume is None:
            from OCP.BRepGProp import BRepGProp
            from OCP.GProp import GProp_GProps
            props = GProp_GProps()
            BRepGProp.VolumeProperties_s(cell, props)
            volume = props.Mass()
        self.volume, self.mesh_volume, self.area = float(volume), vol, area
        size = float(np.linalg.norm(nodes.max(axis=0) - nodes.min(axis=0)))
        if not (volume > 0 and vol > 0 and abs(vol - volume) <= 2 * area * DEFLECTION + hole_area * size + 1e-9):
            self.why = 'volume %.9g, cell %.9g' % (vol, volume)
            return
        self.tris = t
        self._distance = _vtk_distance(nodes, idx)
        self.ok = True

    def verdicts(self, q):
        """(sure, inside) for points q: sure where the copy decides (see the module's notes)"""
        q = np.asarray(q, float).reshape(-1, 3)
        s = _signed(self._distance, q)
        sure = np.abs(s) > NEAR
        inside = np.zeros(len(q), bool)
        if sure.any():
            w = winding(q[sure], self.tris)
            r = np.rint(w)
            ok = (np.abs(w - r) < CLEAR) & ((r == 0) | (r == 1)) & ((r == 1) == (s[sure] < 0))
            rows = np.flatnonzero(sure)
            sure[rows[~ok]] = False
            inside[rows[ok]] = r[ok] == 1
        return sure, inside


def _vtk_distance(nodes, idx):
    from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
    from vtkmodules.vtkFiltersCore import vtkImplicitPolyDataDistance
    pts = vtkPoints()
    pts.SetData(numpy_to_vtk(np.ascontiguousarray(nodes, dtype=np.float64), deep=True))
    cells = vtkCellArray()
    cells.SetData(3, numpy_to_vtkIdTypeArray(np.ascontiguousarray(idx, dtype=np.int64).ravel(), deep=True))
    poly = vtkPolyData()
    poly.SetPoints(pts)
    poly.SetPolys(cells)
    f = vtkImplicitPolyDataDistance()
    f.SetInput(poly)
    f._poly = poly          # keep the data alive with the function
    return f


def _signed(f, q):
    from vtkmodules.util.numpy_support import numpy_to_vtk, vtk_to_numpy
    from vtkmodules.vtkCommonCore import vtkDoubleArray
    out = vtkDoubleArray()
    f.FunctionValue(numpy_to_vtk(np.ascontiguousarray(q, dtype=np.float64), deep=True), out)
    return vtk_to_numpy(out).copy()


class CellClassifier:
    """OCC's classifier for a cell (on its bounding faces: bounding_solid), with its meshed copy answering where it
    is sure from the (FIRST_OCC + 1)th candidate on (mesh False: OCC alone). volume: the cell's, if known. calls:
    candidates answered by OCC and by the mesh; internal: the cell's INTERNAL and EXTERNAL faces."""

    def __init__(self, cell, volume=None, first_occ=FIRST_OCC, mesh=True):
        self.cell, self.volume, self.first_occ, self.use_mesh = cell, volume, first_occ, mesh
        self.solid, self.internal = bounding_solid(cell)
        self.occ = None
        self.mesh = None
        self.calls = {'occ': 0, 'mesh': 0}
        self.memo = {}          # the caller's results for this cell (zone_fix.dense_samples keeps its points here)

    def occ_inside(self, q):
        if self.occ is None:
            self.occ = BRepClass3d_SolidClassifier(self.solid)
        self.calls['occ'] += 1
        self.occ.Perform(gp_Pnt(*map(float, q)), 1e-7)
        return self.occ.State() == TopAbs_IN

    def _meshed(self):
        if not self.use_mesh:
            return False
        if self.mesh is None:
            self.mesh = CellMesh(self.cell, self.volume)
        return self.mesh.ok

    def accept(self, qs, need):
        """the candidates qs that lie inside the cell, in their order, at most `need` of them: OCC's verdicts, the
        copy's where it is sure (once the cell has used its FIRST_OCC calls)"""
        out = []
        qs = np.asarray(qs, float).reshape(-1, 3)
        i = 0
        while i < len(qs) and len(out) < need:
            if self.calls['occ'] + self.calls['mesh'] < self.first_occ or not self._meshed():
                if self.occ_inside(qs[i]):
                    out.append(qs[i])
                i += 1
                continue
            block = qs[i:i + BLOCK]
            sure, inside = self.mesh.verdicts(block)
            for j in range(len(block)):
                if sure[j]:
                    self.calls['mesh'] += 1
                    v = bool(inside[j])
                else:
                    v = self.occ_inside(block[j])
                i += 1
                if v:
                    out.append(block[j])
                    if len(out) >= need:
                        break
        return out

    def inside_one(self, q):
        """one point's verdict, as accept"""
        return bool(self.accept(np.asarray(q, float)[None, :], 1))
