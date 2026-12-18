"""blendfit.py in parallel: n worker processes, each fitting every n-th edge (blendfit.py --part i/n), merged into
the one JSON blendfit.py writes (rows in edge order).

usage: python -I blendfit_par.py <sharp step> <stl> <surfaces.json> <out.json> [--jobs 12] [--worker-gb 8]
"""
import concurrent.futures as cf
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import batch  # noqa: E402


def main():
    args = sys.argv[1:]
    jobs, gb = 12, 8.0
    if '--jobs' in args:
        k = args.index('--jobs')
        jobs = int(args[k + 1])
        del args[k:k + 2]
    if '--worker-gb' in args:
        k = args.index('--worker-gb')
        gb = float(args[k + 1])
        del args[k:k + 2]
    sharp, stl, surf, out = args[:4]
    batch.MEM_LIMIT = int(gb * 2 ** 30)
    t0 = time.perf_counter()

    claims = out + '.claims'                 # one empty file per edge taken (blendfit.py --claims)
    on_demand = os.environ.get('FEATURE_FIT_CLAIMS', '1') != '0'   # else every n-th edge to worker n, as before
    if os.path.isdir(claims):
        shutil.rmtree(claims)
    if on_demand:
        os.makedirs(claims)

    def one(i):
        part = '%s.part%d' % (out, i)
        if os.path.exists(part):
            os.remove(part)
        log = part + '.log'
        open(log, 'w').close()
        code, secs, peak = batch.run([batch.PY, '-I', os.path.join(HERE, 'blendfit.py'), sharp, stl, surf, part,
                                      '--part', '%d/%d' % (i, jobs)] + (['--claims', claims] if on_demand else [])
                                     + (['--end-rails'] if '--end-rails' in sys.argv else []), log, 3000)
        return i, code, secs, peak
    with cf.ThreadPoolExecutor(max_workers=jobs) as ex:
        res = list(ex.map(one, range(jobs)))
    bad = [r for r in res if str(r[1]) != '0']
    for i, code, secs, peak in res:
        print('part %d: exit %s, %.1f s, peak %.2f GB' % (i, code, secs, peak / 2 ** 30), flush=True)
    if bad:
        print('failed parts: %s' % [r[0] for r in bad])
        sys.exit(1)
    merged = None
    rows = []
    for i in range(jobs):
        d = json.load(open('%s.part%d' % (out, i)))
        rows += d['edges']
        if merged is None:
            merged = d
    merged['edges'] = sorted(rows, key=lambda r: r['edge'])
    json.dump(merged, open(out, 'w'), indent=0)
    for i in range(jobs):
        os.remove('%s.part%d' % (out, i))
    shutil.rmtree(claims, ignore_errors=True)
    print('merged %d edges from %d workers in %.1f s' % (len(rows), jobs, time.perf_counter() - t0))


if __name__ == '__main__':
    main()
