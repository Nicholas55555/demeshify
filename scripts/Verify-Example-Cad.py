"""Reproduce CAD import and edit checks on the bundled plate's merged STEP."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.gp import gp_Pnt

from flatface.volume_exact import checked_step_bytes, classify, shape_metrics


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')


def reopen(payload):
    reader = STEPControl_Reader()
    if reader.ReadStream('verified-plate.step', io.BytesIO(payload)) != IFSelect_RetDone or reader.TransferRoots() != 1:
        raise RuntimeError('The plate STEP could not be opened as one root.')
    return reader.OneShape()


def check_edit(step, output):
    payload = step.read_bytes()
    original = reopen(payload)
    before = shape_metrics(original, require_one_solid=True)
    if (before['faces'] != 132 or before['shell_genera'] != [1]
            or abs(before['volume_mm3'] - 14364.0911100443) > 1e-6
            or classify(original, (12, 0, 0)) != 'inside'):
        raise RuntimeError('Expected the merged output of the bundled hole plate.')

    tool = BRepPrimAPI_MakeBox(gp_Pnt(11.5, -0.5, -6), 1, 1, 12).Shape()
    cut = BRepAlgoAPI_Cut(original, tool)
    if not cut.IsDone():
        raise RuntimeError('The plate cut failed.')
    edited = checked_step_bytes(cut.Shape())
    restored = reopen(edited)
    after = shape_metrics(restored, require_one_solid=True)
    removed = before['volume_mm3'] - after['volume_mm3']
    probes = {
        'original_hole': classify(restored, (0, 0, 0)),
        'added_hole': classify(restored, (12, 0, 0)),
        'remaining_stock': classify(restored, (16, 0, 0)),
    }
    if (abs(removed - 10) > 1e-6 or after['shell_genera'] != [2]
            or tuple(probes.values()) != ('outside', 'outside', 'inside')):
        raise RuntimeError('The edited STEP did not retain the expected solid and both through-holes.')

    (output / 'occt-edited-through-hole.step').write_bytes(edited)
    write_json(output / 'occt-cut-report.json', {
        'source': str(step),
        'source_sha256': hashlib.sha256(payload).hexdigest(),
        'cut_box_mm': {'size': [1, 1, 12], 'center': [12, 0, 0]},
        'removed_volume_mm3': removed,
        'before': before,
        'after_step_roundtrip': after,
        'probes': probes,
    })


def check_solidcraft(cli, step, output):
    version = subprocess.run([cli, '--version'], check=True, capture_output=True, text=True)
    (output / 'solidcraft-version.txt').write_text(version.stdout, encoding='utf-8')

    imported = output / 'solidcraft-import.json'
    subprocess.run([cli, 'eval', step, '--json-out', imported], check=True)
    data = json.loads(imported.read_text(encoding='utf-8'))
    if data['body_count'] != 1 or not data['bodies'][0]['closed'] or data['bodies'][0]['faces'] != 132:
        raise RuntimeError('SolidCraft did not import one closed 132-face body.')

    request = output / 'solidcraft-sketch-input.json'
    write_json(request, [{
        'command': 'sketch.create',
        'params': {'plane': {'face': [10, 0, 5]}, 'name': 'Plate Face Sketch'},
    }])
    result = output / 'solidcraft-sketch.json'
    subprocess.run([cli, 'run', request, '--in', step, '--results', '--param-check', 'strict',
                    '--json-out', result], check=True)
    sketches = json.loads(result.read_text(encoding='utf-8'))
    if len(sketches) != 1 or sketches[0]['attachment'] != 'exact_face':
        raise RuntimeError('SolidCraft did not attach the sketch to the imported planar face.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('step', type=Path, help='Exact merge output from the bundled hole plate')
    parser.add_argument('output', type=Path, help='New evidence directory')
    parser.add_argument('--solidcraft-cli', type=Path, help='Optional installed SolidCraft CLI executable')
    args = parser.parse_args()

    step = args.step.resolve(strict=True)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    check_edit(step, output)
    print('Open CASCADE cut and STEP re-import passed.')
    if args.solidcraft_cli is not None:
        check_solidcraft(args.solidcraft_cli.resolve(strict=True), step, output)
        print('SolidCraft import and planar sketch passed.')


if __name__ == '__main__':
    main()

