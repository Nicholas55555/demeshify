"""Make the design-snap engine copy draw the tier without the pass in a helper process, beside the snapped drawing.

Round 5 (design-snap/engine) draws each tier twice, one after the other: first without the pass (the solid to fall
back on: v0.5.16's own drawing), then the reference plan, the pass and the snapped drawing. The second needs nothing
from the first until the two are compared. Here a helper process (the same engine with FLATFACE_DESIGN_SNAP=0, so
v0.5.16's build_on_mesh) draws the tiers as v0.5.16 does, from the start of build_on_mesh, while this process makes
the reference plan, the pass and the snapped drawing; the comparison then takes the helper's drawing of the tier.

The same result:
- the helper's tier is the tier round 5 keeps: a tier is kept when its drawing without the pass succeeds, and that
  drawing is v0.5.16's (round 5 falls back to it for exactly this reason);
- the solid comes back in OpenCascade's binary format, and those bytes are passed on as they are (`_binary` in the
  facts, popped by rebuild.py and rebuild_helper.py): round 5 sends its in-memory solid through the same format once,
  and to_binary gives the same bytes in any process;
- a tier the helper failed fails here with the helper's message, after giving back what this tier's pass set
  (first_snap, snap_memo); whenever the helper cannot stand in (it failed as a whole, or this process is at another
  tier), the tier is drawn without the pass here, as round 5 does.
FLATFACE_DESIGN_PARALLEL=0 gives round 5 exactly.

usage: python -I make_prototype.py <engine folder to change in place>
Writes <engine>/../snap-parallel.patch (unified diff of the three files).
"""
import difflib
import os
import sys

PATCHES = {}

PATCHES['rebuild_patches.py'] = [
    # flags
    ("# the plan without the pass solved)\n",
     "# the plan without the pass solved)\n"
     "DESIGN_PARALLEL = os.environ.get('FLATFACE_DESIGN_PARALLEL', '1') != '0'   # performance prototype: the tier without\n"
     "# the pass (v0.5.16's drawing) is drawn by a helper process beside the snapped drawing, not before it\n"
     "REFERENCE_LOG = os.environ.get('FLATFACE_DESIGN_REFERENCE_LOG') == '1'   # set in that helper: say what became of\n"
     "# each tier, in the facts under '_tier_log'\n"),
    # start the helper
    ("    problems = []\n"
     "    first_snap = None                                 # design-snap: the report of the first tier that ran the pass\n",
     "    problems = []\n"
     "    tier_log = []                                     # (tier, 'skipped' | 'failed' | 'built', why), for REFERENCE_LOG\n"
     "    reference_helper = None                           # the tiers without the pass, drawn beside this process\n"
     "    if DESIGN_SNAP and DESIGN_KEEP and DESIGN_NEVER_WORSE and DESIGN_PARALLEL:\n"
     "        from .design_parallel import ReferenceHelper\n"
     "        reference_helper = ReferenceHelper.start(mesh, found, max_deviation)\n"
     "    first_snap = None                                 # design-snap: the report of the first tier that ran the pass\n"),
    # tier index
    ("    for label, with_flats, with_curved, with_blends, with_ends, whole, pipes in (\n",
     "    for index, (label, with_flats, with_curved, with_blends, with_ends, whole, pipes) in enumerate((\n"),
    ("            ('triangles only', False, False, False, False, False, False)):\n"
     "        checkpoint()\n"
     "        found_pipes = 0\n",
     "            ('triangles only', False, False, False, False, False, False))):\n"
     "        checkpoint()\n"
     "        found_pipes = 0\n"
     "        snap_before = (first_snap, snap_memo)        # what a tier given up after its pass ran must give back\n"
     "        pending = False                               # the drawing without the pass is the helper's\n"),
    # skip the drawing without the pass here
    ("                    if not pipes or found_pipes:\n"
     "                        built_without = draw(reference_planes, whole_candidates, whole_state, found_pipes)\n",
     "                    if not pipes or found_pipes:\n"
     "                        if reference_helper is not None and reference_helper.usable:\n"
     "                            built_without, pending = None, True\n"
     "\n"
     "                            def draw_without_here(planes_=reference_planes, tier_=list(candidates)):\n"
     "                                \"\"\"the tier without the pass, drawn here (as round 5 does first), from the tier's own\n"
     "                                patches: `candidates` is the reference plan's list (with its pipes and cut pieces) by the\n"
     "                                time this runs.\"\"\"\n"
     "                                saved_values = unsnap_objects()\n"
     "                                try:\n"
     "                                    again, again_state, again_pipes = without_pass(tier_)\n"
     "                                    return draw(planes_, again, again_state, again_pipes)\n"
     "                                finally:\n"
     "                                    resnap_objects(saved_values)\n"
     "                        else:\n"
     "                            built_without = draw(reference_planes, whole_candidates, whole_state, found_pipes)\n"),
    # without_pass from a given list of patches (the fallback above), else as before
    ("                def without_pass():\n"
     "                    \"\"\"The tier's patches (with its pipes) and a fresh state, as the engine without the pass has them.\"\"\"\n"
     "                    own, count = list(candidates), 0\n",
     "                def without_pass(source=None):\n"
     "                    \"\"\"The tier's patches (with its pipes) and a fresh state, as the engine without the pass has them.\"\"\"\n"
     "                    own, count = list(candidates if source is None else source), 0\n"),
    # take the helper's drawing at the comparison
    ("                without, with_pass = built_without[1], None if built is None else built[1]\n",
     "                if pending:\n"
     "                    built_without = reference_helper.drawing(index)    # waits for it; raises if the tier failed there\n"
     "                    if built_without is None:                          # it cannot stand in: drawn here, as before\n"
     "                        built_without = reference_helper.here(draw_without_here)\n"
     "                without, with_pass = built_without[1], None if built is None else built[1]\n"),
    # pass the helper's bytes on when its solid is kept
    ("                if worse:\n"
     "                    unsnap_objects()                  # the surfaces as the solid has them\n"
     "                    solid, drawn = built_without\n",
     "                if worse:\n"
     "                    unsnap_objects()                  # the surfaces as the solid has them\n"
     "                    solid, drawn = built_without\n"
     "                    if pending and reference_helper.kept(index):\n"
     "                        binary = reference_helper.payload\n"),
    # the reference log: skipped tiers
    ("                    if not found_pipes:\n"
     "                        continue                      # nothing to draw so: the tier as before\n",
     "                    if not found_pipes:\n"
     "                        tier_log.append((index, 'skipped', None))\n"
     "                        continue                      # nothing to draw so: the tier as before\n"),
]

PATCHES_TAIL = [
    # the return: the helper is stopped, its bytes passed on, the tier logged
    ("            return solid, {**facts, 'rolling_ball_fillets': drawn['rolling_ball_fillets'],\n",
     "            if reference_helper is not None:\n"
     "                reference_helper.stop()\n"
     "            tier_log.append((index, 'built', None))\n"
     "            return solid, {**facts, 'rolling_ball_fillets': drawn['rolling_ball_fillets'],\n"),
    ("                              if snapped is not None else {})}\n"
     "        except Exception as exc:\n"
     "            if pipes and not found_pipes:\n"
     "                continue                              # it failed before any rolling-ball fillet came into it: the next tier says why\n"
     "            problems.append(",
     "                              if snapped is not None else {}),\n"
     "                           **({'_tier_log': tier_log} if REFERENCE_LOG else {}),\n"
     "                           **({'_binary': binary} if binary is not None else {})}\n"
     "        except Exception as exc:\n"
     "            if pending:\n"
     "                # the failure round 5 meets first: its drawing without the pass comes before anything else here;\n"
     "                # if that is the one, what this tier's pass set goes back (round 5 never got to it)\n"
     "                exc, before_the_pass = reference_helper.first_failure(index, exc, draw_without_here)\n"
     "                if before_the_pass:\n"
     "                    first_snap, snap_memo = snap_before\n"
     "            if pipes and not found_pipes:\n"
     "                tier_log.append((index, 'skipped', None))\n"
     "                continue                              # it failed before any rolling-ball fillet came into it: the next tier says why\n"
     "            tier_log.append((index, 'failed', str(exc) or type(exc).__name__))\n"
     "            problems.append("),
    ("    raise LeftAlone('the STL surface could not be built into a solid (' + '; '.join(problems) + ')')\n",
     "    if reference_helper is not None:\n"
     "        reference_helper.stop()\n"
     "    raise LeftAlone('the STL surface could not be built into a solid (' + '; '.join(problems) + ')')\n"),
    # binary starts as None in every tier
    ("        snap_before = (first_snap, snap_memo)        # what a tier given up after its pass ran must give back\n",
     "        snap_before = (first_snap, snap_memo)        # what a tier given up after its pass ran must give back\n"
     "        binary = None                                 # the bytes of the helper's solid, when that is the one kept\n"),
]
PATCHES['rebuild_patches.py'] += PATCHES_TAIL

PATCHES['rebuild.py'] = [
    ("                    built = through_binary(shape), facts, named\n",
     "                    payload = facts.pop('_binary', None)      # a solid that came from a helper already as bytes\n"
     "                    built = (from_binary(payload) if payload is not None else through_binary(shape)), facts, named\n"),
    ("    from .rebuild_helper import through_binary\n",
     "    from .rebuild_helper import from_binary, through_binary\n"),
]

PATCHES['rebuild_helper.py'] = [
    ("            (folder / SOLID).write_bytes(to_binary(shape))\n",
     "            payload = facts.pop('_binary', None)            # a solid that came from a helper of its own as bytes\n"
     "            (folder / SOLID).write_bytes(payload if payload is not None else to_binary(shape))\n"),
]


def read(path):
    raw = open(path, encoding='utf-8', newline='').read()
    crlf = chr(13) + chr(10)
    return raw.replace(crlf, chr(10)), (crlf if crlf in raw else chr(10))


def main():
    engine = os.path.abspath(sys.argv[1])
    out = []
    for name, edits in PATCHES.items():
        path = os.path.join(engine, 'flatface', name)
        text, nl = read(path)
        before = text
        for old, new in edits:
            n = text.count(old)
            if n != 1:
                raise SystemExit('%s: expected one match, found %d: %r' % (name, n, old[:90]))
            text = text.replace(old, new)
        compile(text, path, 'exec')
        open(path, 'w', encoding='utf-8', newline=nl).write(text)
        out += difflib.unified_diff(before.splitlines(True), text.splitlines(True), 'flatface/' + name, 'flatface/' + name)
    here = os.path.dirname(os.path.abspath(__file__))
    module = open(os.path.join(here, 'design_parallel.py'), encoding='utf-8').read()
    open(os.path.join(engine, 'flatface', 'design_parallel.py'), 'w', encoding='utf-8', newline='\n').write(module)
    out += difflib.unified_diff([], module.splitlines(True), '/dev/null', 'flatface/design_parallel.py')
    open(os.path.join(os.path.dirname(engine), 'snap-parallel.patch'), 'w', encoding='utf-8', newline='\n').write(''.join(out))
    print('patched', engine)


if __name__ == '__main__':
    main()
