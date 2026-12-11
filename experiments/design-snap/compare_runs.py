"""Compare pilot runs (Benchmark-Rebuild output folders, one per pilot) between two run sets: route, tier, faces, the
STL-surface facts that matter, deviation and seconds; the design-snap summary of the second set.

usage: python -I compare_runs.py <runs before> <runs after> [<v0.5.16 release record folder>]
"""
import csv
import json
import sys
from pathlib import Path

KEYS = ('faces', 'triangle_faces', 'edges_stating_a_gap', 'largest_stated_gap_mm', 'drawn_whole_on_straight_edges',
        'flat_faces', 'cylinder_faces', 'cone_faces', 'torus_faces', 'sphere_faces', 'ends_on_facets',
        'curved_patches_cut_to_their_clear_strips', 'triangles_given_up_by_flat_faces', 'rolling_ball_fillets',
        'max_deviation_mm', 'tier')


def load(folder):
    folder = Path(folder)
    if (folder / 'summary.csv').exists():                 # a release record: one folder with all parts
        rows = {}
        with open(folder / 'summary.csv', encoding='utf-8') as handle:
            for row in csv.DictReader(handle):
                rows[row['folder'][:3]] = folder / row['folder']
        return rows
    out = {}
    for sub in sorted(folder.iterdir()):
        if sub.is_dir():
            runs = [p for p in sub.iterdir() if p.is_dir()]
            if runs:
                out[sub.name] = runs[0]
    return out


def facts(run):
    report = json.load(open(run / 'report.json', encoding='utf-8'))
    on_mesh = report['stages'].get('on_mesh') or {}
    result = report['stages'].get('result') or {}
    seconds = report.get('worker_elapsed_seconds')
    return report, on_mesh, result, seconds


before, after = load(sys.argv[1]), load(sys.argv[2])
release = load(sys.argv[3]) if len(sys.argv) > 3 else {}
for key in sorted(after):
    if key not in before or not (after[key] / 'report.json').exists() or not (before[key] / 'report.json').exists():
        continue
    rb, ob, resb, sb = facts(before[key])
    ra, oa, resa, sa = facts(after[key])
    print(f'== {key} {after[key].name}: route {resb.get("route")} -> {resa.get("route")}, '
          f'seconds {sb} -> {sa}, status {rb.get("status")} -> {ra.get("status")}')
    if key in release:
        rr, orr, resr, sr = facts(release[key])
        print(f'   release v0.5.16: faces {orr.get("faces")} gap edges {orr.get("edges_stating_a_gap")} '
              f'largest {orr.get("largest_stated_gap_mm")} triangles {orr.get("triangle_faces")} seconds {sr}')
    for name in KEYS:
        va, vb = ob.get(name), oa.get(name)
        mark = '' if va == vb else '   <--'
        print(f'   {name:42s} {va!s:>28s} -> {vb!s:<28s}{mark}')
    snap = oa.get('design_snap')
    if snap:
        print('   design snap: kept', snap.get('kept'), 'largest move um',
              {k: round(v * 1000, 4) for k, v in (snap.get('largest_move_mm') or {}).items()},
              'pass s', snap.get('seconds'), 'curved changed', len(snap.get('curved_surfaces_changed', [])),
              'flat changed', snap.get('flat_faces_changed'))
