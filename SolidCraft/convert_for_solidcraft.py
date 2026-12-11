"""Convert STL to an editable STEP base body and emit SolidCraft import script.
Run from repository root: python SolidCraft/convert_for_solidcraft.py input.stl
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flatface import Options, convert


def main():
    parser = argparse.ArgumentParser(description='STL-to-STEP conversion for SolidCraft')
    parser.add_argument('stl')
    parser.add_argument('--output', help='STEP output filename')
    parser.add_argument('--units', choices=['mm','in','cm','m'], default='mm')
    args = parser.parse_args()
    stl = Path(args.stl).resolve()
    output = Path(args.output).resolve() if args.output else stl.with_suffix('.demeshify.step')
    opt = Options(units_to_mm={'mm':1.,'in':25.4,'cm':10.,'m':1000.}[args.units])
    report = convert(stl, output, opt)
    script_path = output.with_suffix('.solidcraft-import.json')
    script_path.write_text(json.dumps([
        {'command': 'file.insert_step', 'params': {'path': str(output), 'up': 'z'}}
    ], indent=2), encoding='utf-8')
    print(f'Validated CAD body: {output}')
    print(f'Simplification: {report.input_triangles:,} triangles -> '
          f'{report.output_cad_faces:,} STEP faces')
    print(f'SolidCraft import command saved: {script_path}')
    print('Open the STEP file using SolidCraft > File > Open, or Insert STEP.')
    print('For headless CLI scripts, consult solidcraft-cli run --help.')


if __name__ == '__main__':
    main()
