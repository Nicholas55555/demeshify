# Reduce faces further (experimental)

An option of the Rebuild workflow, off by default. In the window it is the box **Reduce faces further
(experimental, slow)**. On the command line it is `--reduce-faces`.

## What it does

Once the rebuild has a complete result, the option tries several other ways to rebuild the same part with fewer
faces:

- the fillets and rounds rebuilt as true blends on a sharp version of the part;
- the normal result spliced into the few places where that rebuild misses;
- regions of leftover facets replaced one at a time by true or fitted faces;
- engraved lettering rebuilt as straight walls.

Each candidate is checked against the STL and against the normal result. A candidate is kept only if both are true:

- **It is nowhere worse.** Every vertex of the STL lies within 5 micrometres of it, or at least no farther from it than
  from the normal result. It misses no part of the STL's surface that the normal result covers.
- **It has at most 90% of the normal result's faces.**

If several candidates pass, the one with the fewest faces wins. If none passes, the normal result is the result.

The winner's file then goes through the same final check as a normal result: it is opened again and must lie within
"Max deviation from STL" wherever it is sampled. If it does not, the normal result stands.

When a candidate wins, it becomes the part's STEP, and the normal result is kept beside it in the Details folder as
`result-normal.step`. The report and the log say:

- which way won;
- the face counts before and after;
- which steps were skipped, and why.

On the 27 test parts, 12 got a reduced file: 15,221 faces in all instead of 25,665 (-40.7%). For example:

| Part | Normal result | Reduced |
|---|---|---|
| Left magazine front | 1,926 faces | 100 |
| Washer | 147 faces | 10 |
| Hebelhalter | 717 faces | 39 |
| Magazine_body | 5,032 faces | 3,409 |

The other 15 kept their normal result. Of the 28 small test meshes, 2 changed.

In the Fusion tests, edits that work on the normal result also worked on 11 of the 12 reduced files, apart from single
walls of letters. The twelfth is described under Limits.

## Run time

The option is slow:

- **Small and medium parts:** half a minute to 25 minutes in the tests. The washer took 1 minute, the left magazine
  front 5 minutes.
- **Large parts:** 40 minutes to 1.5 hours in the tests. A part with a lot of engraved lettering can take about
  2.5 hours.

With the option on, a batch works on one part at a time, and each part may take up to 5 hours longer than its normal
time limit. **Cancel** stops every step at once. The cancelled part is then not saved.

## Memory

The steps watch the computer's free memory (free commit, the memory Windows can still promise to programs):

- A step starts only when enough is free: 4.5 GB for most steps, 3.5 GB for the light ones (the lettering walls and the
  checks). It waits up to 15 minutes for that; after that it is skipped.
- A running step is stopped if free memory falls below 3 GB.
- One step may use up to 8 GB.

A skipped or stopped step is listed in the report, and the part's file is then the best of what did run, or the normal
result.

The app itself holds about 1.6 GB while the steps run. With about 7 GB free before you start, every step can finish on 25
of the 27 test parts. The two long magazine bodies with lettering need more for one step, but their reduction comes from
the lettering walls, which need little.

Task Manager shows the figure under Performance, Memory, Committed: what is free is the second number minus the first.
For large parts, close other big programs (browsers, CAD) first.

## Limits

- **It is experimental.** Check the result in your CAD program before relying on it.
- **STL files in millimetres only.** Other files and units get the normal result, with a note in the report.
- **Not together with "Merge smooth facet patches".** Choose one of the two.
- **Known limitation: Fusion offsets next to spliced chamfers.** Fusion may fail to offset faces next to chamfers
  built by the splice. One of the 27 test parts (left magazine rear) shows this. Every other test part's reduced
  file passed the Fusion checks.
- **Known limitation: single walls of engraved letters.** In Fusion, offsetting one wall of a letter can fail where it
  meets the next wall at a shallow angle. Offsetting the whole smooth stretch works.
- **Fitted curved faces.** Some reduced files contain fitted curved faces (B-splines) where the STL was a free-form
  blend.

## Command line

```
Demeshify.exe --rebuild part.stl --units mm --output-dir NEW_FOLDER --reduce-faces
```

`report.json` holds what the reduction did under `stages.reduce`.

Its working files stay in the `reduce` folder beside the report (in the window, in the part's Details folder). Large
parts took up to about 130 MB in the tests. You can delete that folder once you have the result.
