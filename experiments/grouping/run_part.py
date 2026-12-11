"""Run the grouping pass on one v0.5.16 STEP and write the result.

usage: python -I run_part.py <step> <reports root> <out.step> [--only 0,1] [--exclude 3,4] [--json out.json]
       [--png out.png] [--part NNN-name] [--set NAME=VALUE ...]

--part names the part when the STEP is not named after it (e.g. the feature route's hybrid.step): its STL is then
read from <reports root>/<part>/report.json.

Prints and (with --json) saves: faces before/after, patches by outcome, refusals with reasons, fit distances, new edge
tolerances, validity, volume change, time.
"""
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import surgery as SG  # noqa: E402
from brep_index import BrepIndex, only_solid, read_step  # noqa: E402
import grouping_pass as GP  # noqa: E402
from grouping_pass import PartPass  # noqa: E402
from patchdata import StlPoints, stl_path_for  # noqa: E402


def opt(args, name, default=None):
    if name in args:
        k = args.index(name)
        v = args[k + 1]
        del args[k:k + 2]
        return v
    return default


def main():
    args = sys.argv[1:]
    only = opt(args, '--only')
    exclude = opt(args, '--exclude')
    js = opt(args, '--json')
    png = opt(args, '--png')
    smooth = opt(args, '--smooth')
    part = opt(args, '--part')
    sets = []
    while '--set' in args:                      # --set NAME=VALUE overrides a grouping_pass constant (experiments)
        sets.append(opt(args, '--set'))
    for item in sets:
        name, value = item.split('=', 1)
        old = getattr(GP, name)
        setattr(GP, name, type(old)(float(value)) if not isinstance(old, bool) else value not in ('0', 'False', 'false'))
        print('set %s = %r (was %r)' % (name, getattr(GP, name), old))
    step, reports, out = args[0], args[1], args[2]
    t0 = time.perf_counter()
    idx = BrepIndex(only_solid(read_step(step)))
    stl = StlPoints(stl_path_for(part + '.step' if part else step, reports))
    t_index = time.perf_counter() - t0
    _, _, _, vol0 = SG.check(idx.shape)
    pp = PartPass(idx, stl, only=None if only is None else {int(x) for x in only.split(',')},
                  exclude=() if exclude is None else [int(x) for x in exclude.split(',')])
    if smooth is not None:
        pp.smooth = float(smooth)
    print('%s: %d faces, %d patches (%.1f s to index)' % (os.path.basename(step), idx.nf, len(pp.patches), t_index))
    solid = None
    for attempt in range(30):
        result = pp.run()
        if result is None:
            print('nothing to do')
            break
        removed, replaced, new_faces = result
        pp.apply_moves()
        pp.finalise_edges()
        # an edge whose 3D curve and pcurves part by more than the deviation limit: refuse its patches
        bad_edge_patches = set()
        for b in pp.borders:
            for pc in b.pieces:
                if pc['dev'] > 0.005:
                    bad_edge_patches |= {key for (kind, key), _ in b.sides if kind == 'patch'}
        if bad_edge_patches:
            print('  edges off their faces: patches %s' % sorted(bad_edge_patches))
            pp.rollback()
            for pid in bad_edge_patches:
                p = pp.patches[pid]
                if p.mode == 'absorb' and pid not in pp.force_freeform:
                    pp.force_freeform.add(pid)
                else:
                    pp.refused[pid] = 'edge off its faces'
            solid = None
            continue
        solid = SG.assemble(idx, removed, replaced, new_faces, pp.new_face_shell)
        valid, closed, bad, vol = SG.check(solid)
        if valid and closed:
            break
        # find the patches behind the faulty faces, roll back, refuse them, plan again
        bad_patches = set()
        for f, nf in replaced.items():
            if not SG.BRepCheck_Analyzer(nf).IsValid():
                bad_patches |= pp.retrim_patches[f]
        for nf in new_faces:
            if not SG.BRepCheck_Analyzer(nf).IsValid():
                bad_patches.add(pp.new_face_patch[id(nf)])
        details = SG.check_details(solid, limit=6)
        print('  attempt %d: valid %s closed %s (%d bad edges); faulty patches %s; %s' % (
            attempt, valid, closed, bad, sorted(bad_patches), [(k, s) for k, s, _ in details]))
        pp.rollback()
        if not bad_patches:
            # nothing local found: refuse the largest active patch and try again
            biggest = max(pp.active.values(), key=lambda p: len(p.region.faces))
            bad_patches = {biggest.pid}
        for pid in bad_patches:
            p = pp.patches[pid]
            if p.mode == 'absorb' and pid not in pp.force_freeform:
                pp.force_freeform.add(pid)
            else:
                pp.refused[pid] = 'faulty face after assembly'
        solid = None
    seconds = time.perf_counter() - t0
    report = dict(part=os.path.basename(step), faces_before=idx.nf, patches=len(pp.patches), seconds=round(seconds, 1),
                  refused={str(k): v for k, v in pp.refused.items()},
                  split={str(k): v for k, v in getattr(pp, 'split_parents', {}).items()})
    if solid is not None:
        valid, closed, bad, vol = SG.check(solid)
        modes = {}
        for p in pp.active.values():
            modes[p.mode] = modes.get(p.mode, 0) + 1
        fit = [p.fit_dist[~np.isnan(p.fit_dist)] for p in pp.active.values() if p.mode == 'freeform']
        fit = np.concatenate(fit) if fit else np.zeros(0)
        absorb = [p.absorb_dist for p in pp.active.values() if p.mode == 'absorb']
        devs = np.array(pp.edge_devs)
        faces_after = idx.nf - sum(len(p.region.faces) for p in pp.active.values()) + modes.get('freeform', 0)
        mesh_devs = [getattr(p, 'mesh_dev', None) for p in pp.active.values() if p.mode == 'freeform']
        mesh_devs = [m for m in mesh_devs if m is not None]
        report.update(chord_error=pp.chord, mesh_tol=pp.mesh_tol, face_to_mesh_max=max(mesh_devs) if mesh_devs else None)
        report.update(faces_after=faces_after, modes=modes, valid=valid, closed=closed, volume_before=vol0, volume_after=vol,
                      volume_change=vol - vol0,
                      freeform_fit_max=float(fit.max()) if len(fit) else None,
                      freeform_fit_p95=float(np.percentile(fit, 95)) if len(fit) else None,
                      absorb_max=max(absorb) if absorb else None,
                      new_edges=len(devs), new_edges_over_1e6=int((devs > 1e-6).sum()), new_edge_dev_max=float(devs.max()) if len(devs) else None,
                      junctions=len(pp.junction_pos), junctions_moved=len(pp.moves), junctions_pinned=len(pp.pinned),
                      faces_by_patch={str(p.pid): len(p.region.faces) for p in pp.active.values()},
                      creased_faces=sum(1 for p in pp.active.values() if p.mode == 'freeform'
                                        and getattr(p, 'crease', 0.0) > GP.CREASE_REPORT_DEG),
                      worst_crease_deg=max([getattr(p, 'crease', 0.0) for p in pp.active.values()
                                            if p.mode == 'freeform'] or [0.0]),
                      fusion_split_estimate=sum(getattr(p, 'fusion_splits', 0) for p in pp.active.values()
                                                if p.mode == 'freeform'),
                      layouts={k: sum(1 for p in pp.active.values() if p.mode == 'freeform'
                                      and getattr(p, 'layout', 'turning') == k) for k in ('strip', 'turning')},
                      relaxed_blend_faces={str(k): v for k, v in sorted(pp.relaxed_faces.items())})
        from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
        w = STEPControl_Writer()
        w.Transfer(solid, STEPControl_AsIs)
        w.Write(out)
        back = read_step(out)
        rv, rc, rb, rvol = SG.check(back)
        report.update(reread_valid=rv, reread_closed=rc, reread_volume=rvol, step=out, step_bytes=os.path.getsize(out))
        if png:
            from render import render
            idx2 = BrepIndex(solid)
            news = [k for k in range(idx2.nf) if idx2.kind[k] == 'bspline']
            render(solid, png, [news], (1, -1, 1), kinds=idx2.kind, edges=False)
    print(json.dumps(report, indent=1, default=float))
    if js:
        with open(js, 'w', encoding='utf-8') as fh:
            json.dump(report, fh, indent=1, default=float)


if __name__ == '__main__':
    main()
