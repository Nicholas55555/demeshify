"""The prototypes' changes as patches against their owners' own files (not the profiling snapshots, whose batch.py
and post.py carry the jobrun wrapper).

usage: python -I make_owner_patches.py [feature] [snap] [flatface]      (no group: all three)
Reads the owners' current files (read only) and writes into this folder:
  feature   feature-rebuild-blendfit.patch   blendfit.py, blendfit_par.py, toanalytic.py + new fastspine.py
            feature-rebuild-blocks.patch     blocks.py + new blockpool.py
            feature-rebuild-post.patch       post.py, checkpart.py
            feature-rebuild-splice.patch     splice.py
  snap      design-snap-parallel.patch       engine/flatface/rebuild_patches.py, rebuild.py, rebuild_helper.py
                                             + new design_parallel.py
  flatface  flatface-face-kinds.patch        flatface/rebuild_kernel.py (the package's own engine)
  engine    flatface-engine-0.6.1.patch      flatface/rebuild_patches.py, rebuild_kernel.py, rebuild.py, rebuild_helper.py,
                                             native/src/lib.rs + new native/src/winding.rs (rebuild flatface/_native
                                             with scripts/build_native.py; prototypes/engine-061; hashes in
                                             ENGINE_0.6.1.sha256)
and OWNER_PATCHES.sha256 with the hash of every original file a patch was made against (a patch applies only to
that version: `git apply --check` or `patch --dry-run` tells). A group's prototype stops if its owner's file no
longer has the text it changes (for example once the owner has taken the patch).
"""
import difflib
import hashlib
import importlib.util
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PERF = os.path.dirname(HERE)
EXPERIMENTS = os.path.dirname(PERF)
FR = os.path.join(EXPERIMENTS, 'feature-rebuild')
DS = os.path.join(EXPERIMENTS, 'design-snap', 'engine')
PACKAGE = os.environ.get('PERF_PACKAGE_ROOT') or os.path.abspath(os.path.join(EXPERIMENTS, '..', '..', '..'))
FLATFACE = os.path.join(PACKAGE, 'flatface')
GROUPS = {'feature': 'feature-rebuild/', 'snap': 'design-snap/', 'flatface': 'flatface/', 'engine': None}


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha(path):
    return hashlib.sha256(open(path, 'rb').read()).hexdigest()


def diff(original_dir, changed_dir, names, prefix, new_files=()):
    out = []
    for name in names:
        a = open(os.path.join(original_dir, name), encoding='utf-8', newline='').read()
        b = open(os.path.join(changed_dir, name), encoding='utf-8', newline='').read()
        out += difflib.unified_diff(a.splitlines(True), b.splitlines(True), 'a/%s/%s' % (prefix, name),
                                    'b/%s/%s' % (prefix, name))
    for name in new_files:
        b = open(os.path.join(changed_dir, name), encoding='utf-8', newline='').read()
        out += difflib.unified_diff([], b.splitlines(True), '/dev/null', 'b/%s/%s' % (prefix, name))
    return ''.join(out)


def main():
    wanted = set(sys.argv[1:]) or set(GROUPS)
    if wanted - set(GROUPS):
        raise SystemExit('groups: ' + ', '.join(GROUPS))
    hashes = []
    work = tempfile.mkdtemp(prefix='owner-patches-')
    try:
        if 'feature' in wanted:
            hashes += feature_patches(work)
        if 'snap' in wanted:
            hashes += snap_patch(work)
        if 'flatface' in wanted:
            hashes += flatface_patch()
        if 'engine' in wanted:
            engine_patch()                            # its hashes go in ENGINE_0.6.1.sha256
        listed = os.path.join(HERE, 'OWNER_PATCHES.sha256')
        kept = []
        if os.path.exists(listed):                    # the hashes of the groups not made again stay
            kept = [line for line in open(listed, encoding='utf-8').read().splitlines()
                    if line and not any(GROUPS[g] and line.split('  ', 1)[1].startswith(GROUPS[g]) for g in wanted)]
        open(listed, 'w', encoding='utf-8', newline='\n').write('\n'.join(kept + hashes) + '\n')
        print('patches written to', HERE)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def feature_patches(work):
    hashes = []
    if True:
        # feature rebuild: a plain copy of the worker's scripts (no profiling wrapper)
        plain = os.path.join(work, 'plain')
        os.makedirs(os.path.join(plain, 'feature-rebuild'))
        for name in os.listdir(FR):
            if name.endswith('.py'):
                shutil.copyfile(os.path.join(FR, name), os.path.join(plain, 'feature-rebuild', name))
        os.makedirs(os.path.join(plain, 'bicubic'))
        steps = [('blendfit', os.path.join(PERF, 'prototypes', 'blendfit-fast', 'make_prototype.py'),
                  ['blendfit.py', 'blendfit_par.py', 'toanalytic.py'], ['fastspine.py']),
                 ('blocks', os.path.join(PERF, 'prototypes', 'blocks-pool', 'make_prototype.py'),
                  ['blocks.py'], ['blockpool.py']),
                 ('post', os.path.join(PERF, 'prototypes', 'post-fast', 'make_prototype.py'),
                  ['post.py', 'checkpart.py'], []),
                 ('splice', os.path.join(PERF, 'prototypes', 'splice-once', 'make_prototype.py'),
                  ['splice.py'], [])]
        for tag, maker, names, new in steps:
            out = os.path.join(work, tag)
            module = load(maker, 'maker_' + tag)
            sys.argv = [maker, plain, out]
            module.main()
            text = diff(os.path.join(plain, 'feature-rebuild'), os.path.join(out, 'feature-rebuild'), names,
                        'feature-rebuild', new)
            open(os.path.join(HERE, 'feature-rebuild-%s.patch' % tag), 'w', encoding='utf-8', newline='').write(text)
            hashes += ['%s  feature-rebuild/%s' % (sha(os.path.join(FR, n)), n) for n in names]
    return hashes


def snap_patch(work):
    hashes = []
    if True:
        # design snap: its engine copy, patched as the prototype was
        engine = os.path.join(work, 'engine')
        shutil.copytree(DS, engine, ignore=shutil.ignore_patterns('__pycache__'))
        maker = load(os.path.join(PERF, 'prototypes', 'snap-parallel', 'make_prototype.py'), 'maker_snap')
        pristine = os.path.join(work, 'engine-pristine')
        shutil.copytree(DS, pristine, ignore=shutil.ignore_patterns('__pycache__'))
        sys.argv = ['make_prototype.py', engine]
        maker.main()
        names = ['rebuild_patches.py', 'rebuild.py', 'rebuild_helper.py']
        text = diff(os.path.join(pristine, 'flatface'), os.path.join(engine, 'flatface'), names, 'engine/flatface',
                    ['design_parallel.py'])
        open(os.path.join(HERE, 'design-snap-parallel.patch'), 'w', encoding='utf-8', newline='').write(text)
        hashes += ['%s  design-snap/engine/flatface/%s' % (sha(os.path.join(DS, 'flatface', n)), n) for n in names]
    return hashes


def engine_patch():
    """The 0.6.1 engine changes (prototypes/engine-061, every step), against the package's own files. Writes
    flatface-engine-0.6.1.patch and ENGINE_0.6.1.sha256 (the hash of each file it was made against)."""
    maker = load(os.path.join(PERF, 'prototypes', 'engine-061', 'make_prototype.py'), 'maker_engine')
    native = load(os.path.join(PERF, 'prototypes', 'engine-061', 'build_native.py'), 'maker_native')
    out, hashes = [], []
    edits = maker.edits_for(maker.ALL_STEPS + ['native-winding'])
    edits.update(native.NATIVE_EDITS)
    for name, pairs in edits.items():
        path = os.path.join(PACKAGE, *name.split('/'))
        a = open(path, encoding='utf-8', newline='').read()
        b = maker.patched(a, pairs, name)
        out += difflib.unified_diff(a.splitlines(True), b.splitlines(True), 'a/' + name, 'b/' + name)
        hashes.append('%s  %s' % (sha(path), name))
    for name, source in native.NEW_FILES.items():
        b = open(source, encoding='utf-8', newline='').read()
        out += difflib.unified_diff([], b.splitlines(True), '/dev/null', 'b/' + name)
    open(os.path.join(HERE, 'flatface-engine-0.6.1.patch'), 'w', encoding='utf-8', newline='').write(''.join(out))
    open(os.path.join(HERE, 'ENGINE_0.6.1.sha256'), 'w', encoding='utf-8', newline='\n').write('\n'.join(hashes) + '\n')


def flatface_patch():
    """face_kinds without cadquery, against the package's own flatface/rebuild_kernel.py (CRLF kept)."""
    maker = load(os.path.join(PERF, 'prototypes', 'face-kinds', 'make_prototype.py'), 'maker_kinds')
    path = os.path.join(FLATFACE, 'rebuild_kernel.py')
    a = open(path, encoding='utf-8', newline='').read()
    b = maker.patched_kernel(a)
    text = ''.join(difflib.unified_diff(a.splitlines(True), b.splitlines(True), 'a/flatface/rebuild_kernel.py',
                                        'b/flatface/rebuild_kernel.py'))
    open(os.path.join(HERE, 'flatface-face-kinds.patch'), 'w', encoding='utf-8', newline='').write(text)
    return ['%s  flatface/rebuild_kernel.py' % sha(path)]


if __name__ == '__main__':
    main()
