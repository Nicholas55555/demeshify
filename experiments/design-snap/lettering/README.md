# Lettering masks for the feature route (experimental)

Text engraved into a flat face, or embossed on it, brings hundreds of small design surfaces. Every straight run of a
letter's outline becomes a wall, besides the floors and the islands in the letters. That is more than the feature
route can carve. These scripts find the text on the STL alone and write a mask. With it, the route carves the part
without the text, the face running on across it, and then puts the text back.

## How the text is found (`detect.py`)

- **A relief** is a connected set of triangles beside a large flat host face:
  - walls square to it, within 10 degrees;
  - caps parallel to it, within 3 mm: floors, tops, and islands such as letters' counters;
  - bordered only by the host, or by the host and one large flat face that cuts through the text, as where a part is
    split at a joint.
- **A region** is the reliefs on one host at one depth, close together. It is lettering when its outlines are mostly
  not convex, and it has three or more pieces or islands standing in its letters. A piece cut off by a joint, far
  from the rest of its text, counts when its host has lettering at the same depth.
- **For each region** it writes:
  - the host plane;
  - the footprint outlines;
  - the cap levels and their outlines;
  - a splice box;
  - the STL triangle ids, numbered as the feature route reads the STL;
  - the v0.5.16 faces inside, numbered as the route numbers them.

## Putting the text back

- **(a) Splice:** put v0.5.16 back into each region's box. This gives v0.5.16's text exactly.
- **(b) Tool:** `tool.py` builds the text as exact solids, each cap's outline extruded from its level to the host.
  They are cut from the part (engraved text) or added to it (embossed text), and lie on the STL within float32
  rounding. Letters a joint cuts through are left to (a).
- `box_check.py` lists anything a splice box holds besides the text and its host face. Only a planar joint face
  should be there: a box wall across a blend makes a seam.
- `tool.py --trial` tries (a) and (b) on a cut-out of v0.5.16 with the text area filled.

## Run

```
python -I lettering/detect.py part.stl part-lettering.json --name part --v516 part-v0516.step
python -I lettering/tool.py part-lettering.json part.stl part-lettering-tool.step
python -I lettering/box_check.py part-lettering.json part.stl
python -I lettering/picture.py part-lettering.json part.stl part-lettering.png
python -I lettering/strip_inputs.py part-lettering.json <design-snap input folder> <out folder>
```

- `detect_all.py` runs `detect.py` over a feature-route parts list.
- `strip_inputs.py` writes the design-snap input files without the text's surfaces.
- `look.py` and `density.py` give a first look at an STL: shaded views, and where its small triangles are.
- The mask's format and how the route uses it are in `FORMAT.md`.

## Limits

- Flat hosts only.
- Walls within 10 degrees of square. The tool assumes square walls.
- A lone glyph counts only if it has islands.
- Embossed text goes through the same code, but no test part has any, so it is untested.
