# 0.6.1: the kernel-rejection patches

**0.6.1 ships `weld.patch`, the weld alone.** It went into the live tree at 02:58 on 2026-12-11, on top of the
performance session's speedups (see Checks).

`weld-limits.patch` is the first candidate for 0.6.2. Its never-worse run, suite and noise check passed. One Fusion
edit fails on Hebelhalter, which is open; `../RESULTS.md` has the details.

Two patches against pristine 0.6.0 (`../engine-060`), in the performance session's patch format (headers `a/` and
`b/`, the files' own CRLF lines kept). Apply from an engine's root:

    patch -p1 --binary --no-backup-if-mismatch < release/kernel-rejections/release-0.6.1/weld-limits.patch      (or weld.patch)

Both apply to 0.6.0 exactly. They also apply to 0.6.1 with the speedups, with line offsets only and no fuzz.
0.6.1 here is `v061-i`, the live tree since 02:42 on 2026-12-11.

`--no-backup-if-mismatch` matters there: on an offset, GNU patch otherwise leaves a `rebuild_patches.py.orig` beside
the file, which would end up in the package. `bash scripts/make_patches.sh` writes the patches again from the
folders below.

| patch | files | what it does |
|---|---|---|
| `weld.patch` | `flatface/rebuild_recognise.py`; new `flatface/weld.py`, `tests/test_weld.py` | Welds edges shorter than 2 um as the mesh is read (`WELD_MM = 0.002`). |
| `weld-limits.patch` | the same; `flatface/rebuild_patches.py`; new `tests/test_gap_limits.py` | The weld, plus the crowded check's separate limits for short edges and for slivers' heights (`EDGE_GAP_SHARE = 0.45`, `HEIGHT_GAP_SHARE = 0.9`), with their fallback to 0.25 near where the self-check finds the surface meeting itself (`REVOKE_NEAR_MM = 1.0`). Also fixes the shared-stretch edge miscount (`flat_takes` in `_assemble`). |

The settings are module constants, so a plain run with no environment switches gives the variant's results. The app
sets none.

**The code is the code that was checked.**
- `weld.patch` is `../engine` run with `FLATFACE_WELD_MM=0.002`:
  - `weld.py` has the same code; only its docstring changed;
  - `_welded` reads the constant instead of the switch.
- `weld-limits.patch` is `../engine-b` run with `FLATFACE_WELD_MM=0.002 FLATFACE_EDGE_SHARE=0.45
  FLATFACE_HEIGHT_SHARE=0.9`, with these changes:
  - the diagnostics that were off are gone (`FLATFACE_CROWDED_DETAIL`, `FLATFACE_VERTEX_GAP`);
  - the switches are now constants, with the same arithmetic;
  - the fallback's two module-level lists live in the round's own state (`_State.strict_at`;
    `_assemble(..., strict_at, relaxed)`). They are emptied exactly where they were before: a new `_State` per tier,
    and a new list per assembly. `_assemble` has one caller.
- `weld.patch` leaves out the miscount fix: the weld alone was checked without it.

**The new tests** take well under a second:
- `test_weld.py`, 4 tests: a 1 um edge in a closed mesh is collapsed, its busier end stays exactly where it was, and
  the mesh stays closed with its volume; a 3 um edge is left alone; `load_mesh` welds as it reads.
- `test_gap_limits.py`, 4 tests: the two limits, kept apart, give 0.6.0's feature sizes bit for bit; the shares
  leave the kernel's tolerances clear (2 x 1.1 x 0.45 and 1.1 x 0.9 both stay under 1); a new round's state holds no
  vertex to the old limit.

## Folders

| folder | what |
|---|---|
| `engine-weld`, `engine-limits` | 0.6.0 with each patch |
| `engine-061i` | the performance session's `local/engines/v061-i` (the package and top-level modules), with `scripts/`, `tests/` and `examples/` from 0.6.0, which the speedups leave alone. The live tree equals it, apart from the rebuilt `.pyd` (link time stamps) and two packaging scripts. |
| `engine-061i-weld`, `engine-061i-limits` | `engine-061i` with each patch |

## Checks

**`weld.patch`, the 0.6.1 release:**
- Before the port it had its full run as `../engine` with the switch (`out/weld2`: 26,336 -> 25,665 faces, fixtures
  identical), the suite and the noise check.
- In the live tree (02:58, on the speedups): the suite passes, 192 tests in 467 s (188 and the 4 weld tests).
- 27 parts and 28 fixtures on the live tree are the same as `out/weld2`:
  - the STEP files' DATA sections are byte-identical;
  - every report fact is the same, in order, apart from the run's own times and ids and the compiled module's
    version string (0.5.16 in the engine copy, 0.6.0 in the live tree);
  - the section entities, validation lines and summary rows match.

  So the switch's results and the constant's are one. The details are in `../RESULTS.md`, "0.6.1".

**`weld-limits.patch`, for 0.6.2:**
- Engine checks, as `../engine-b` with the switches: the never-worse run (`out/limits`: 25,540 faces, never worse
  than the weld on any part), the suite (188), and the noise check (no worse in substance).
- One Fusion edit fails on Hebelhalter (open).
- Not yet proven: that the release form, with its constants and no switches, gives `out/limits` byte for byte. Its
  copies `engine-limits` and `engine-061i-limits` are ready. The same check as the weld's
  (`scripts/run_release_check.sh`), plus `scripts/run_check_reuse.sh` for the speedups' caches, comes before it is
  ported.

## Into the live tree

    bash scripts/apply_live.sh weld-limits        (or weld)

1. Checks that the live files the patch changes are `engine-061i`'s and that the files it adds do not exist yet.
2. Copies the changed files to `backup-live-<date and time>/`, with their SHA-256 and an `UNDO.md`.
3. Applies the patch after a dry run.
4. Checks that the changed and added files are byte for byte those of `engine-061i-<variant>`, and that no `.orig`
   or `.rej` file was left.

Both routes back were tried on scratch copies of the live tree:
- following `UNDO.md` (copy the two files back, remove the added ones);
- reversing the patch (`patch -p1 -R --binary --no-backup-if-mismatch < .../weld-limits.patch`).

Each restored `engine-061i` exactly.
