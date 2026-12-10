"""patch_census.py <step> <reports root> <out dir> [--part NNN-name] [--pass pass.json] [--zoom N]

What the grouping pass sees in a part, before any fitting: for every patch it would form,
- faces, area, centre and size;
- how its boundary turns (windowed, as the pass chooses corners): turns over 30 and over 60 degrees. A four-sided face
  fits a patch with four clear corners; more, or turns inside a side, make it crease or fold;
- its border runs: the face across (kind, area, facet material or design face), and how the facets meet it (tangent
  under TANGENT_DEG, crease over CREASE_DEG, else a kink), and whether the tangency rule would refuse the patch;
- how far its facet normals spread (degrees from their mean): a patch that wraps round more than 90 degrees is hard
  for one four-sided face;
- with --pass, the outcome the pass gave it.
Writes census.json and census.md, and with VTK an overview picture (patches coloured) and one zoom per patch for the
N largest (default 10).
"""
import json
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import grouping_pass as GP  # noqa: E402
import regions as R  # noqa: E402
from brep_index import BrepIndex, only_solid, read_step  # noqa: E402
from patchdata import StlPoints, stl_path_for  # noqa: E402
from process import windowed_turning  # noqa: E402


def surface_info(face, kind):
    """Radius, axis and the like of an analytic face, for telling a blend from a wall or a hole."""
    from OCP.BRep import BRep_Tool
    from OCP.GeomAdaptor import GeomAdaptor_Surface
    s = GeomAdaptor_Surface(BRep_Tool.Surface_s(face))

    def ax(a):
        d, o = a.Direction(), a.Location()
        return dict(axis=[round(d.X(), 4), round(d.Y(), 4), round(d.Z(), 4)],
                    origin=[round(o.X(), 3), round(o.Y(), 3), round(o.Z(), 3)])
    try:
        if kind == 'cylinder':
            c = s.Cylinder()
            return dict(radius=round(c.Radius(), 4), **ax(c.Axis()))
        if kind == 'cone':
            c = s.Cone()
            return dict(ref_radius=round(c.RefRadius(), 4), semi_angle_deg=round(math.degrees(c.SemiAngle()), 3),
                        **ax(c.Axis()))
        if kind == 'torus':
            t = s.Torus()
            return dict(major_radius=round(t.MajorRadius(), 4), minor_radius=round(t.MinorRadius(), 4), **ax(t.Axis()))
        if kind == 'sphere':
            sp = s.Sphere()
            c = sp.Location()
            return dict(radius=round(sp.Radius(), 4), centre=[round(c.X(), 3), round(c.Y(), 3), round(c.Z(), 3)])
    except Exception as exc:                        # noqa: BLE001
        return dict(error=str(exc))
    return {}


def opt(args, name, default=None):
    if name in args:
        k = args.index(name)
        v = args[k + 1]
        del args[k:k + 2]
        return v
    return default


def main():
    args = sys.argv[1:]
    part = opt(args, '--part')
    pass_json = opt(args, '--pass')
    zoom = int(opt(args, '--zoom', '10'))
    step, reports, out = args[0], args[1], args[2]
    os.makedirs(out, exist_ok=True)
    idx = BrepIndex(only_solid(read_step(step)))
    stl = StlPoints(stl_path_for(part + '.step' if part else step, reports))
    pp = GP.PartPass(idx, stl)
    cand = pp.cand
    outcome = {}
    if pass_json:
        d = json.load(open(pass_json, encoding='utf-8'))
        for k, v in d.get('refused', {}).items():
            outcome[int(k)] = 'refused: ' + v
        for k, v in d.get('split', {}).items():
            outcome[int(k)] = 'cut in two: ' + v
        for k in d.get('faces_by_patch', {}):
            outcome.setdefault(int(k), 'applied')
    owner = {}
    for p in pp.patches:
        for f in p.region.faces:
            owner[f] = p.pid
    rows = []
    met = {}                                        # curved design faces some patch meets tangentially
    for p in pp.patches:
        reg = p.region
        faces = reg.faces
        area = float(idx.area[faces].sum())
        w = idx.area[faces][:, None]
        centre = (idx.centre[faces] * w).sum(0) / w.sum()
        pts_all = np.array([idx.point[v] for v in reg.vertices])
        size = float(np.linalg.norm(pts_all.max(0) - pts_all.min(0)))
        normals = idx.normal[faces]
        mean = (normals * w).sum(0)
        mean /= max(np.linalg.norm(mean), 1e-300)
        spread = float(np.degrees(np.arccos(np.clip(normals @ mean, -1, 1))).max())
        row = dict(patch=p.pid, faces=len(faces), area_mm2=round(area, 3), centre=[round(float(x), 3) for x in centre],
                   size_mm=round(size, 3), loops=len(reg.loops), pinched=bool(reg.pinched),
                   normal_spread_deg=round(spread, 1), outcome=outcome.get(p.pid, ''))
        if reg.loops:
            loop = reg.loops[0]
            pts = np.array([idx.point[v0] for _, v0, _ in loop])
            nrm = np.array([idx.normal[reg.inner_face(e)] for e, _, _ in loop])
            turns = windowed_turning(pts, nrm)
            row.update(boundary_mm=round(float(np.linalg.norm(np.roll(pts, -1, 0) - pts, axis=1).sum()), 3),
                       turns_over_30=int((np.abs(turns) > 30).sum()), turns_over_60=int((np.abs(turns) > 60).sum()),
                       total_turning_deg=round(float(turns.sum()), 1))
            runs = []
            refuse = None
            for nb, items in reg.runs(loop):
                angs = [reg.border_angle(e) for e, _, _ in items]
                angs = [a for a in angs if not math.isnan(a)]
                med = float(np.median(angs)) if angs else float('nan')
                cls = 'tangent' if med < GP.TANGENT_DEG else ('crease' if med > GP.CREASE_DEG else 'kink')
                length = float(sum(idx.edge_length[e] for e, _, _ in items))
                design = (idx.kind[nb] in GP.DESIGN_KINDS and not cand[nb] and idx.area[nb] >= GP.DESIGN_MIN_MM2)
                run = dict(face=int(nb), kind=idx.kind[nb], area_mm2=round(float(idx.area[nb]), 2),
                           patch=owner.get(nb), facet_material=bool(cand[nb]), design=bool(design),
                           angle_deg=round(med, 1), contact=cls, length_mm=round(length, 3))
                if design and idx.kind[nb] != 'plane' and owner.get(nb) is None:
                    share = pp.tangent_share(nb)
                    run.update(tangent_share=round(share, 3), blend=share >= GP.BLEND_TANGENT_SHARE)
                    if cls == 'tangent' and nb not in met:
                        met[nb] = dict(face=int(nb), kind=idx.kind[nb], area_mm2=round(float(idx.area[nb]), 2),
                                       tangent_share=round(share, 3), blend=share >= GP.BLEND_TANGENT_SHARE,
                                       **surface_info(idx.face(nb), idx.kind[nb]))
                    if cls == 'tangent':
                        met[nb].setdefault('patches', []).append(p.pid)
                runs.append(run)
                if cls == 'tangent' and design and owner.get(nb) is None and refuse is None:
                    refuse = 'tangent to design face %d (%s, %.1f mm2)' % (nb, idx.kind[nb], idx.area[nb])
            rail = [r['contact'] == 'tangent' and r['patch'] is None for r in runs]
            switches = sum(1 for i in range(len(rail)) if rail[i] != rail[i - 1]) if len(rail) > 1 else 0
            row.update(strip=switches == 4, rail_switches=switches)
            row.update(runs=runs, tangency_refusal=refuse,
                       contacts={c: sum(1 for r in runs if r['contact'] == c) for c in ('tangent', 'kink', 'crease')})
        rows.append(row)
    rows.sort(key=lambda r: -r['faces'])
    with open(os.path.join(out, 'census.json'), 'w', encoding='utf-8') as fh:
        json.dump(dict(step=step, faces=idx.nf, patches=rows, tangent_design_faces=list(met.values())), fh, indent=1)
    print('curved design faces met tangentially (blend = tangent to its neighbours along >= %.0f%% of its boundary):'
          % (100 * GP.BLEND_TANGENT_SHARE))
    for m in sorted(met.values(), key=lambda m: -m['area_mm2']):
        print('  face %d %s %.1f mm2, tangent share %.2f -> %s; %s; patches %s' % (
            m['face'], m['kind'], m['area_mm2'], m['tangent_share'], 'blend' if m['blend'] else 'design face',
            {k: v for k, v in m.items() if k in ('radius', 'ref_radius', 'semi_angle_deg', 'major_radius',
                                                 'minor_radius', 'axis', 'origin', 'centre')}, m.get('patches')))
    lines = ['| patch | faces | area mm2 | size mm | normal spread deg | turns >30 / >60 | runs tangent / kink / crease '
             '| strip (rail switches) | tangency rule | outcome | centre |', '|' + '---|' * 11]
    for r in rows:
        c = r.get('contacts', {})
        lines.append('| %d | %d | %.1f | %.1f | %.0f | %s / %s | %s / %s / %s | %s (%s) | %s | %s | %s |' % (
            r['patch'], r['faces'], r['area_mm2'], r['size_mm'], r['normal_spread_deg'], r.get('turns_over_30', '-'),
            r.get('turns_over_60', '-'), c.get('tangent', '-'), c.get('kink', '-'), c.get('crease', '-'),
            'yes' if r.get('strip') else 'no', r.get('rail_switches', '-'),
            r.get('tangency_refusal') or '-', (r['outcome'] or '-')[:60], r['centre']))
    with open(os.path.join(out, 'census.md'), 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines) + '\n')
    print('\n'.join(lines[:2 + 25]))
    try:
        from render import render
    except Exception as exc:                       # no VTK: tables only
        print('no pictures:', exc)
        return
    groups = [pp.patches[r['patch']].region.faces for r in rows]
    render(idx.shape, os.path.join(out, 'overview-a.png'), groups, (1, -1, 1), kinds=idx.kind)
    render(idx.shape, os.path.join(out, 'overview-b.png'), groups, (-1, 1, -1), kinds=idx.kind)
    for r in rows[:zoom]:
        render(idx.shape, os.path.join(out, 'patch-%03d.png' % r['patch']), [pp.patches[r['patch']].region.faces],
               (1, -1, 1), focus=r['centre'], reach=max(3 * r['size_mm'], 2.0), kinds=idx.kind)


if __name__ == '__main__':
    main()
