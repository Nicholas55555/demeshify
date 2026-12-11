# Rejected assemblies in the STL-surface route: causes and fixes (for 0.6.1)

The coordinator's task, 2026-12-10: why the STL-surface route rejects most whole-part assemblies (v0.5.16: 178 of 200),
ranked by class, with fixes at the source, never worse than live 0.6.0. Engine copies:
- `engine-060/` is live 0.6.0 as copied at 16:20;
- `engine/` is mine, with every change behind a switch, off by default.

The performance session owns the round mechanics (byte-identical); see its
`experiments/performance/ENGINE-0.6.1.md`, section 6.

**Outcome:**
- 0.6.1 ships the 2 um weld alone (`release-0.6.1/weld.patch`; see "0.6.1" at the end).
- The weld with the looser limits, their fallback and the miscount fix (`release-0.6.1/weld-limits.patch`) is the
  first candidate for 0.6.2. It passed every engine check, but one Fusion edit fails on Hebelhalter. That is open
  (see "Fusion gate").

Run outputs under `out/` (STEP files, reports, census event files, logs) stay on the build machine. The repo export
(`MANIFEST.txt`) keeps the tables this write-up cites.

## Census (`scripts/census_run.py`, `out/census-27.md`)

194 assemblies on the 27 parts, 164 rejected.
- **161 are one check:** "a gap it would state is too large for a short edge beside it", the crowded check after
  every curved face is built. A vertex's stated gap must be at most 0.25 of the smallest feature beside it.
- 3 are kernel refusals of a face.
- Only the worst crowded vertex is raised per round, and its bands move one rung down the easing ladder, so a part
  walks many rounds.

## Why the vertices are crowded

Sources: `FLATFACE_CROWDED_DETAIL=1` here, and the performance session's per-vertex records of all 161.
- **The gap:** a vertex takes the whole sag of every straight chord beside it. 139 of 161 gaps come from a chord
  longer than the vertex's shortest edge (median 29x longer). Gaps run 1.2-36 um, median 5.5 um.
- **What it is compared with:**
  - 38 are a short edge (median 0.31 um), 25 of them at most 2 um. These are STL vertex pairs 0.07-2 um apart that the
    CAD export left.
  - 123 are a sliver's height, the vertex's distance to the opposite edge (median 9.9 um): 27 at most 2 um, 39 at
    most 5 um, 64 at most 10 um.

## Tried

### The vertex states only its own offset, not the chords' sag (`FLATFACE_VERTEX_GAP=own`)

- trigger: rejections go 21 -> 0.
- left magazine rear: the self-check finds the surface meeting itself 4 times instead of once, and its triangles go
  255 -> 376.
- The edges' wide tolerance tubes then reach past their vertices: the kernel needs vertex tolerance >= edge
  tolerance. Not the fix.

### Weld micro edges before recognition (`FLATFACE_WELD_MM`, `flatface/weld.py`)

How it works: every edge shorter than the threshold collapses, shortest first. The vertex used by more triangles stays
exactly where it is and its partner joins it. A collapse is made only where the mesh stays manifold (link condition)
and no triangle turns over. It runs in `rebuild_recognise.load_mesh`, so every route sees the welded mesh.

In-memory census on two parts:

| part | weld | rejected | faces made |
|---|---|---|---|
| left magazine rear | none | 17 | 482 |
| | 2 um | 7 | 379 |
| | 5 um | 6 | 371 |
| | 10 um | 5 | 371 |
| trigger | none | 21 | 2,586 |
| | 2 um | 16 | 2,322 |
| | 5 um | 13 | 2,320 |
| | 10 um | 13 | 2,314 |

**Full pipeline at 2 um** (`scripts/run_variant.sh weld2 FLATFACE_WELD_MM=0.002`, one job, `out/weld2`):
against the 0.6.0 final benchmark (`release/noise-stability/out/final-060`), checked by `final_check.py`
(`out/weld2-{parts,fixtures}-check.md`).

- **27 parts: 26,336 -> 25,665 faces, a further 671 fewer.** Routes, the reopen check and outcomes are unchanged.

  | part | faces |
  |---|---|
  | trigger | 2,613 -> 2,350 |
  | left magazine rear | 498 -> 385 |
  | Left magazine | 1,536 -> 1,433 |
  | Magazine_body_200mm_1 | 4,965 -> 4,865 |
  | Right magazine rear | 691 -> 614 |
  | Right magazine | 1,633 -> 1,618 |

- **28 fixtures:** identical.
- **trigger's pipeline distance:** 13.6 -> 16.9 um (+3.3, past the 1 um rule). It now draws 2 more true tori, and the
  pipeline's compare() samples a tessellation at 10 um deflection.
  - Measured finely (`scripts/fine_distance.py`: 0.5 um tessellation, both ways), both results lie 13.57 um
    (STL -> result) and 13.68 um (result -> STL) from the STL, at the same points. The STEP is no farther from the
    STL.

**The test suite with the weld on** (`FLATFACE_WELD_MM=0.002`, `engine/tests`): 188 tests pass, 18:57-19:08
(`out/suite-weld2.txt`).

**Noise agreement** (`scripts/run_agreement.sh weld2 FLATFACE_WELD_MM=0.002`, one job, 18:57-22:43,
`out/agree/weld2-table.md`). 115 noisy inputs went through both 0.6.0 and the weld: the 81 jittered copies (v1-v3),
the 27 per-vertex copies (j1) and the 7 3MFs. Each was compared with its own engine's STL run. "Agree" means the same
outcome, route, face count and reopen check, distance within 1 um, and volume within 1e-5.

- **Copies that agree: 47 of 115 under 0.6.0, 46 under the weld.** The one lost is left magazine rear v1, and
  0.6.0's match there was by chance: v1 had 498 faces like the STL run, but 252 triangle facets against its 255. Under
  the weld every copy of that part is 1-7 faces off (385 against 384, 384, 378). Under 0.6.0 they were 0-7 off (498
  against 498, 497, 491).
- **Volume changes between a copy and its STL run: 16 -> 10.**
  - trigger: 0.6.0's v2 and j1 were 67 and 72 faces off, with the volume 0.3 mm3 off. Under the weld they are 2
    faces off, with no volume change.
  - Right magazine: 0.6.0's v3 and j1 were 55 and 76 faces off, with the volume 7.3 mm3 off. Under the weld they are
    10 and 31 faces off, with no volume change.
  - HP tray j1: still takes the STL-surface route where the STL took sections, but with the same 37 faces (32 under
    0.6.0).
- **Magazine_body_200mm_1: the weld's 100-face gain does not survive noise.** The weld collapses the same micro edge
  (1.23 um) in every copy, yet the copies keep 0.6.0's face counts: 4,970 (3MF), 5,200, 5,293, 6,082 and 5,022 (j1).
  The STL run drops 4,965 -> 4,865, so the copies now sit 100 faces further from it. The STL run's gain is 2 more
  sphere faces (2 -> 4), with 79 fewer triangle facets and 21 fewer flat faces. In the copies the weld changes only
  the welded spot (one flat face becomes a facet), and the spheres stay at 2: those two spheres are fragile under
  noise with or without the weld.
- All other parts give the same differences under both engines. Per-vertex copies (j1): 4 of 27 agree under both.

**Verdict:** no worse in substance. Counted strictly, one copy fewer agrees exactly, for the chance reason above.
Volume changes 16 -> 10.

### Sliver collapse after the weld (`CENSUS_SLIVER_MM`, `weld.collapse_slivers`): no gain

How it works: a sliver's apex moves onto the foot of its height on the opposite edge, the sliver goes, and the
triangle across splits in two (`out/census-sliver-*.jsonl`, in memory, after the 2 um weld).

| part | weld 2 um | + slivers 2 um | + slivers 5 um |
|---|---|---|---|
| left magazine rear | 7 rejected, 379 faces | 7, 382 | 5, 524 |
| trigger | 16, 2,322 | 16, 2,322 | 16, 2,326 |

At 5 um, left magazine rear's triangles given up by flat faces go 27 -> 145: an apex on a plane, moved onto an edge
off it, takes its triangles off the plane. Dropped.

### Separate limits for short edges and slivers' heights, with a fallback (`engine-b/`, an experiment)

`engine-b/` is a copy of `engine/`, made while the noise agreement used `engine/`. Its crowded check reads
`gap > min(EDGE_SHARE x edge, HEIGHT_SHARE x height)` when `FLATFACE_EDGE_SHARE` and `FLATFACE_HEIGHT_SHARE` are set.
Both at 0.25 reproduce the old check: the census equals the weld's exactly (`out/census-b-off.jsonl`). In memory,
after the 2 um weld:

| part | weld 2 um | edges 0.45 | heights 0.9 | both | both + fallback |
|---|---|---|---|---|---|
| left magazine rear | 7 rejected, 379 faces | 7, 379 | 1, 368 | 0, 360 | 0, 360 |
| trigger | 16, 2,322 | 16, 2,322 | 12, 2,339 | 12, 2,339 | 14, 2,320 |

- After the weld, every crowded vertex left is limited by a sliver's height: the edge limit alone changes nothing.
- **Why trigger got worse:** the looser height limit lets vertices 865 and 866 pass. Their stated gaps are 4.1 and
  3.9 um beside a flat sliver 13.75 um high, 0.3 of it. The self-check (BRepAlgoAPI_Check) then finds the surface
  meeting itself at 4 vertices, and its release gives up a band and 3 flat faces: +17 faces. So the 0.25 guards
  more than overlapping tolerances: a curved face bulging by its gap can meet a thin flat facet beside it.
- **The fallback:** when the self-check fails, vertices that passed only by the looser limits, within 1 mm of a place
  it names, go back to the old limit, and the round re-plans without counting a repair. On trigger: vertex 865 goes
  back, band 60 gives way, and the self-check passes, 2 faces under the weld alone.
- Two bugs of mine on the way, both name collisions with the engine's own locals in `_assemble` and `build_on_mesh`
  (`edge`, `named`), caught by the 0.25 sanity run and a tier failure. Experiment locals there now start `_x_`.

### The 27-part census under the weld, and under the weld with the looser limits and fallback

`scripts/run_census.sh NAME ENGINE_FOLDER VAR=value ...` runs one process per part and resumes a stopped census.
Ran 22:47-23:15 (`out/census27-{weld2,revoke}.jsonl`; side by side in `out/census27-compare.txt`). Faces made in
memory, before merging:

| | faces made | rejected assemblies | assemblies | seconds |
|---|---|---|---|---|
| 0.6.0 | 26,210 | 164 | 194 | 792 |
| weld 2 um | 25,567 | 119 | 149 | 805 |
| weld + edges 0.45, heights 0.9, fallback | 26,575 | 57 | 87 | 673 |

Only parts that change are listed (faces made / rejected):

| part | 0.6.0 | weld | weld + limits | limits vs weld |
|---|---|---|---|---|
| HP tray | 32/0 | 37/0 | 37/0 | 0 |
| Hebel | 220/6 | 220/6 | 211/4 | -9 |
| Hebelhalter | 717/2 | 717/2 | 711/0 | -6 |
| Left magazine | 1,517/19 | 1,424/9 | 1,395/0 | -29 |
| **Magazine_body_200mm_1** | 4,960/23 | 4,862/22 | **5,995/4** | **+1,133** |
| Right magazine front | 1,986/1 | 1,986/1 | 1,983/0 | -3 |
| Right magazine rear | 664/27 | 590/15 | 566/7 | -24 |
| Right magazine | 1,619/27 | 1,603/20 | 1,573/10 | -30 |
| left magazine front | 1,918/1 | 1,918/1 | 1,916/0 | -2 |
| left magazine rear | 482/17 | 379/7 | 360/0 | -19 |
| slide block | 2,981/2 | 2,981/2 | 2,980/0 | -1 |
| trigger | 2,586/21 | 2,322/16 | 2,320/14 | -2 |

- Without Magazine_body_200mm_1 the looser limits make 125 fewer faces than the weld alone. No other part is worse.
- HP tray: the census forces the STL-surface route, where the weld makes 5 more facets. The pipeline takes the
  sections route for this part, with 37 faces under both engines.
- **Magazine_body_200mm_1 fails its main tier** under the looser limits: `RuntimeError: An edge of the surface is
  not shared by exactly two faces` (`_assemble`, the edge-use count after the flat faces). The fallback tier, "cut to
  what can be drawn exactly", then makes 5,995 faces. Under the 0.25 limit the crowded check rejected the same plan
  first (vertex 3285), so the miscount was never reached. No census on 0.6.0, the weld or any earlier experiment has
  a failed tier.

### Why Magazine_body_200mm_1's plan miscounts an edge (`scripts/why_uses.py`, `out/why-uses-mb200_1.txt`)

The one edge used other than twice is mesh edge (3987, 3988), 1.01 mm long. Its triangles are cylinder band 5's and
flat 278's, and only band 5's end face holds it.

- Flat 278 shares one stretch of 8 vertices with band 5. Band 5 cuts it into pieces, and the flat face takes the
  pieces' edges in order (the `shared` stretches in `_assemble`).
- One piece, [3988, 3987], is a 1 mm arc beside flat 278, which leans to the cylinder's axis. `_outline` therefore
  marks it as ending on facets (`facets` True), and band 5 closes it with a thin face between its circle and the
  mesh edge.
- But the flat face was handed that piece's circle, not the mesh edge. So the circle has three faces (band, thin
  face, flat), the mesh edge has one, and `_assemble` raises.
- Under the 0.25 limit the crowded check had already rejected the plan, at vertex 3987, the end of that very piece.
  The miscount is in `_assemble` and has nothing to do with the limits.

**Fix** (`engine-b`, `flat_takes` in `_assemble`): where a piece of a shared stretch ends on facets, the flat face
takes the mesh edges along it, which the thin face also uses. Only plans that raised the RuntimeError change. None of
0.6.0's or the weld's 27-part census runs raised it, so their results stay the same.

With the fix, Magazine_body_200mm_1 under the looser limits keeps its main tier and makes 4,862 faces. That equals the
weld alone, face kind for face kind, in 27 assemblies against 25 (`out/census-mb200_1-fix.jsonl`). Relaxed vertices
there led the self-check to the surface meeting itself; the fallback sent them back to the 0.25 limit, and the rounds
then went as under the weld. **So on the census the weld with the looser limits, the fallback and the fix is never
worse than the weld alone on any of the 27 parts, and makes 125 fewer faces.**

### Full pipeline: weld 2 um + looser limits + fallback + the miscount fix (`out/limits`)

`ENGINE=engine-b bash scripts/run_variant.sh limits FLATFACE_WELD_MM=0.002 FLATFACE_EDGE_SHARE=0.45
FLATFACE_HEIGHT_SHARE=0.9`, one job, 23:29-00:03. Checked against 0.6.0 (`out/limits-{parts,fixtures}-check.md`)
and against the weld alone (`out/limits-vs-weld2-{parts,fixtures}.md`).

- **27 parts: 26,336 -> 25,540 faces, 796 fewer than 0.6.0 and 125 fewer than the weld alone.** Routes, the
  reopen check and outcomes are unchanged. Against the weld every part is never worse.

  | part | 0.6.0 | weld | weld + limits |
  |---|---|---|---|
  | trigger | 2,613 | 2,350 | 2,348 |
  | left magazine rear | 498 | 385 | 365 |
  | Left magazine | 1,536 | 1,433 | 1,403 |
  | Right magazine rear | 691 | 614 | 590 |
  | Right magazine | 1,633 | 1,618 | 1,588 |
  | Magazine_body_200mm_1 | 4,965 | 4,865 | 4,865 |
  | Hebel | 220 | 220 | 213 |
  | Hebelhalter | 717 | 717 | 711 |
  | Right magazine front | 1,993 | 1,993 | 1,990 |
  | left magazine front | 1,926 | 1,926 | 1,924 |
  | slide block | 3,012 | 3,012 | 3,011 |

- **28 fixtures:** identical.
- **trigger's pipeline distance:** 13.6 -> 16.4 um against 0.6.0 (the weld read 16.9). The same tessellation
  artifact as the weld's: measured finely (`scripts/fine_distance.py`, `out/fine-distance-trigger-limits.txt`),
  0.6.0's STEP and this one both lie 13.57 um (STL -> result) and 13.68 um (result -> STL) from the STL, at the
  same points.
- **The suite with it on** (`FLATFACE_WELD_MM=0.002 FLATFACE_EDGE_SHARE=0.45 FLATFACE_HEIGHT_SHARE=0.9`,
  `engine-b/tests`): 188 tests pass, 00:03-00:12 (`out/suite-limits.txt`).

### Noise agreement of weld + limits (`out/agree/limits-table.md`)

`ENGINE=engine-b bash scripts/run_agreement.sh limits FLATFACE_WELD_MM=0.002 FLATFACE_EDGE_SHARE=0.45
FLATFACE_HEIGHT_SHARE=0.9`, one job, 00:13-03:10. A session restart killed it at 01:29 in the j1 step; it was started
again at 02:37 and kept the finished v step.

| 115 noisy copies | 0.6.0 | weld | weld + limits |
|---|---|---|---|
| agree exactly with their STL run | 47 | 46 | 47 |
| faces off, in total | 5,442 | 5,709 | 4,702 |
| volume changes | 16 | 10 | 11 |

- **The one volume change more than the weld:** trigger's per-vertex copy (j1).
  - That copy is the same under both engines: 2,350 against 2,352 faces, 5,396.241 against 5,396.242 mm3.
  - What moved is the limits' STL run. It draws 2 more faces as true curved surfaces (2,348 faces), which adds
    0.08 mm3, so the copy is 1.2e-5 off, just past the 1e-5 threshold.
  - Under 0.6.0 that copy was 72 faces and 0.3 mm3 off.
- **Better than the weld:**
  - Hebel: 4 of 4 copies agree, up from 3.
  - Magazine_body_200mm_1's v3: 5,066 faces against 6,082, with the STL run at 4,865.
  - Right magazine: 52 faces off against 61. Left magazine: 8 against 13.
- **More faces off than the weld:** Right magazine rear (+27) and slide block (+3), mostly on the per-vertex copies.
  Those copies are unchanged (831 and 3,356 faces under both); their STL runs got fewer faces (Right magazine rear
  614 -> 590).

**Verdict:** no worse in substance than 0.6.0, and better than the weld alone on two of the three counts. With its full
run (never worse than the weld on any part) and the suite, weld + limits has every check. It is the first candidate
for 0.6.2.

**Fusion gate (the coordinator, 2026-12-11; `release/face-reduction/experiments/release-061-check/limits/FUSION_CHECK.md`):**
one edit fails, so weld + limits is not ready for 0.6.2 yet.
- On Hebelhalter (717 -> 711 faces), offsetting the 122.7 mm2 plane at (-101.730, 6.2, 20.761) by -0.2 mm fails
  with ASM_API_FAILED, also when repeated alone. On 0.6.0 the same offset works (-24.539 mm3). The edit set is
  `005-v0516` in `experiments/feature-rebuild/final-check/sets-final-check.json`.
- The other parts are as good as 0.6.0 or better:
  - left magazine rear must-pass: 10/10;
  - Right magazine rear: 6/6;
  - Right magazine: 4/6;
  - slide block: the same errors as 0.6.0;
  - Hebel: 11/11;
  - 5 import-only parts each load as one valid solid.
- **Open, after 0.6.1 is out:** find what the limits change near that plane, where Hebelhalter loses its 6 faces.
  Then fix it, or keep the limits away from such places, for the coordinator to check again.

## 0.6.1: the weld alone, in the live tree

The coordinator chose the weld alone for 0.6.1 on 2026-12-11: the user finds things slow, and it already had every
check. `release-0.6.1/` holds both patches against 0.6.0, with their settings as module constants (its README).

- **Port** (02:58, `scripts/apply_live.sh weld`): onto the live tree, which holds the performance session's four
  speedups (`v061-i`, live since 02:42).
  - `flatface/rebuild_recognise.py` changed (`WELD_MM = 0.002`); `flatface/weld.py` and `tests/test_weld.py` added.
  - The patch applied with no offsets. The live files are byte-identical to the tested copy
    `release-0.6.1/engine-061i-weld`.
  - Backup, hashes and `UNDO.md` are in `backup-live-2026-12-11-025819/` (on the machine only). Both ways back were
    tried on scratch copies of the live tree.
- **The speedups' caches** (metrics reuse, fillet projections):
  - `load_mesh` welds in `_recognise`, before recognition and before any solid exists.
  - The helper gets the welded arrays from the worker and does not read the file again.
  - The metrics cache is made later, in `_build`, and keys solids by identity. The projections key on points of
    the already-welded mesh.
  - So the weld cannot change a solid between two measurements.
- **The suite on the live tree** (02:58-03:06): 192 tests OK in 467 s (188 and the 4 weld tests). Its one traceback
  comes from a test that makes the sections route fail on purpose, as in the performance session's own suite log.
- **27 parts and 28 fixtures on the live tree against `out/weld2`** (`scripts/run_release_check.sh live-weld live
  weld2`, one job, 03:07-03:31; `out/live-weld-same-as-weld2-{parts,fixtures}.txt`): **the same, 27 of 27 parts and
  28 of 28 fixtures.**
  - The STEP files' DATA sections are byte-identical.
  - Every report fact is the same, in order, apart from the run's own times, process ids and memory peaks, and the
    compiled module's version string (`software.compiled_kernels`: 0.5.16 in weld2's engine copy, 0.6.0 in the
    live tree). That string is the only difference: a comparison without `--ignore` lists nothing else.
  - The section DXF files' entities, the validation lines and the summary rows are the same too.
  - The 27 parts total 25,665 faces (0.6.0: 26,336) and the 28 fixtures 240. Against 0.6.0
    (`out/live-weld-{parts,fixtures}-check.md`) the only flag is trigger's distance, the same 10 um tessellation
    artifact as weld2's.
  - Times, on a shared machine and so only indicative: the 27 parts took 934 s against weld2's 1,571 s on 0.6.0's
    code, and the fixtures 204 s against 292 s.

**The runners resume per copy** (`scripts/bench_step.sh`, used by `run_variant.sh` and `run_agreement.sh`):
- Each copy runs alone, and its folder moves into place only when it has finished, so a kill costs only the copy in
  progress.
- Tried on three fixtures: with one dropped, a second run ran 1 and kept 2. Those three came out the same as weld2's.
