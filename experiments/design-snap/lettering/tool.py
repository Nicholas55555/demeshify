"""The lettering of a mask (detect.py) as exact solids: per region, the union of each cap's outline extruded from its
level to the host plane. Engraved lettering: the material the letters take away; embossed: what they add. Walls
square to the host, one planar face per straight run of the outline (the STL's own polylines), floors and islands
one face each.

usage: python -I tool.py <mask.json> <stl> <out.step> [--v516 <step> --trial <out folder>]
Checks each tool: valid, volume against the caps' area x depth, every STL vertex of the lettering on its boundary.
With --v516: a trial on v0.5.16 cut down to each region's box (+2 mm): its lettering filled (v0.5.16 + tool for
engraved), then put back (a) by splicing v0.5.16 into the splice box and (b) by cutting the tool; each against the
crop of v0.5.16 (volume, faces, validity, the STL's lettering vertices).
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import numpy as np
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepGProp import BRepGProp
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakePrism
from OCP.GProp import GProp_GProps
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt, gp_Vec
from OCP.IFSelect import IFSelect_RetDone
from OCP.ShapeFix import ShapeFix_Face
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import TopAbs_FACE, TopAbs_IN, TopAbs_ON, TopAbs_OUT, TopAbs_SOLID
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedMapOfShape, TopTools_ListOfShape
from OCP.TopoDS import TopoDS, TopoDS_Compound
from OCP.BRep import BRep_Builder

sys.path.insert(0, __file__.replace('\\', '/').rsplit('/', 1)[0])
from detect import read_stl  # noqa: E402


def count(shape, kind=TopAbs_FACE):
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, found)
    return found.Extent()


def volume(shape):
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass()


def valid(shape):
    return BRepCheck_Analyzer(shape).IsValid()


def unify(shape):
    u = ShapeUpgrade_UnifySameDomain(shape, True, True, False)
    u.SetLinearTolerance(1e-6)
    u.SetAngularTolerance(1e-7)
    u.Build()
    return u.Shape()


def polygon(points):
    make = BRepBuilderAPI_MakePolygon()
    for p in points:
        make.Add(gp_Pnt(*map(float, p)))
    make.Close()
    return make.Wire()


def signed_area(uv):
    x, y = uv[:, 0], uv[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def inside(point, uv):
    """even-odd test of a 2-D point in a polygon"""
    x, y = point
    xs, ys = uv[:, 0], uv[:, 1]
    xn, yn = np.roll(xs, -1), np.roll(ys, -1)
    crosses = ((ys > y) != (yn > y)) & (x < (xn - xs) * (y - ys) / np.where(yn != ys, yn - ys, 1e-300) + xs)
    return bool(crosses.sum() % 2)


def fuse_all(shapes):
    if len(shapes) == 1:
        return shapes[0]
    arguments, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    arguments.Append(shapes[0])
    for s in shapes[1:]:
        tools.Append(s)
    fuse = BRepAlgoAPI_Fuse()
    fuse.SetArguments(arguments)
    fuse.SetTools(tools)
    fuse.SetFuzzyValue(1e-7)
    fuse.Build()
    if not fuse.IsDone():
        raise RuntimeError('fuse failed')
    return fuse.Shape()


def enclosed_triangles(region):
    """the region's triangles less those of letters a face cuts through (the tool leaves those to a splice)"""
    cut = {t for c in region.get('cut_components', []) for t in c['triangles']}
    return np.array([t for t in region['triangles'] if t not in cut], dtype=int)


def region_tool(region):
    """the union of the region's cap prisms, and the caps' area x depth it should hold"""
    normal = np.array(region['frame']['normal'], float)
    u, v = np.array(region['frame']['u'], float), np.array(region['frame']['v'], float)
    offset = float(region['host']['offset'])
    prisms, expected = [], 0.0
    for cap in region['caps']:
        level = float(cap['level_mm'])
        loops = [np.array(loop, float) for loop in cap['loops']]
        uv = [np.c_[loop @ u, loop @ v] for loop in loops]
        areas = [signed_area(p) for p in uv]
        outers = [k for k, a in enumerate(areas) if a > 0]
        holes = [k for k, a in enumerate(areas) if a <= 0]
        owner = {}
        for h in holes:                       # each hole into the smallest outer loop around it
            around = [k for k in outers if inside(uv[h][0], uv[k])]
            if around:
                owner.setdefault(min(around, key=lambda k: areas[k]), []).append(h)
        plane = gp_Pln(gp_Pnt(*(normal * (offset + level))), gp_Dir(*normal))
        for k in outers:
            make = BRepBuilderAPI_MakeFace(plane, polygon(loops[k]), True)
            for h in owner.get(k, []):
                make.Add(polygon(loops[h][::-1]))
            fix = ShapeFix_Face(make.Face())
            fix.FixOrientation()
            fix.Perform()
            face = fix.Face()
            expected += (areas[k] + sum(areas[h] for h in owner.get(k, []))) * abs(level)
            prisms.append(BRepPrimAPI_MakePrism(face, gp_Vec(*(normal * (-level)))).Shape())
    return unify(fuse_all(prisms)), expected, len(prisms)


def triangles_of(shape, deflection=1e-3):
    """the shape's faces meshed (planar polygon faces mesh exactly): (k, 3, 3) corners"""
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopLoc import TopLoc_Location
    BRepMesh_IncrementalMesh(shape, deflection, False, 0.1, True)
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, found)
    out = []
    for i in range(1, found.Extent() + 1):
        face = TopoDS.Face_s(found.FindKey(i))
        where = TopLoc_Location()
        mesh = BRep_Tool.Triangulation_s(face, where)
        if mesh is None:
            continue
        move = where.Transformation()
        nodes = np.array([[p.X(), p.Y(), p.Z()] for p in
                          (mesh.Node(k).Transformed(move) for k in range(1, mesh.NbNodes() + 1))])
        for k in range(1, mesh.NbTriangles() + 1):
            a, b, c = mesh.Triangle(k).Get()
            out.append(nodes[[a - 1, b - 1, c - 1]])
    return np.array(out)


def point_triangle_distance(p, tri):
    """distance from each point p (n,3) to each matching triangle tri (n,3,3) (Ericson, closest point on triangle)"""
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = np.einsum('ij,ij->i', ab, ap), np.einsum('ij,ij->i', ac, ap)
    bp = p - b
    d3, d4 = np.einsum('ij,ij->i', ab, bp), np.einsum('ij,ij->i', ac, bp)
    cp = p - c
    d5, d6 = np.einsum('ij,ij->i', ab, cp), np.einsum('ij,ij->i', ac, cp)
    va, vb, vc = d3 * d6 - d5 * d4, d5 * d2 - d1 * d6, d1 * d4 - d3 * d2
    denom = np.where(va + vb + vc != 0, va + vb + vc, 1e-300)
    v, w = vb / denom, vc / denom
    closest = a + ab * v[:, None] + ac * w[:, None]                       # inside the face
    with np.errstate(divide='ignore', invalid='ignore'):
        cases = [
            ((d1 <= 0) & (d2 <= 0), a),
            ((d3 >= 0) & (d4 <= d3), b),
            ((d6 >= 0) & (d5 <= d6), c),
            ((vc <= 0) & (d1 >= 0) & (d3 <= 0), a + ab * np.clip(d1 / (d1 - d3), 0, 1)[:, None]),
            ((vb <= 0) & (d2 >= 0) & (d6 <= 0), a + ac * np.clip(d2 / (d2 - d6), 0, 1)[:, None]),
            ((va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0),
             b + (c - b) * np.clip((d4 - d3) / ((d4 - d3) + (d5 - d6)), 0, 1)[:, None]),
        ]
    done = np.zeros(len(p), bool)
    for mask, point in cases:
        take = mask & ~done
        closest[take] = point[take]
        done |= take
    return np.linalg.norm(p - closest, axis=1)


def distances(shape, points, near=24):
    """each point's distance to the shape's boundary (meshed; candidates by triangle centre)"""
    from scipy.spatial import cKDTree
    tri = triangles_of(shape)
    centres = tri.mean(axis=1)
    tree = cKDTree(centres)
    best = np.full(len(points), np.inf)
    k = min(near, len(tri))
    _, idx = tree.query(points, k=k)
    idx = idx.reshape(len(points), -1)
    for j in range(idx.shape[1]):
        best = np.minimum(best, point_triangle_distance(points, tri[idx[:, j]]))
    # a long thin triangle's centre can be far from a point on it: check the worst points against every triangle
    worst = np.argsort(-best)[:50]
    for i in worst:
        best[i] = point_triangle_distance(np.repeat(points[i:i + 1], len(tri), axis=0), tri).min()
    return best


def classify(shape, points, tol=2e-5):
    """points on the boundary within `tol`, and the largest distance (meshed boundary; see distances)"""
    if not len(points):
        return {'on': 0, 'off': 0, 'largest_distance_mm': None, 'at': None}
    d = distances(shape, np.asarray(points, float))
    i = int(np.argmax(d))
    return {'on': int((d <= tol).sum()), 'off': int((d > tol).sum()), 'largest_distance_mm': float(d[i]),
            'at': [round(float(x), 4) for x in points[i]]}


def classify_exact(shape, points, tol=2e-5):
    """how many points lie on the solid's boundary (within `tol`: a float32 vertex on a straight run is off it by up to
    half a unit in the last place, about 1e-5 mm at 150 mm), and the largest distance of any to the boundary"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    states = {TopAbs_IN: 0, TopAbs_ON: 0, TopAbs_OUT: 0}
    largest, where = 0.0, None
    for p in points:
        point = gp_Pnt(*map(float, p))
        s = BRepClass3d_SolidClassifier(shape, point, tol).State()
        states[s] = states.get(s, 0) + 1
        if s != TopAbs_ON:
            d = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(point).Vertex(), shape)
            gap = d.Value() if d.IsDone() else float('inf')
            if gap > largest:
                largest, where = gap, [round(float(x), 4) for x in p]
    return {'on': states[TopAbs_ON], 'in': states[TopAbs_IN], 'out': states[TopAbs_OUT],
            'largest_distance_mm': largest, 'at': where}


def read_step(path):
    reader = STEPControl_Reader()
    if reader.ReadFile(path) != IFSelect_RetDone:
        raise RuntimeError(f'cannot read {path}')
    reader.TransferRoots()
    return reader.OneShape()


def boolean(kind, a, b):
    op = {'common': BRepAlgoAPI_Common, 'cut': BRepAlgoAPI_Cut, 'fuse': BRepAlgoAPI_Fuse}[kind](a, b)
    if not op.IsDone():
        raise RuntimeError(f'{kind} failed')
    return op.Shape()


def box_of(lo, hi):
    return BRepPrimAPI_MakeBox(gp_Pnt(*map(float, lo)), gp_Pnt(*map(float, hi))).Shape()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mask')
    parser.add_argument('stl')
    parser.add_argument('out')
    parser.add_argument('--v516')
    parser.add_argument('--trial')
    args = parser.parse_args()
    import os
    if os.name == 'nt':                               # below normal: other sessions measure times on this machine
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
    mask = json.load(open(args.mask, encoding='utf-8'))
    vertices, faces, digest = read_stl(args.stl)
    if digest != mask['stl']['sha256'] or len(faces) != mask['stl']['triangles']:
        raise SystemExit('the STL is not the one the mask was made from')
    builder, compound = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(compound)
    report = {'part': mask['part'], 'regions': []}
    original = read_step(args.v516) if args.v516 else None
    for region in mask['regions']:
        t0 = time.perf_counter()
        if not region['caps']:                        # only letters a face cuts through: a splice puts them back
            tool = None
            row = {'name': region['name'], 'relief': region['relief'], 'prisms': 0,
                   'note': 'no enclosed letters: no tool; the cut letters are left to a splice'}
        else:
            tool, expected, prisms = region_tool(region)
            lettering = vertices[np.unique(faces[enclosed_triangles(region)])]
            row = {'name': region['name'], 'relief': region['relief'], 'prisms': prisms, 'faces': count(tool),
                   'solids': count(tool, TopAbs_SOLID), 'valid': valid(tool), 'volume_mm3': round(volume(tool), 6),
                   'caps_area_x_depth_mm3': round(expected, 6), 'lettering_vertices': len(lettering),
                   'vertices_on_tool': classify(tool, lettering), 'seconds': round(time.perf_counter() - t0, 2)}
            builder.Add(compound, tool)
        if original is not None:
            row['trial'] = trial(original, tool, region, vertices, faces, args.trial, mask['part'])
        report['regions'].append(row)
        print(json.dumps(row), flush=True)
    writer = STEPControl_Writer()
    writer.Transfer(compound, STEPControl_AsIs)
    writer.Write(args.out)
    json.dump(report, open(args.out.rsplit('.', 1)[0] + '.json', 'w', encoding='utf-8'), indent=1)
    print('wrote', args.out)


def trial(original, tool, region, vertices, faces, folder, part):
    """v0.5.16 cut down to the region, its lettering filled, then put back two ways."""
    t0 = time.perf_counter()
    lo, hi = np.array(region['box'][0]) - 2.0, np.array(region['box'][1]) + 2.0
    crop = unify(boolean('common', original, box_of(lo, hi)))
    engraved = region['relief'] == 'engraved'
    # the route's solid stands in as v0.5.16 with the host face carried across: a slab over the footprint's
    # rectangle on the host, 0.05 mm past the lettering's depth, filled (engraved) or taken off (embossed)
    normal = np.array(region['frame']['normal'], float)
    u, v = np.array(region['frame']['u'], float), np.array(region['frame']['v'], float)
    (u0, v0), (u1, v1) = np.array(region['box_uv'][0]) - 0.05, np.array(region['box_uv'][1]) + 0.05
    base = normal * float(region['host']['offset'])
    corners = [base + a * u + b * v for a, b in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))]
    reach = float(region['depth_mm']) + 0.05
    slab = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(polygon(corners), True).Face(),
                                 gp_Vec(*(normal * (-reach if engraved else reach)))).Shape()
    filled = unify(boolean('fuse', crop, slab) if engraved else boolean('cut', crop, slab))
    splice = box_of(*region['box'])
    spliced = unify(boolean('fuse', boolean('cut', filled, splice), boolean('common', crop, splice)))
    if tool is None:
        rebuilt = filled
    else:
        rebuilt = unify(boolean('cut', filled, tool) if engraved else boolean('fuse', filled, tool))
    lettering = vertices[np.unique(faces[np.array(region['triangles'])])]
    enclosed = vertices[np.unique(faces[enclosed_triangles(region)])] if tool is not None else lettering[:0]
    out = {'crop_faces': count(crop), 'crop_volume_mm3': round(volume(crop), 6), 'crop_valid': valid(crop),
           'filled_faces': count(filled), 'filled_valid': valid(filled),
           'filled_volume_change_mm3': round(volume(filled) - volume(crop), 6)}
    for name, shape, points in (('a_spliced', spliced, lettering), ('b_cut', rebuilt, enclosed)):
        out[name] = {'faces': count(shape), 'valid': valid(shape), 'solids': count(shape, TopAbs_SOLID),
                     'volume_change_mm3': round(volume(shape) - volume(crop), 6),
                     'lettering_vertices': classify(shape, points)}
    out['b_cut']['note'] = ('enclosed letters only: letters a face cuts through are left to a splice'
                            if region.get('cut_components') else 'every letter')
    if folder:
        import os
        os.makedirs(folder, exist_ok=True)
        for name, shape in (('crop', crop), ('filled', filled), ('a_spliced', spliced), ('b_cut', rebuilt)):
            writer = STEPControl_Writer()
            writer.Transfer(shape, STEPControl_AsIs)
            writer.Write(f'{folder}/{part}-{region["name"]}-{name}.step')
    out['seconds'] = round(time.perf_counter() - t0, 2)
    return out


if __name__ == '__main__':
    main()
