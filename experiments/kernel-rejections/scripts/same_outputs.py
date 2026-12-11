"""Are two Benchmark-Rebuild runs the same, file by file? (the release check: byte-identical outputs)

    python -I -B same_outputs.py RUN_A RUN_B [--subset] [--ignore KEY ...]

RUN_A and RUN_B are Benchmark-Rebuild output folders (<NNN-name>/result.step, report.json, ...; summary.csv).
With --subset, RUN_B ran some of RUN_A's files: its parts are matched by name, without their numbers.
Compared per part folder:
- every .step file: the DATA section byte for byte (the HEADER holds the file name and the time it was written);
- report.json: every fact in order, keys and their order included, without the run's own facts (times, process
  ids, memory peaks, stage_performance, checksums and sizes of files that carry a time stamp) and the keys given by
  --ignore (dotted, e.g. software.compiled_kernels);
- sections.dxf: its ENTITIES section (the rest holds the time it was written, GUIDs and classes in varying order);
- validation.txt: every line but those that hold a time or a checksum;
- summary.csv: every column but seconds, peak_mib and folder.
Prints one line per part and a last line "SAME: N of M" or "DIFFERENT: ...". Exit 0 when all are the same.
"""
import csv
import json
import sys
from pathlib import Path

RUN_FACTS = ('seconds', 'process_id', 'peak_', '_peak', 'memory_used', 'stage_performance', 'sha256', 'bytes')


def step_data(path):
    text = path.read_bytes().decode('latin-1')
    start, end = text.find('DATA;'), text.rfind('ENDSEC;')
    return text[start:end] if start >= 0 else text


def dxf_body(path):
    """The ENTITIES section: the header holds the time and GUIDs, the CLASSES section's order varies, and the
    OBJECTS section holds the writer's time stamps."""
    text = path.read_bytes().decode('latin-1')
    start = text.find('ENTITIES')
    end = text.find('ENDSEC', start)
    return text[start:end] if start >= 0 else text


def text_lines(path):
    words = ('second', 'Time', 'time', 'SHA-256', 'sha256', ' at ', 'Started', 'Finished', 'Elapsed', 'elapsed')
    return [line for line in path.read_text(encoding='utf-8', errors='replace').splitlines()
            if not any(word in line for word in words)]


def report_differences(a, b, ignore, path=''):
    if isinstance(a, dict) and isinstance(b, dict):
        def keys(d):
            return [k for k in d if not any(f in k for f in RUN_FACTS) and f'{path}.{k}'.lstrip('.') not in ignore]
        ka, kb = keys(a), keys(b)
        out = [] if ka == kb else [f'{path or "."} (keys or their order)']
        for k in ka:
            if k in b:
                out += report_differences(a[k], b[k], ignore, f'{path}.{k}'.lstrip('.'))
        return out
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return [f'{path} (length {len(a)} / {len(b)})']
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in report_differences(x, y, ignore, f'{path}[{i}]')]
    return [] if a == b else [path]


def part_differences(a, b, ignore):
    found = []
    names_a = sorted(p.relative_to(a).as_posix() for p in a.rglob('*') if p.is_file())
    names_b = sorted(p.relative_to(b).as_posix() for p in b.rglob('*') if p.is_file())
    for name in sorted(set(names_a) ^ set(names_b)):
        found.append(f'only in {"A" if name in names_a else "B"}: {name}')
    for name in sorted(set(names_a) & set(names_b)):
        x, y = a / name, b / name
        if name.endswith('.step'):
            if step_data(x) != step_data(y):
                found.append(f'{name}: DATA differs')
        elif name.endswith('report.json'):
            diffs = report_differences(json.loads(x.read_text(encoding='utf-8')),
                                       json.loads(y.read_text(encoding='utf-8')), ignore)
            if diffs:
                found.append(f'{name}: ' + ', '.join(diffs[:8]) + (' ...' if len(diffs) > 8 else ''))
        elif name.endswith('.dxf'):
            if dxf_body(x) != dxf_body(y):
                found.append(f'{name}: entities differ')
        elif name.endswith('validation.txt'):
            if text_lines(x) != text_lines(y):
                found.append(f'{name}: lines differ')
    return found


def summary_rows(path):
    with open(path, newline='', encoding='utf-8') as stream:
        return [{k: v for k, v in row.items() if k not in ('seconds', 'peak_mib', 'folder')} for row in csv.DictReader(stream)]


def main(argv):
    ignore = set()
    subset = '--subset' in argv          # RUN_B holds some of RUN_A's parts, numbered apart: match them by name
    argv = [arg for arg in argv if arg != '--subset']
    if '--ignore' in argv:
        at = argv.index('--ignore')
        ignore = set(argv[at + 1:])
        argv = argv[:at]
    run_a, run_b = map(Path, argv[:2])

    def folders(run):
        found = {}
        for p in run.iterdir():
            if p.is_dir():
                found[p.name.split('-', 1)[1] if subset and p.name[:3].isdigit() else p.name] = p
        return found
    in_a, in_b = folders(run_a), folders(run_b)
    parts = sorted(in_b) if subset else sorted(set(in_a) | set(in_b))
    different = []
    for name in parts:
        a, b = in_a.get(name), in_b.get(name)
        found = [f'only in {"A" if a else "B"}'] if not (a and b) else part_differences(a, b, ignore)
        print(f'{name}: {"same" if not found else "; ".join(found)}')
        if found:
            different.append(name)
    if not subset and (run_a / 'summary.csv').exists() and (run_b / 'summary.csv').exists():
        same_summary = summary_rows(run_a / 'summary.csv') == summary_rows(run_b / 'summary.csv')
        print(f'summary.csv: {"same" if same_summary else "rows differ"}')
        if not same_summary:
            different.append('summary.csv')
    parts_off = [name for name in different if name != 'summary.csv']
    print(f'SAME: {len(parts)} of {len(parts)}' if not different else
          f'DIFFERENT: {len(parts_off)} of {len(parts)} parts{" and summary.csv" if "summary.csv" in different else ""}: '
          f'{parts_off}')
    return 0 if not different else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
