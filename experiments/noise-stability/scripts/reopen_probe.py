"""Build a part's solid on the STL surface as the engine does, write it as STEP, reopen it, and show what changed.

    python -I reopen_probe.py ENGINE_ROOT OUT_FOLDER FILE [FILE ...]

Per file: recognition and build_on_mesh with the engine's defaults (0.1 mm), the binary round trip every surface
solid takes, then the final check's STEP write and read. Prints both volumes (OpenCascade's default integration, as
the check uses, and adaptive to 1e-9), the check's margin (1e-6 of the volume plus the stated gaps), validity, and
every face whose area or centre moved between the two solids, matched by surface type and nearest centre. Saves
both solids as BRep files (OUT_FOLDER/<name>-built.brep, -reopened.brep) for a closer look.
"""
import json
import pathlib
import sys

sys.path.insert(0, sys.argv[1])

import numpy as np  # noqa: E402
from OCP.BRepGProp import BRepGProp  # noqa: E402
from OCP.BRepTools import BRepTools  # noqa: E402
from OCP.GProp import GProp_GProps  # noqa: E402
from OCP.TopAbs import TopAbs_FACE  # noqa: E402
from OCP.TopExp import TopExp_Explorer  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402
from OCP.BRepAdaptor import BRepAdaptor_Surface  # noqa: E402

from flatface import rebuild_recognise as rr  # noqa: E402
from flatface.rebuild import _read_step, _unchecked_step_bytes  # noqa: E402
from flatface.rebuild_helper import through_binary  # noqa: E402
from flatface.rebuild_kernel import self_check, stated_gaps  # noqa: E402
from flatface.rebuild_patches import build_on_mesh  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402
from flatface.volume_exact import shape_metrics  # noqa: E402

KINDS = {0: 'plane', 1: 'cylinder', 2: 'cone', 3: 'sphere', 4: 'torus', 5: 'bezier', 6: 'bspline', 7: 'revolution',
         8: 'extrusion', 9: 'offset', 10: 'other'}


def load(path):
    if path.lower().endswith('.stl'):
        mesh, _ = rr.load_mesh(path)
    else:
        from flatface import mesh_formats
        mesh, _ = mesh_formats.load_mesh(path)
    if mesh.volume < 0:
        mesh.invert()
    return mesh


def precise_volume(shape):
    properties = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, properties, 1e-9, False, False)
    return properties.Mass()


def faces_of(shape):
    out = []
    explorer = TopExp_Explorer(shape, TopAbs_FACE)
    while explorer.More():
        face = TopoDS.Face_s(explorer.Current())
        properties = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, properties, 1e-9, False)
        centre = properties.CentreOfMass()
        out.append({'kind': KINDS.get(int(BRepAdaptor_Surface(face).GetType()), 'other'), 'area': properties.Mass(),
                    'centre': np.array([centre.X(), centre.Y(), centre.Z()]), 'reversed': int(face.Orientation()) == 1})
        explorer.Next()
    return out


def main():
    out = pathlib.Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    for path in sys.argv[3:]:
        name = pathlib.Path(path).name
        mesh = load(path)
        threads = find_threads(mesh) if len(mesh.faces) >= 500 else []
        found = rr.recognise(mesh, 0.1, threads)
        named = {}
        shape, facts = build_on_mesh(mesh, found, 0.1, named)
        shape = through_binary(shape)
        metrics = shape_metrics(shape)
        restored = _read_step(_unchecked_step_bytes(shape, pathlib.Path(path).stem))
        checked = self_check(restored)
        valid = bool(checked.IsValid())
        faults = []
        if not valid:                                   # what the kernel objects to, and where
            from OCP.Bnd import Bnd_Box
            from OCP.BRepBndLib import BRepBndLib
            try:
                for fault in checked.Result():
                    statuses = [str(s) for s in fault.Status()]
                    where = []
                    for sub in fault.GetFaultyShapes1():
                        box = Bnd_Box()
                        BRepBndLib.Add_s(sub, box)
                        x0, y0, z0, x1, y1, z1 = box.Get()
                        where.append([round((x0 + x1) / 2, 3), round((y0 + y1) / 2, 3), round((z0 + z1) / 2, 3),
                                      int(sub.ShapeType())])
                    faults.append({'status': statuses, 'shapes': where[:4]})
            except Exception as exc:
                faults.append({'error': str(exc)})
        try:
            reopened = shape_metrics(restored)
        except Exception as exc:                        # an invalid reopened solid: still compare its faces
            reopened = {'volume_mm3': float('nan'), 'error': str(exc)}
        slack, widest = stated_gaps(shape)
        margin = 1e-6 * metrics['volume_mm3'] + slack
        BRepTools.Write_s(shape, str(out / f'{name}-built.brep'))
        BRepTools.Write_s(restored, str(out / f'{name}-reopened.brep'))
        before, after = faces_of(shape), faces_of(restored)
        moved, unmatched = [], []
        free = list(range(len(after)))
        for face in before:
            candidates = [k for k in free if after[k]['kind'] == face['kind']]
            if not candidates:
                unmatched.append(face)
                continue
            k = min(candidates, key=lambda k: np.linalg.norm(after[k]['centre'] - face['centre']))
            free.remove(k)
            shift = float(np.linalg.norm(after[k]['centre'] - face['centre']))
            change = after[k]['area'] - face['area']
            if abs(change) > 1e-7 or shift > 1e-6:
                moved.append({'kind': face['kind'], 'area': round(face['area'], 6), 'area_change': change,
                              'centre': np.round(face['centre'], 4).tolist(), 'centre_shift': shift})
        row = {
            'file': name, 'tier': facts.get('tier'), 'faces': [metrics['faces'], reopened.get('faces')],
            'volume_default': [metrics['volume_mm3'], reopened['volume_mm3']],
            'volume_default_change': reopened['volume_mm3'] - metrics['volume_mm3'],
            'volume_precise': [precise_volume(shape), precise_volume(restored)],
            'margin': margin, 'stated_gap_slack': slack, 'widest_gap': widest, 'reopened_valid': valid,
            'reopened_faults': faults[:20],
            'reopen_error': reopened.get('error'),
            'faces_moved': sorted(moved, key=lambda f: -abs(f['area_change']))[:20],
            'faces_unmatched_before': [{'kind': f['kind'], 'area': f['area'], 'centre': f['centre'].tolist()}
                                       for f in unmatched],
            'faces_unmatched_after': [{'kind': after[k]['kind'], 'area': after[k]['area'],
                                       'centre': after[k]['centre'].tolist()} for k in free],
        }
        row['volume_precise_change'] = row['volume_precise'][1] - row['volume_precise'][0]
        row['check_fails'] = abs(row['volume_default_change']) > margin
        (out / f'{name}.json').write_text(json.dumps(row, indent=1, default=float), encoding='utf-8')
        print(json.dumps({k: row[k] for k in ('file', 'faces', 'volume_default_change', 'volume_precise_change',
                                              'margin', 'check_fails', 'reopened_valid')}, default=float), flush=True)
        for face in row['faces_moved'][:8]:
            print('   moved', face)
        for fault in faults[:8]:
            print('   fault', fault)
    return 0


if __name__ == '__main__':
    sys.exit(main())
