# Noise-stability merge into flatface/ (v0.6.0-dev)

- `apply_noise_merge.py TARGET_ROOT [--check]` merges, or with `--check` only checks, without writing anything.
  - It writes nothing unless every file it replaces still equals what the work was made against (`engine-base/`, line
    endings aside) and every new file is absent.
  - Each file keeps its own line endings.
  - The dry run against the live tree passed at 12:15 on 2026-12-10.
- `noise-v0.6.0.patch` is the same change as a unified diff, for review (955 lines, 8 files).
- `result/` holds the 8 files exactly as the merge writes them (`result/SHA256-and-line-endings.txt`). The mesh-formats
  hook rebases onto these.
  - CRLF, as live: rebuild.py, rebuild_patches.py, rebuild_recognise.py, rebuild_repair.py, tests/test_rebuild.py.
  - LF, as live: converter.py.
  - New, LF: noise.py, tests/test_noise_stability.py.
- `engine-noise.diff` (one folder up) is the engine copy against its base, for reference only. The merge set here is
  what goes in.

| file | change |
|---|---|
| flatface/noise.py (new) | float32 noise model: per-vertex per-axis bounds, per-triangle turn, `lies_flat`, region noise |
| flatface/converter.py | flat grouping judges fragile (sliver) normals against their noise |
| flatface/rebuild_patches.py | the same in `_more_flat_groups`; `mend_turns` (a ring's curves laid a whole period off); `hold_seam_end` (a seam's end a hair from its vertex: tolerance at once) |
| flatface/rebuild_recognise.py | noise-aware planar regions, `unique_planes`, cylinder claims; uneven seed pairs last; the bend test (`Cylinder.turn_between`) |
| flatface/rebuild_repair.py | slivers give no stray cutting plane |
| flatface/rebuild.py | the reopen rule (safety net, acts only where the reopen check would have failed); VERSION 0.6.0-dev |
| tests/test_noise_stability.py (new) | 8 tests of the noise model and grouping |
| tests/test_rebuild.py | rounded channel: 5 cylinder faces (its fillet along y = +12 is now one face, not two and a faceted strip) |

**After merging, run:**
- `python -m unittest discover -s tests -v` (the merged copy in the scratchpad passed it; see RESULTS.md);
- the 28 fixtures and the 27 real parts against v0.5.16's record: never worse.
  - Expect **-282 faces** on the 27 STLs, not final.md's -304. Since final.md, the magazine walls' noise-made cylinders
    are gone: Left magazine 1,523 -> 1,536 and left magazine rear 485 -> 498, both still under v0.5.16 (1,538, 501).
  - pikatinirail_lang is 92 -> 88.
  - The other 24 parts are as in final.md (recognition unchanged on them; the seam changes act only where a ring face
    was refused or laid a period off).
