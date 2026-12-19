Demeshify v0.6.3 | Portable Windows x64

1. Use Extract All and choose a short, writable folder of its own, such
   as Downloads\Demeshify-v0.6.3. Double-click Demeshify.exe in it.
   Keep the adjacent _internal folder next to the EXE.
2. The app keeps everything it writes in that folder: results in Output,
   one folder per run named by date, time and part; a log per session in
   Logs; your last choices in settings.json. A version extracted to a
   folder of its own keeps its own results, so a new version never
   overwrites an old one's. Output folder in the window sends results
   elsewhere.
3. Choose a mesh with Browse STL... (several at once if you like):
   STL, 3MF, OBJ, PLY, AMF, or a STEP or IGES made only of flat faces.
   STL Folder... takes every STL, 3MF, OBJ, PLY and AMF in a folder,
   each part once. Start with examples\example_plate_with_hole.stl. Its
   units are millimeters. STL, OBJ and PLY files have no units: confirm
   the original units of your own. 3MF, AMF, STEP and IGES files state
   theirs, and those are used.
4. Performance sets how much of the computer a run may use. Light leaves
   it free for other work. Balanced, the default, works on one part at a
   time as fast as one part goes. Maximum uses everything, and on a
   large computer works on two parts at once. The line below it says
   what each means on your computer; with Custom you set the numbers
   yourself.

REBUILD (PROTOTYPE)

Choose "Rebuild (prototype)" under Conversion workflow to turn an STL
into a solid made of true surfaces instead of facets. It recognises
the planes, cylinders, cones, spheres and tori the STL lies on, builds
the part from them, and then measures the result against the STL.

  a. Tick "I confirm the STL units selected above".
  b. Analyze STL lists what was recognised, threads included, and
     builds nothing.
  c. Build STEP builds the solid, writes it as STEP, opens that STEP
     again and measures it. If every sampled point of it and of the
     STL is within "Max deviation from STL" of the other (0.1 mm by
     default), the STEP is saved in the run's folder as <part>.step,
     with <part>.report.json beside it and everything about how it
     was made in Details.
  d. Where the built body does not match, the STL's own surface is
     used: spliced into just the places that did not match, or for
     the whole part. A part built on the STL surface still gets one face
     per flat region and one true cylinder, cone, torus or sphere for
     each that is recognised. Where the outline of such a face is no
     exact curve, it ends on the STL's own straight edges there. The
     rest stays as facets. The result is a valid solid within the
     deviation. The log names the route and counts the true faces and
     the facets.
  e. Only when no route gives a valid, matching solid is nothing
     published. The best attempt is then kept in Details as
     partial.step, and the log says how far off it is.

The supplied plate becomes 7 faces, 6 planes and 1 true cylinder,
where the other workflows give 132. examples\example_twisted_boss.stl
shows the fallback. It is built on the STL surface: its four rounded
corners are true cylinders and its twisted boss, which no simple
surface describes, stays faceted (75 faces; Direct planar gives 127).
examples\example_filleted_pocket.stl shows blends: the fillets round
the floor of its pocket come back as 4 true cylinders and 4 true
tori, 23 faces in all and no facets left (Direct planar gives 919).
examples\example_mitred_block.stl shows ellipses: four fillets that
meet in mitres and a hole drilled at an angle come back as 5 true
cylinders, 11 faces in all (Direct planar gives 147).
examples\example_s_bend_plate.stl shows true faces that end on
facets. One side of the plate swings out in an S-shaped curve, and
the fillet round the top edge is no simple surface there. Its five
straight stretches come back as true cylinders. Two of them end in
their circle where the facets of the curve begin, and the curve
stays faceted (181 faces; Direct planar gives 291).
examples\example_set_screw_boss.stl shows cylinders that cross. A
round boss with a bore stands on a plate, and a set-screw hole goes
through both of its walls. The hole meets the outside of the boss
and the bore in four curves. Each curve is one exact edge shared by
the two cylinders, and the boss and the bore are still one face
each, with the holes in them (12 faces: 7 planes, 4 cylinders and
the torus round the foot of the boss; Direct planar gives 1,475).
examples\example_channel_with_free_form_end.stl shows surfaces drawn
whole. A half-round channel with rounded edges runs along a block and
out through its end, and that end swings out in a free-form curve. The
channel and the rounded edges come back as 6 true cylinder faces that
run the length of the block and end on the STL's own straight edges
where they meet the free-form end, which stays faceted (141 faces;
Direct planar gives 302, and so did version 0.5.5, which drew none of
the channel).

BATCHES

Choose several STLs, or a folder of them, and Analyze or Build works
through them one after another (two at a time with Maximum on a large
computer). A batch gets one folder, "<date time> batch of N", with a
folder per part and summary.csv: one line per part with what became of
it, its faces, route, deviation and time. Cancel stops what is running
and the rest of the batch; whatever was already saved stays.

REDUCE FACES FURTHER (EXPERIMENTAL)

A Rebuild option, off by default: "Reduce faces further (experimental,
slow)", or --reduce-faces on the command line. After a complete
result it tries more ways to rebuild the part with fewer faces: the
fillets and rounds rebuilt as true blends on a sharp version of the
part, the normal result spliced into the places that rebuild misses,
regions of leftover facets replaced one at a time, engraved lettering
rebuilt as straight walls. One of these is kept only if every vertex
of the STL lies within 5 micrometres of it, or at least no farther
from it than from the normal result; if it misses no part of the
STL's surface that the normal result covers; and if it has at most
90% of the normal result's faces. The one with the fewest faces wins.
Its file must then pass the same final check as a normal result, and
the normal result is kept in Details as result-normal.step. If none
qualifies, the normal result stands.
On the 27 test parts, 12 got a reduced file: 15,221 faces in all
instead of 25,665 (-40.7%), e.g. left magazine front 1,926 -> 100,
washer 147 -> 10, Magazine_body 5,032 -> 3,409.
- Slow: half a minute to 25 minutes on small and medium test parts,
  40 minutes to 1.5 hours on large ones, and about 2.5 hours with a
  lot of engraved lettering. A batch then works on one part at a time,
  and a part may take up to 5 hours longer than its time limit.
  Cancel stops everything; the cancelled part is not saved.
- Memory: a step starts only when Windows can still promise 4.5 GB
  (3.5 GB for the light steps). It waits up to 15 minutes and is then
  skipped; below 3 GB a running step is stopped. Skipped steps are
  listed in the report. The app itself holds about 1.6 GB meanwhile,
  so with about 7 GB free before you start, every step can finish on
  25 of the 27 test parts. For large parts, close other big programs
  first.
- STL files in millimetres only; other files and units get the normal
  result. Not together with Merge smooth facet patches.
- Known limitations in Fusion: offsetting faces next to chamfers that
  the splice built can fail (seen on one test part, left magazine
  rear), and so can offsetting a single wall of an engraved letter
  where it meets the next wall at a shallow angle. Offsetting the
  whole smooth stretch of a letter's walls works.
- Experimental: check the result in your CAD before relying on it.

NEW IN 0.6.3
- Fixed: the Fusion 360 script that a part made only of extrusions
  gets drew the part wrong when one of its outlines has a rounded
  inner corner. Fusion showed no error; the body was simply too big,
  by 5 to 13% on the four test parts that get such a script. With the
  fix all four match their STEP file in Fusion.
- If you used a script made by an earlier version, build the part
  again with this one, or use its STEP file. STEP files were never
  affected.
- Nothing else changed: the engine gives the same results as 0.6.2.

NEW IN 0.6.2
- "Reduce faces further (experimental, slow)", a new Rebuild setting,
  off by default: fewer faces on 12 of the 27 test parts (25,665 to
  15,221 in all), for minutes to hours of extra time. See REDUCE FACES
  FURTHER above.
- With it off, every result is the same as in 0.6.1: checked on the
  27 test parts and 28 test meshes.

NEW IN 0.6.1
- Faster: the 27 test parts convert in 22.6% less time than with
  0.6.0 (708 s against 915 s in all, on one quiet computer) and use
  15.7% less processor time. The magazine parts gain most: left
  magazine rear 53 -> 25 s; Right magazine rear, Left magazine and
  Right magazine about 40% faster. The speed-ups change no result:
  every output was checked byte for byte on the 27 test parts and
  28 test meshes.
- Fewer faces: mesh edges shorter than 2 micrometres are now closed
  up when the mesh is read. These leftovers of the export made the
  CAD kernel refuse some faces, which then stayed as triangle facets.
  671 fewer faces on the 27 test parts (26,336 to 25,665), on six of
  them: trigger 2,613 -> 2,350, left magazine rear 498 -> 385, Left
  magazine 1,536 -> 1,433, Magazine_body_200mm_1 4,965 -> 4,865,
  Right magazine rear 691 -> 614 and Right magazine 1,633 -> 1,618.
  The other 21 come out exactly as in 0.6.0. In Fusion, two plane
  offsets that failed on 0.6.0 now work (one each on Right magazine
  and Right magazine rear), and every edit that worked before still
  does.

NEW IN 0.6.0
- FlatFace Fusion is now Demeshify. The program is Demeshify.exe, and
  where its own folder cannot be written to it keeps its files in
  %LOCALAPPDATA%\Demeshify. Up to 0.5.16 it was FlatFace Fusion.
- More mesh files in: 3MF (with its units, placements and several
  objects; slicer modifier, negative and support-blocker volumes and
  support objects left out; colours ignored), OBJ, PLY (ASCII or
  binary), AMF, and STEP or IGES files made only of flat faces, as mesh
  converters write them. Several objects in one file become several
  bodies. Each run's report records the file's format, its units and
  how precisely it states its coordinates. A STEP or IGES with curved
  faces is already a CAD model and is refused. Noisy scans (PLY from a
  scanner) are read, but nothing in them is recognised: they come back
  as facets.
- Steadier results: tiny differences in the input, such as those
  between the STL and the 3MF export of one model, no longer change
  which shapes are recognised. Never worse than 0.5.16 on the 27 test
  parts, with 282 fewer faces in all (26,618 to 26,336). Magazine_lock
  is now within 3.4 micrometres of its STL instead of 26.7: a flat
  face that was read as a rounded one is flat again.
- "Merge smooth facet patches (experimental)", a new setting, off by
  default. It merges smooth patches of leftover facets into single
  faces: about 10% fewer faces on the test parts. It is off by default
  because a few of the merged curved faces may not delete cleanly in
  Fusion.

NEW IN 0.5.16
- 0.5.15 made two of the test edits fail in Fusion on one benchmark
  part (press-pulling a face and offsetting a channel). The change
  behind it is withdrawn: this version is 0.5.14 with 0.5.15's
  narrow cones only. Use it instead of 0.5.15.
- On the arm among the benchmark parts, a narrow chamfer band is the
  cone it should be, its edges are exact (edges that state a gap
  206 -> 48), and Fusion can offset its side face. Every other
  benchmark part comes out as in 0.5.14.

NEW IN 0.5.15
- A narrow band between two chamfer faces, recognised as a ring
  where the STL says a cone, is the cone now. On the arm among the
  benchmark parts this gives the chamfer chains exact edges all
  round (edges that state a gap 206 -> 48), and Fusion can offset
  its side face, which it could not before.
- Where curved surfaces about one axis meet at a corner that could
  not be put exactly, they keep their exact edge all but its last
  piece. Over the 19 benchmark parts built on the STL surface:
  5,117 edges that state a gap instead of 5,445. Parts built from
  sections or by carving come out as before.

NEW IN 0.5.14
- Where a curved surface meets a flat face, their shared edge stays
  exact piece by piece: one corner that cannot be met no longer puts
  the whole edge on the STL's straight edges. The flat faces beside
  keep their triangles, so far fewer triangles are left over. The
  arm among the benchmark parts goes from 1,055 faces to 95.
- Over the 19 benchmark parts built on the STL surface: 5,445
  edges that state a gap instead of 6,677, and 17,704 triangles
  left instead of 18,624. Parts built from sections or by carving
  come out as before.

NEW IN 0.5.13
- Parts built on the STL surface get more exact edges and fewer
  triangles. Where curved surfaces of different axes share a corner,
  the corner is put where both can reach it, so both keep their true
  edges there; a surface that still cannot reach one corner keeps its
  true edges everywhere else and follows the STL only at that corner.
- A rounded edge between two crossing round surfaces (the end of a
  slot cut into a curved channel, say) is one smooth face now, true
  to its round cross-section, instead of a chain of patches and
  triangles; a corner blend that turns a little tighter than its own
  radius is one face too. Small chamfer strips beside such corners
  stay whole.
- Over the 19 benchmark parts built on the STL surface: 6,677 edges
  that state a gap instead of 8,624, and 18,624 triangles left
  instead of 20,279. A few parts trade some of one for the other.
  Parts built from sections or by carving come out as before.
- In Fusion, the left magazine rear's channel now takes Offset Face,
  and its fillets delete as Fusion's own fillets do: with the
  fillets that run into them. Parts built on the STL surface take
  longer than in 0.5.12.

NEW IN 0.5.12
- The same STL gives the same STEP file every time. A part rebuilt in
  part by carving (a countersink, a cross-hole, a spliced place) used
  to come out a little different from run to run, by less than a
  millionth of a millimetre: the surfaces were cut in an order that
  changed with every process. They are cut in a fixed order now.
- Such parts can differ from 0.5.11's in those last digits; their faces
  and every other part are as before.

NEW IN 0.5.11
- A part no longer waits for the engine to load. The app starts its
  worker (and, with Balanced or Maximum, its helper) as soon as you
  choose STLs, and keeps them from one run to the next, so a part
  chosen a few seconds before Analyze or Build starts at once. The
  seven example STLs, chosen and built one at a time, took 22 s from
  Build to done instead of 55 s (2 to 7 s each instead of 6 to 11 s).
- The kept processes use memory while the window is open (each about
  270 to 650 MB) and stop after 10 minutes unused, or with the window.
  Light keeps no helper. The results are those of 0.5.10.

NEW IN 0.5.10
- Parts no longer wait for a new process each. A run keeps one worker
  process for each part it does at once (and, with Balanced or
  Maximum, one helper) and hands them one part after another, so only
  the first part of each waits for the engine to load: 3 to 4 s saved
  on every other part on the build machine. The 28 benchmark fixtures,
  three at a time, took 105 s of work added up instead of 211 s (63 s
  on the clock instead of 74 s); the 27 real parts, two at a time,
  915 s instead of 993 s (7 min 44 s instead of 8 min 20 s).
- The same results: a part comes out of a warm worker as from a worker
  started for it, its STEP file byte for byte (54 of the 55 benchmark
  files; the 55th differs from run to run with either).
- The body in a STEP file is named after the part (the STL's name)
  instead of "Open CASCADE STEP translator 7.9 1"; a part of several
  bodies names them "<part> 1", "<part> 2" and so on.
- A warm process keeps some memory from one part to the next, and the
  next part's memory limit counts it: one that keeps more than an
  eighth of that limit is replaced before the next part.

NEW IN 0.5.9
- Faster rebuilds. The parts of the engine that ran many small steps in
  Python now run as compiled code (written in Rust, inside the app): the
  fits of cylinders, cones, tori and circles, the distance of sample
  points from the STL, which now uses every core, and the outlines of
  flat regions. OpenCascade steps that were slowed by how Python read
  their results (meshing a solid for measuring, reading the merge of its
  faces) are now read directly, and meshing runs on several threads.
  On the 27 real parts two at a time: 997 s where version 0.5.8 took
  1,427 s and 0.5.7 1,735 s; Magazine_body_200mm_1 196 s (0.5.8: 240 s),
  arm 100 s (158 s).
- The same faces. Every benchmark part keeps its route, its faces and
  their kinds. The compiled fits reach the answers of the old ones, to a
  few micrometres where the points leave a fit loose and far closer
  elsewhere, so a fitted surface can sit that little differently and
  numbers in the STEP files differ from 0.5.8's. On one part four
  surfaces are now drawn whole up to the STL's straight edges instead
  of ending in exact circles.
- The size from which a second process builds the fallback was
  measured again: below 4,000 triangles it still costs more than it
  saves, because starting the process is what takes the time. It stays
  at 4,000 (--helper-min-triangles on the command line changes it).

NEW IN 0.5.8
- Everything the app writes goes into its own folder: results in Output,
  logs in Logs, settings in settings.json. Only if that folder cannot be
  written to does it use %LOCALAPPDATA%\FlatFace Fusion instead.
- Results are organised: one folder per run named by date, time and
  part, holding <part>.step, <part>.report.json and, for a rebuild,
  Details. No more randomly named folders next to your STLs.
- Batches: several STLs or a folder of them in one go, with a
  summary.csv.
- Performance profiles (Light, Balanced, Maximum, Custom) set how many
  parts run at once, how many processes and threads a part may use, and
  its memory, from what the computer has.
- A rebuild of an STL of 4,000 triangles or more now builds its
  fallback on the STL surface beside the constructed routes instead of
  after them, and the kernel's checks of a whole solid run on several
  threads. On the 27 real parts two at a time: 1,427 s where version
  0.5.7 took 1,735 s; the slowest, Magazine_body_200mm_1, 240 s where it
  took 370 s. A smaller STL gains nothing from a second process and
  runs its routes in turn, as before.
- The results are the same as in version 0.5.7: the same faces and the
  same checks. A solid built on the STL surface now passes through
  OpenCascade's binary format on its way, whichever profile built it, so
  some numbers in its STEP file can differ from 0.5.7's, by a millionth
  of a millionth or less. It is the same under every profile.

NEW IN 0.5.7
- Volume first is no longer offered, and Compare workflows went with it.
  The workflow list holds Direct planar, the quick way to merge flat
  regions, and Rebuild (prototype). Rebuild already double-checks its
  result against the STL: the volume, the area of every recognised
  surface, the distance both ways, and an overlay of the STL and the
  rebuilt solid that counts material missing or extra. The log shows
  each.
- The rebuild engine is that of version 0.5.6 and gives the same
  results.

NEW IN 0.5.6
- A cylinder, cone, torus or sphere that is recognised is drawn as one
  true face even where part of its outline is no exact curve: where it
  runs into a free-form fillet or a ragged patch, or crosses another
  surface in a curve that is not drawn. There it ends on the STL's own
  straight edges, which it shares with whatever lies beyond. Before,
  such a surface was cut down to what could be drawn exactly, and often
  none of it was left.
- Each such edge carries, as its tolerance, how far it lies off the true
  surface. On the real parts here that is a few thousandths of a
  millimetre for most of them and 0.039 mm at most. A CAD program may
  list these edges as repaired when it opens the STEP.
- A stretch of a free-form surface that the search for blends named as a
  torus, cylinder or sphere is drawn whole only where the STL's facets
  lie within a fifth of the deviation of it (0.02 mm by default). Such a
  piece passes through the STL's vertices but can bulge past its facets
  between them.
- Two cylinders that cross share the curve in which they meet, drawn as
  one exact edge of both: a hole drilled into a bore or through the wall
  of a tube, a pin on a shaft, a keyway with round ends.
- No edge lies further off a flat face than a third of the kernel's
  tolerance. SolidCraft listed some edges of version 0.5.5 as repaired
  because of that.
- On the 27 real parts: 29,388 faces where version 0.5.5 gave 48,674,
  with 1,094 true curved faces where it gave 784. 16 parts have fewer
  faces. pikatinirail_lang has 2 more (98 where it had 96), from the
  stricter rule for flat faces above. The part called left magazine rear
  goes from 2,972 faces to 879.
- Two new examples: the boss with a set-screw hole (12 faces, no facets;
  version 0.5.5 gave 1,445) and the channel with a free-form end (141
  faces; version 0.5.5 gave 302).
- Not drawn whole yet: a cone that reaches its own point, and a sphere
  whose outline passes over its pole. These are cut down to what can be
  drawn exactly, as before.
- These faces and edges are valid in the STEP and pass every check here.
  How Fusion 360 and SolidCraft show and edit them has not been tried.

NEW IN 0.5.5
- A cylinder, cone or torus can end where the facets of a piece that
  is not drawn go on. It ends in its true circle there. The facets
  keep their straight edges, and one thin flat face fills the sliver
  between the circle and those edges. The log counts these faces.
- A fillet is drawn as far as it can be. It no longer has to be drawn
  together with everything it runs into, and a blend is cut down to
  the part of it that can be drawn.
- A flat face whose holes touch each other at one point is one face.
- Of the 27 real parts, 16 have fewer faces and none has more: 48,674
  faces in all where version 0.5.4 gave 86,483, with 784 true curved
  faces where it gave 571. The largest part (52,876 triangles) goes
  from 32,118 faces to 2,414 and is built in 3 to 4 minutes on the
  build machine where it took 6 to 7.
- The thin faces are valid in the STEP and pass every check here,
  but they have not been tried in Fusion 360. They are at most
  0.001 mm wide at the corners of the facets and as wide between
  them as the facets stand off the circle.

NEW IN 0.5.4
- A cylinder can end in an ellipse, drawn as one exact edge shared by
  both faces: where a flat face cuts it at a slant (a hole through a
  sloping face, a pin cut off at an angle), and where two fillets of
  one radius meet at a sharp corner in a mitre.
- A block with four filleted top edges comes back as 10 faces: 6
  planes and 4 cylinders. Version 0.5.3 gave 74 faces.
- On real parts the gain is modest. Of the 27, ten have fewer faces
  and none has more: 86,483 faces in all where version 0.5.3 gave
  87,733, with 37 more true cylinders. One part goes from 578 faces
  to 337.
- A mitre is drawn only when both fillets can be drawn. Most fillets
  that are still faceted end on a piece that is not drawn or have a
  ragged border, and an ellipse does not help there.

NEW IN 0.5.3
- Fillets can be true faces on the STL surface, together with the
  blends they run into: a torus where a fillet goes round a hole, the
  foot of a boss or a rounded corner, and a sphere where three
  fillets meet or a half-round channel ends.
- Fillets are found among the triangles earlier versions left
  unnamed. The log says how many triangles were named this way.
- A box with every edge filleted comes back as 26 faces: 6 planes,
  12 cylinders and 8 spheres. Version 0.5.2 gave 1,772 faces.
- On real parts the gain in faces is small so far. The 26 that
  version 0.5.2 completed have 55,595 faces where they had 58,422.
  One of them, a slider with a rounded recess in its end, goes from
  2,944 faces to 164. On the others, most runs of fillets pass
  through a place that cannot be drawn yet, and a run is drawn whole
  or not at all.
- Large parts are faster, with the same results. Slicing and
  recognition repeated a check of the whole mesh for every triangle;
  that is gone. Of the 27 real parts, the two that took about 8
  minutes each now take between 3 and 6, and the largest (52,876
  triangles) completes at the default time limit, in 7 to 8 minutes
  on the build machine.

NEW IN 0.5.2
- On the STL surface a cylinder or cone is one true face wherever
  its outline is made of arcs around its axis and straight lines
  along it, and a large flat face is one face again.
- A narrow chamfer is recognised as a cone, and a hole with
  irregular triangles as a cylinder.

NEW IN 0.5.1
- No part is refused for being hard to rebuild. Unrecognised places
  keep the STL's facets (steps d and e above).
- Three more measurements appear in the log beside the distance check:
  the total surface area, the area of every recognised surface beside
  the area the STL has on it, and an overlay that reports where
  material is missing or extra and how much.

What to expect from the prototype
- "Complete" covers a wide range, so read the face count beside the
  "Direct planar would make" figure in the log. On 27 downloaded real
  parts measured with this version's engine, all 27 were complete at the
  default limits: 8 rebuilt almost entirely with true faces and 19 built
  on the STL surface. Two of those 19 have no facets left. The others
  keep from about 14 to about 3,200 triangles as facets, mostly on free-
  form surfaces (fillets along curved edges and the blends where they
  meet) and on the walls of raised lettering.
- Parts made of extrusions with holes, slots, pockets, countersinks
  and cross-holes rebuild best.
- On the STL surface a recognised cylinder, cone, torus or sphere
  becomes one true face. Its edges are exact where they are arcs about
  its axis, lines along it, ellipses where a flat face cuts a cylinder
  at a slant or two fillets meet in a mitre, or the curve in which
  another cylinder crosses it. Where such an edge ends on facets it is
  closed by a thin flat face. Everywhere else the face ends on the STL's
  own straight edges, each stating its gap. What stays faceted: free-
  form surfaces, a cone that reaches its own point, and a sphere whose
  outline passes over its pole.
- Where a constructed body matches, it is used, even if the solid on
  the STL surface would now have fewer faces: carved places are not
  merged with their neighbours.
- Threads are found, measured and replaced by a plain cylinder. The
  log lists each one with its nearest ISO metric size so you can put
  it back with the Thread tool in CAD. The size is the nearest match,
  not a guarantee of the standard the designer used. In a result that
  keeps the STL surface, threads stay as facets.
- It takes seconds for simple parts and minutes for complex ones. The
  default limits are 150,000 triangles and 600 seconds a part; change
  them under "Rebuild limits". The memory a part may use comes from the
  Performance profile (Balanced: half the computer's memory, at most 8
  GB). If the fallback would not fit in the time left it is skipped and
  the log says how long it needs.
  A part that uses most of the limit on the build machine may need a
  longer one on a slower computer.
- A shape within the deviation of a cylinder is rebuilt as a cylinder.
  A 24-sided prism 20 mm across its corners is within 0.1 mm of a
  cylinder and becomes one. Lower the deviation to keep such facets.
- A face tilted by less than 0.1 degree can be flattened onto its
  neighbour and still pass the distance check. The area lines in the
  log name such a face.
- When the whole part is a stack of extrusions, Details also gets
  sections.dxf, the recovered sketch as lines, arcs and
  circles, and a Fusion 360 script that redraws the sketches and
  extrudes them. Fusion drew four test parts from such scripts
  exactly; compare the body with your STEP all the same. If Fusion
  will not add its folder, create a new script in Fusion and paste
  the file's contents into it.
- Merge smooth facet patches: if the merged solid fails the final
  kernel check, the merge is set aside and the normal result is kept
  (e.g. the test trigger).
- Check the result against your STL before relying on it. No workflow
  in this program recovers sketches, constraints or feature history
  into the STEP itself.

Command line, for the same rebuild without the window:
  Demeshify.exe --rebuild part.stl --units mm --output-dir NEW_FOLDER
      [--step-output part.step] [--max-deviation 0.1] [--analyze]
      [--timeout-seconds 600]
The EXE has no console. Read report.json and validation.txt in the
output folder. Exit code 0 is complete, 3 is partial, 2 is refused.

DIRECT PLANAR

5. Select Direct planar. It merges the STL's flat regions into planar
   STEP faces and keeps curved surfaces as facets. It is quick, and its
   face count is the "Direct planar would make" figure in the rebuild
   log. The accuracy preset, the normal angle, the most a vertex may
   move, and the face and triangle limits are set below the paths.
6. Analyze STL predicts the face count and writes nothing. Build STEP
   checks the solid and saves it in the run's folder with a report
   beside it.
7. In Fusion, open the exported STEP, check that the plate is one solid
   and that its hole is open, then create a sketch on the top face or
   make a small cut in a copy of the design.

The supplied plate has 520 STL triangles and becomes 132 STEP faces.

The GUI runs offline and includes its runtime in this ZIP. The EXE is
unsigned. Keep the source STL and inspect results before relying on them.
In Direct planar, curves remain faceted. No workflow recovers feature
history.
Demeshify is under the MIT License (LICENSE.txt). See DEPENDENCIES.txt,
THIRD_PARTY_NOTICES.txt and SHA256SUMS.txt.
