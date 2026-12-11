"""Are two STEP files the same solid to the last digit?

usage: python -I compare_step.py <a.step> <b.step> [--json]
Compares the DATA sections byte for byte (the HEADER holds the file name, the time and the writer's counters). When
they differ, compares entity by entity: the same entity types in the same order, and the largest change of any
number. Exit 0: identical data; 1: same entities, numbers differ (the largest change is printed); 2: other.
"""
import json
import re
import sys

NUMBER = re.compile(r'[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?')


def data_of(path):
    text = open(path, encoding='latin-1').read()
    start = text.find('DATA;')
    end = text.rfind('ENDSEC;')
    return text[start:end] if start >= 0 else text


def entities(data):
    out = []
    for stmt in data.replace('\r', '').replace('\n', '').split(';'):
        stmt = stmt.strip()
        if not stmt.startswith('#'):
            continue
        ident, _, body = stmt.partition('=')
        body = body.strip()
        kind = body.split('(', 1)[0].strip()
        # product names carry the writer's counter: compare them apart
        out.append((ident.strip(), kind, body))
    return out


def compare(a, b):
    da, db = data_of(a), data_of(b)
    if da == db:
        return {'identical': True}
    ea, eb = entities(da), entities(db)
    if len(ea) != len(eb) or any(x[1] != y[1] for x, y in zip(ea, eb)):
        kinds_a, kinds_b = [x[1] for x in ea], [x[1] for x in eb]
        first = next((i for i, (x, y) in enumerate(zip(kinds_a, kinds_b)) if x != y), min(len(ea), len(eb)))
        return {'identical': False, 'same_entities': False, 'entities': [len(ea), len(eb)], 'first_difference': first}
    worst, where, texts = 0.0, None, 0
    for x, y in zip(ea, eb):
        if x[2] == y[2]:
            continue
        na, nb = NUMBER.findall(x[2]), NUMBER.findall(y[2])
        if len(na) != len(nb) or NUMBER.sub('#', x[2]) != NUMBER.sub('#', y[2]):
            texts += 1
            continue
        for u, v in zip(na, nb):
            d = abs(float(u) - float(v))
            if d > worst:
                worst, where = d, (x[0], x[1])
    return {'identical': False, 'same_entities': True, 'largest_number_change': worst, 'at': where,
            'entities_with_other_text': texts}


def main():
    a, b = sys.argv[1:3]
    r = compare(a, b)
    print(json.dumps(r) if '--json' in sys.argv else r)
    sys.exit(0 if r['identical'] else (1 if r.get('same_entities') and not r.get('entities_with_other_text') else 2))


if __name__ == '__main__':
    main()
