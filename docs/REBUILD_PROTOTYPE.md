# Rebuild (prototype)

The second workflow in Demeshify turns a mesh into a solid made of true surfaces. Where Direct planar merges coplanar triangles and leaves every curve faceted (as Volume first did, which is no longer offered since v0.5.7), Rebuild recognises the planes, cylinders, cones, spheres and tori the STL lies on and builds the part from them. A hole becomes one cylindrical face you can select, offset or delete in CAD.

It is a prototype. It never publishes a result it has not measured against the STL. Where it cannot prove a true surface it keeps the STL's own facets, in that place or for the whole part, so a closed STL almost always yields a valid solid within the deviation. How much of that solid is true surface varies from part to part; the log gives the face count beside what Direct planar would make.

## Using it

**Desktop app.** Choose **Rebuild (prototype)** under Conversion workflow, pick the mesh (STL, 3MF, OBJ, PLY, AMF, or a faceted STEP or IGES; several, or a folder of them) and its units, and tick the units confirmation. Each run gets a folder of its own under the output folder (`Output` in the app's own folder unless you choose another), named by date, time and part: `2026-12-08 21-04-55 left magazine rear`. A batch gets one folder, `<date time> batch of N`, with a folder per part and `summary.csv`.

- **Analyze STL** lists what was recognised and builds nothing: counts of planes, cylinders, cones, spheres and tori, each thread with its size, and how much of the surface is caps and walls along one direction.
- **Build STEP** builds the solid. If it passes the check below it is saved in the run's folder as `<part>.step` with a companion `<part>.report.json`, and the log names the route that produced it and counts its true faces. If no route passes, nothing is saved there; the best attempt stays in `Details` as `partial.step`.
- **Max deviation from STL** (default 0.1 mm) is both how far a recognised curved surface may sit from the STL's facets and how far the finished solid may sit from the STL.
- **Rebuild limits** holds the triangle limit (150,000) and the time limit per part (600 s).
- **Performance** decides the rest from what the computer has. Light: one process per part, two threads, at most 4 GB. Balanced (the default): the STL-surface route in a second process beside the constructed routes for an STL of 4,000 triangles or more, half the threads, half the memory up to 8 GB. Maximum: all threads, three quarters of the memory, and two parts at once on a computer with 8 cores and 24 GB or more. Custom sets each number. A part comes out the same under every profile, to the last digit of its STEP file.
- **Warm processes.** As soon as STLs are chosen the app starts one worker process for each part it will do at once, and with two processes per part one helper as well, and hands them part after part and run after run, so a part does not wait for a process to start; they stop after 10 minutes unused, or with the window (see v0.5.10 and v0.5.11 below). A part comes out the same on a warm worker as on one started for it. `FLATFACE_WARM_WORKERS=0` starts a worker for every part instead.

**Command line.**

```
python -m flatface.rebuild part.stl --units mm --output-dir NEW_FOLDER [--step-output part.step] [--analyze]
                          [--workers 1|2] [--threads N] [--memory-mib N]
Demeshify.exe --rebuild part.stl --units mm --output-dir NEW_FOLDER [--step-output part.step]
```

Exit code 0 means complete (or analysis finished), 3 partial, 2 refused. The packaged EXE has no console, so read `report.json` and `validation.txt` in the output folder.

**Many files.** In the window, choose several STLs or a folder. From a script, `python scripts/Benchmark-Rebuild.py <files or folders> --output NEW_FOLDER --jobs 2` runs each STL in its own folder and writes `summary.csv`; `--workers` and `--threads` are passed on to each rebuild. Add `--exe path/to/Demeshify.exe` to drive a packaged build, `--warm-helpers` to keep a warm helper for each job as the desktop app does, and `--worker-mode cold` or `warm` to run each file as the desktop app runs a part (on a worker started for it, or on warm workers) and time it on the clock.

## What ends up in the run folder

In the window, the run's folder holds `<part>.step` and `<part>.report.json` when the result is complete, and everything below in `Details`. From the command line, everything below is in the folder given with `--output-dir`.

| File | When | What it is |
|---|---|---|
| `report.json`, `validation.txt` | always | Every measurement, stage timing and warning; the text file is the readable summary |
| `result.step` | complete | The checked solid. The desktop app and `--step-output` publish a copy of exactly these bytes |
| `partial.step` | partial | The closest solid that could be built. Not published. Open it knowing the reported deviation |
| `sections-only.step` | sections alone did not match | The body from cross-sections before any carving, kept in case a later stage is stopped |
| `sections.dxf` | the result came from sections | One layer per slab: closed polylines with true arcs, and circles |
| `Rebuild_<name>/Rebuild_<name>.py` | complete, and the part is purely a stack of extrusions | Fusion 360 script that redraws each section as a sketch and extrudes it. Run in Fusion for four test parts, where every body matched its STEP to 0.003 mm³ |
| `constructed-attempt.step` | the result is on the STL surface and carving had produced a body | The closest carved body, for inspection; it did not match |
| `worker.log` | always | Kernel messages and any traceback, the helper's included |

## How it works

1. **Read.** Identical coordinates are welded and collapsed triangles dropped. The mesh must be closed and consistently wound, because the volume is used later to decide what is material.
2. **Threads first** (`rebuild_threads.py`). A modelled thread is thousands of triangles on a few screw surfaces. One fit over a curved patch gives the axis and pitch of the screw motion that leaves it unchanged. A patch counts as a thread only if it winds at least 1.5 turns, fits a screw clearly better than a plain rotation, and has a depth that is a sensible fraction of its pitch. Each thread is replaced by a plain cylinder at its crest (the bore of a tapped hole, the shank of a stud) and reported with pitch, hand, diameters, length and nearest ISO metric name.
3. **Surfaces** (`rebuild_recognise.py`). STL vertices from a CAD export lie on the designer's surfaces; only the flat facets between them are approximate. So a surface is accepted on vertex evidence (about 0.0002 mm) and its facets may then sit up to the deviation away. Flats are grown first, cylinders are seeded from ruled strips and refined by least squares, then cones, spheres and tori are fitted to what is left.
4. **Sections** (`rebuild_sections.py`). Most parts are stacks of extrusions. The direction most of the surface is square or parallel to is found, the part is cut into slabs at each cap level, each slab is sliced once, and runs of the slice on one plane become lines and runs on one cylinder become arcs or circles. Each section is extruded through its slab and the slabs are fused.
5. **Local carving** (`rebuild_repair.py`). Where the section body and the STL disagree (a countersink, a cross-hole, a chamfer) the difference is boxed. Inside each box a block of stock is cut by the recognised surfaces found there, which splits it into cells, and the STL's volume decides cell by cell what is material. The box's contents are swapped for the kept cells.
6. **Whole-part carving.** If the result still does not match and the part has at most 60 surfaces and no threads, the whole padded bounding block is cut by all of them at once and sorted the same way.
7. **On the STL surface** (`rebuild_patches.py`, `rebuild_blends.py`). When no constructed body matches, the STL's own surface is kept and groups of triangles are replaced by single faces wherever a surface is proven. Every flat region becomes one planar face. The fillets and other blends that recognition leaves unnamed are named first. A cylinder, cone, torus or sphere patch then becomes one true face when its outline can be drawn exactly: circles about its axis, straight lines along a cylinder or cone, arcs round the tube of a torus or over a sphere, ellipses where a plane cuts a cylinder at a slant, and the curve in which two cylinders cross. A cylinder, cone or torus may also end in its true circle where the facets of something that is not drawn go on; a thin flat face then closes it. Everything else stays as the STL's triangles. The solid is put together directly from vertices and edges that the faces share, so it is closed whenever the mesh is and nothing is sewn. The details are under "The solid on the STL surface" below.
   With two processes allowed (the Balanced and Maximum profiles, `--workers 2`) and an STL of 4,000 triangles or more, this step does not wait for steps 4 to 6: a helper process (`rebuild_helper.py`) starts it as soon as the surfaces are recognised, and the worker uses its solid only if no constructed body matched, stopping it otherwise. A smaller STL gains nothing from it: on the benchmark files a helper cost about a second there and saved less. In a run of the desktop app the helper is a warm one, kept for the slot from part to part (`helper_pool.py`); a solid that is not needed stops at its next check (`stopping.py`) and the helper waits for the next part. The solid reaches the worker in OpenCascade's exact binary format; a solid built in the worker takes the same way, because reading that format normalises directions again in their last digit, so the result does not depend on the profile.
8. **Splice** (`rebuild_repair.py`). If a constructed body matched everywhere except in a few places, those places are boxed, cut out of the body, and replaced by the same boxes cut from the solid of step 7. True faces survive wherever the construction was right. Of this result and the one from step 7, the one with fewer faces is used. The splice is left out when the time limit would not leave room for it and for the final check.
9. **Referee** (`rebuild_kernel.py`, `rebuild.py`). The chosen solid is written as STEP, opened again, and that reopened solid is the one measured: it must be a valid closed solid with the same volume and bounds, and every sample point on it and on the STL must be within the deviation of the other surface. Thread flanks are left out of this comparison because they are replaced on purpose; instead the plain cylinder standing in for each thread is sampled and must be present in the solid.

The cutting step is the "displacement" idea this project started from, turned around: cutting stock with the STL itself only hands back the STL's triangles, so the stock is cut with simple surfaces instead and the STL is used only to decide which pieces to keep.

## The solid on the STL surface

This is step 7 above. Flat regions, cylinders and cones are drawn this way since v0.5.2-preview. Tori, spheres and the naming of blends came with v0.5.3-preview, ellipses with v0.5.4-preview, ends on facets with v0.5.5-preview, the curves in which cylinders cross and surfaces drawn whole with v0.5.6-preview.

**What becomes a true face**

| Surface | Becomes one face when | Examples |
|---|---|---|
| Flat region | always | every planar face, however many triangles and holes it has, also where two of its holes touch at one point |
| Cylinder patch | every piece of its outline is an arc square to the axis, a line along the axis, a piece of an ellipse, or a piece of the curve in which another cylinder crosses it. An arc must lie on a flat face square to the axis, be shared with a cone, torus or sphere about the same axis, be the round side of a torus or sphere that the cylinder runs into, or be an end on facets (see below). An ellipse is where a flat face cuts the cylinder at a slant, or where a cylinder of the same radius meets it in a mitre. A crossing curve is shared with a cylinder about another axis that is drawn too (see below). The outline may go round a hole in the face | holes, bosses, pins, counterbores; a hole drilled into a bore, a pin on a shaft, a keyway with round ends; rounded corners, slot ends, half-round channels; a hole cut open by an edge; a hole through a sloping face or across a chamfer; a fillet between two flat faces, ending on flat faces, tori, corner spheres or mitres, or running on into a piece that stays faceted |
| Cone patch | it runs between two circles, each on a flat face square to the axis, shared with a cylinder, cone or torus about the same axis, or an end on facets; its sides, if it has any, are straight lines up the cone | countersinks, chamfers on holes and bosses, tapered pins |
| Torus patch | its outline is circles about its axis and arcs round its tube. A circle must lie on a flat face square to the axis, be shared with a cylinder or cone about the same axis, or be an end on facets. An arc round the tube must lie on a flat face that holds the axis, be the end of a fillet, or be an end on facets | the fillet round the mouth of a hole, at the foot of a boss, round a rounded corner of a pocket or a plate |
| Sphere patch | the same, about the axis of a cylinder, cone or torus that runs into it and passes through its centre. Where two arcs meet on that axis the face has a pole | the corner where three fillets meet; the ball end of a half-round channel |
| Anything else | never: it stays as the STL's triangles | free-form blends, fillets along spline edges, lettering, threads |

The table says when every edge of the face is exact. Where part of a recognised patch's outline is none of these, the patch is one face all the same, and that part ends on the STL's own straight edges (see "A surface is drawn whole" below).

**Blends are named first** (`rebuild_blends.py`). Recognition names a patch only when the whole patch is one surface. A run of fillets is not: joined by gentle creases, a straight fillet, the torus it runs into and the sphere in the corner form one patch, and all of it stays unnamed. So before anything is drawn, the triangles recognition left unnamed are searched again, piece by piece:

- **From a strip.** The longest edge of a strip of a cylinder is a ruling, and strips with the same ruling lie on one cylinder. Where a wall is cut into a zigzag of thin triangles the diagonal is the longer edge, so the second longest is tried too.
- **A slice of a torus passes for a cylinder.** The slice beside it gives it away: its rulings point another way, and both sets of rulings are chords of circles about one axis. That axis is tried first.
- **From an axis that is known.** A blend shares its axis with what it runs round. Turned about the axis of a cylinder, cone or torus beside it, the outline of a group of unnamed triangles is a straight line (a cylinder or cone) or a circle (a torus, or a sphere when the circle's centre is on the axis), which is found without a search.
- **Guards.** A surface must pass through the vertices to 0.0005 mm, take at least 8 triangles, and, unless it came from strips, reach at least 20 degrees round its axis: the end of a fillet and the first slice of the torus beside it fit a torus of enormous radius. Once a surface is settled it also takes the rows at its rim that lie within 0.003 mm of it, and pieces that turn out to be one surface are joined. A few strips of a torus that recognition had named as a small cylinder go back to the torus.

**Blends share a radius and their corners.** A fillet and the torus or sphere it runs into stand on different axes, and the arc where they meet belongs to both. It is exact only if both have the same radius there, so the blends of one run are given one radius: the radius in the middle, counted by triangles. The torus or sphere is fitted first, touching exactly the flat faces and cylinders it as good as touches, and puts the corners of that arc where they belong. The fillet is fitted afterwards from its own walls and must then pass through those corners to the kernel's tolerance; if it does not, both stay faceted. A torus with no cylinder on its own axis used to stand where its triangles put it, and the long fillets that ended on it then missed its corners by a few ten-millionths of a millimetre, which left them faceted. Such a torus now takes its place from those fillets: its sides are square to their axes, the middle of its tube runs into those axes, two fillets that run the same way (the long sides of a slot) settle how wide its ring is, and its corners lie on the fillets' own sides. A sphere is drawn about the axis of one of the fillets that run into it, chosen by a fixed order of directions so that no choice waits on another. Where the mesh has no vertex at a sphere's pole, one is made there.

**A cylinder may end in an ellipse.** A plane that is neither square to a cylinder's axis nor along it cuts the cylinder in an ellipse, and that ellipse is exact for both faces, so it is drawn as the edge they share. Two cases are found:

- **A slanted flat face:** a hole through a sloping face, a pin cut off at an angle, a rounded corner under a sloping top, a hole that crosses the edge of a chamfer. Where two such faces meet on the cylinder, as on a pin with a roof, the corner is put where the line in which their planes meet goes through the cylinder.
- **A mitre:** two fillets of one radius that meet at a sharp corner. Their surfaces cross in an ellipse that lies in the plane halving the angle between their axes. Both fillets get the one radius of their run and are fitted exactly tangent to their walls; their axes then cross exactly, and each takes the mitre plane from the other's exact axis. The fillet fitted first works out the other's axis ahead of time, and the second must then arrive at the same corners.

In a cylinder's own coordinates an arc and a ruling are straight lines; an ellipse is not. Its curve on the cylinder is a spline through the ellipse, closer to it than a hundredth of the kernel's tolerance, so the edge still needs no tolerance of its own, and a STEP file written from the solid opens again at the kernel's default tolerance. A cylinder whose slanted end cannot be drawn exactly is tried once more as before: without it, trimmed to its clear strips or left faceted. And if the solid cannot be built with blends, it is built without blends and without ellipses.

**Two cylinders that cross share the curve in which they meet.** A hole drilled into a bore meets it in a curve that is no circle and no ellipse and lies in no plane. It lies on both faces all the same, so it is drawn as the edge they share:

- **When.** A stretch of a cylinder's outline that borders a cylinder about another axis is taken as their crossing when every vertex of it lies on both within 0.005 mm and the two surfaces cross at a clear angle all along it: the sine of the angle between them is at least 0.15, which is about 9 degrees. That leaves out cylinders that only touch, as a fillet touches the cylinder it runs out on, and two cylinders of one radius whose axes meet, which touch at two points of their crossing.
- **The curve.** Each cylinder is fitted on its own, from its ends and walls, as before; the crossing moves neither. Exact points of the curve are then found a short step apart (0.033 mm times the smaller radius to the power 3/4: about 0.06 mm on a hole 4 mm across), each brought onto both cylinders by Newton's method. The edge is a spline through those points, and its direction at each end is the direction in which the two surfaces cross there. Its drawing on each cylinder is a spline through the same points at the same parameters. The step is halved until the edge stays within 0.00000002 mm of both cylinders, a fifth of the kernel's tolerance, so the edge needs no tolerance of its own, and a STEP file written from the solid opens again at the kernel's default tolerance.
- **Corners.** Where such a curve ends, as at the round end of a keyway or where a rounded corner runs up into a channel, the corner is put where a straight side of one cylinder goes through the other, or where the end circle of one meets the other. Both cylinders must arrive at the same point.
- **A closed curve is an end for one cylinder and a hole for the other.** A hole that enters a bore between its ends meets it in a closed curve. For the hole that curve goes round its axis, as a circle would, and is its end. For the bore it goes round nothing: it is a hole in the bore's face, which stays one face with the curve as an inner boundary. A hole's outline may also be made of lines and arcs, as round a square window in the wall of a tube, or of crossing curves, lines and arcs together, as where a slot with rounded corners is cut into the floor of a round channel. The seam of a full cylinder is put where no hole lies.
- **Drawn whole if it does not work.** If one of the two cylinders is not drawn exactly there, or a corner does not come out the same from both, the stretch is drawn on the STL's own straight edges instead, by both (see the next paragraph).

**A surface is drawn whole.** A recognised cylinder, cone, torus or sphere becomes one face even where part of its outline is no exact curve: where it runs into a free-form fillet or a ragged patch, where it crosses a surface in a curve that is not drawn, where an end lies on a flat face that leans a hair or has no room for a thin face. There it ends on the STL's own straight edges: the edges of the facets or the flat face beyond, or of the curved face beyond, which then draws its side of that stretch on the same edges. Such an edge has its straight line in space, which the facet or the flat face holds exactly, and a curve on the true surface: the points of that surface nearest to the line. How far apart the two lie at most becomes the edge's tolerance, and every vertex carries the largest such gap beside it and its own distance from the surface. That is the STL's own chord error there, a few thousandths of a millimetre on the parts tried. A STEP file holds no tolerances: a program that opens it measures the gaps from the geometry, and may list such edges as repaired.

- **Exact where it can be.** The rest of the outline is drawn as before: circles, lines, ellipses and crossing curves stay exact, and a corner where an exact stretch meets one on straight edges is put on the exact one.
- **Not for free-form pieces.** The search for blends names a fillet along a curved edge piece by piece, as tori, cylinders or spheres that each pass through the STL's vertices. Between the vertices such a piece can bulge well past the facets: 0.085 mm on a turned body with a free-form profile, where the facets lie within 0.015 mm of the true surface. A patch the search named is therefore drawn whole only where the STL's facets lie within a fifth of the deviation (0.02 mm by default) of its surface. What recognition found across a whole patch is drawn whole however coarse its facets: there the surface is the designer's and the facets are the STL's chords of it.
- **Not where the kernel would call an edge too short.** The kernel's check calls an edge too short when the tolerances of its two ends cover it. A vertex may therefore state a gap of at most a quarter of the shortest edge or gap beside it; where it would state more, the surface gives up its triangles at that vertex, and the rest is still drawn whole.
- **A full round face** whose outline has such a stretch meets its seam at a vertex of that stretch. Where both of its outlines are such stretches and have no vertex at one angle, the seam runs from a vertex of one to a vertex of the other, at a slant across the surface: the line between the two in the surface's own coordinates, and in space a spline through points of the surface along it, within 0.00000002 mm of the surface.
- **Where the solid meets itself.** A surface drawn whole passes through the STL's vertices but can bulge past its facets between them, into something close by. The builder's own self-intersection check finds that, and the vertices there are then left where the STL has them. If the surface ends on facets, it first gives up that end, as the thin face that closes it can be what meets something; otherwise, and always in the last of the check's three rounds, it is drawn as before (see the next point). Easing its ellipses or cutting it back at that place was tried as well: it only moved the place where the surface met something, until the check ran out of rounds on a real part.
- **As before where it cannot be done.** A surface that cannot be drawn whole (a cone that reaches its own point, a sphere whose outline passes over its pole) is tried with all of its outline on straight edges, and if that fails too it is cut down to what can be drawn exactly, as v0.5.5-preview did. If the solid cannot be built with surfaces drawn whole at all, it is the solid built with every surface cut down like that (`tier` ends in "cut to what can be drawn exactly").

**A cylinder or cone takes in the triangles that lie on it.** Recognition counts a triangle to a surface when all its corners are on it to within a few ten-thousandths of a millimetre. Where two patterns of triangles meet on one surface, a row of odd triangles can miss that by a hair. It then lies across an otherwise whole face as a row of facets, and the face cannot be outlined. So before anything is outlined, a triangle beside a cylinder or cone patch that nothing holds goes to the patch when its three corners are within 0.002 mm of the surface, it faces the way the patch does and it stays within the deviation. A smaller patch of the same kind beside it goes to it whole when all of it lies on the surface like that. Larger patches choose first, and flat regions of more than two triangles are not taken from. The area check counts what was taken in to the surface that took it.

**A cylinder, cone or torus may end on facets.** A fillet that runs on into a piece that cannot be drawn used to stay faceted: its true end circle and the straight edges of the facets beyond it do not meet, and no curve lies on both. Now the surface ends in its true circle all the same. The facets keep their straight edges; their vertices along the end are put 0.001 mm inside the circle (less where there is little room, never less than 0.0001 mm); and one thin flat face in the plane of the circle fills the sliver between the circle and those edges. The circle gets a corner beside each of those vertices, so that whatever turns the solid into triangles, to measure it or to show it, can follow the circle without crossing the facets' edges. On a torus the same is done along the round of its tube, in a plane that holds the axis.

- **One piece no longer takes a run of blends with it.** Each fillet, cone and torus is drawn up to the piece that cannot be drawn, and only that piece stays faceted.
- **Not where the thin face has no room.** Where the surface comes up level with the plane of its end, as a rounded rim does with the face round it, the vertices put aside would still lie on the rim. And where a facet beyond the end lies in that plane on the far side of the circle, the thin face would lie on top of it. There the surface gives up the triangles along that end and ends one row further in.
- **A strip counts as facets.** Two triangles in one plane beyond a single edge of an end are a strip of something faceted that goes on from there, not a face that cuts the surface.
- **Flat faces give way.** A flat face with a corner at one of the vertices put aside gives up its triangles there, and a wall that does not lie exactly along the side of such a cylinder gives way instead of the cylinder.
- **As before if it does not work.** A surface whose end on facets cannot be built, or that the kernel's check rejects, is tried again without that end, and after that without its ellipses.

**A flat face whose holes touch is one face.** Two rims side by side can have one point of the face round them in common. The outline of that face touches itself there, and the strict grouping of flat regions gives such a region up, so every triangle of it stayed a facet. It is now one flat face with two holes that share a vertex. An arc is not drawn through such a vertex: the two arcs would touch with no corner between them, so each surface gives up the strips that run into it.

**A cylinder, cone or torus may be cut down to what can be drawn.** Single triangles that stick out of a patch's outline across the grain are taken off it until none is left. Where the rows of triangles on a surface do not line up, as at the thin first row of a rounded rim, a whole row comes off like this and the outline then follows the next row. After that, once, the strips that run into a part of the outline that cannot be drawn are given up, and the strips that are clear of it go on as patches of their own; their cut sides end on facets. And a patch with a corner that cannot be put where its surfaces meet (a corner may move by 0.005 mm at most) is first tried again without its ends on facets and its ellipses, as before; if that fails too, it gives up the triangles at that corner, and what is left goes on as patches of its own that end on facets there. That is done at most four times for one patch and its pieces, and only while at least half of the patch is left. (Built without ends on facets, a cylinder or cone is trimmed up to four times, a torus is not cut down and nothing is cut back at a corner, as in v0.5.4-preview.)

**Everything else is exact to the kernel's own tolerance.** Apart from the edges that state a gap where a surface is drawn whole, a solid whose edges miss its faces by even a few millionths of a millimetre is fragile: the kernel's own check then finds neighbouring edges cutting the face beside a corner, and a STEP file does not carry tolerances to the program that opens it. So no other edge or vertex is given a tolerance larger than the kernel's default, and no vertex lies further off a flat face of its own than a third of it (0.00000003 mm), which is what SolidCraft holds an edge to:

- Planes that are parallel or square to one another within rounding (0.0001 radian, and never moving a face's own vertices by more than 0.0002 mm) are made exactly so, larger faces first. Parallel planes within 0.00001 mm of one another become one plane. This is what lets a cylinder stand square on both its ends and lie exactly along its walls.
- Each vertex on an outline is moved onto the planes that meet there, by at most 0.002 mm and never more than a tenth of the smallest edge or gap beside it.
- A cylinder is fitted with its axis square to its end faces, or, when it has none, along the walls beside it. It is made exactly tangent to the walls it touches, and made to pass through any line it shares with another cylinder. Its corners are then put where those surfaces meet, moving a vertex by at most 0.005 mm.
- Four or more planes rarely meet in one rounded point. The vertex is put on the three largest faces; if the others then miss it by more than the kernel's own tolerance (0.0000001 mm), a point that shares the misfit among all of them is tried. Where even that is not within the tolerance, the smallest of those faces gives up the triangles at that vertex and stays whole otherwise. (v0.5.1-preview dropped every flat face at such a vertex entirely, which left the largest faces of some parts as triangles.)
- A cone is fitted from its lowest and its highest circle. Pieces of one cone that other surfaces separate are fitted together, and the circles between must lie on that cone.
- A torus is fitted about the axis of the surfaces it shares circles with. Where it as good as touches a flat end or a cylinder, it is made to touch it exactly, and every circle it shares is put on its tube.
- A curved patch whose outline cannot be met exactly stays faceted, and the report counts the reasons under `stages.on_mesh.curved_patches_left_faceted`.

**It is checked before it is handed on.** The finished solid goes through the kernel's validity check and the same self-intersection check the final referee applies to the reopened STEP. A face the kernel rejects, or a place where the surface would meet itself, is given back to the STL and the solid is built again. If the solid cannot be built with ends on facets at all, it is built without them, as v0.5.4-preview built it; after that without blends and ellipses, then from flat faces only, and from triangles only. The report's `tier` says which was used.

## What is measured

The distance check decides whether a result is complete: every sample point of the reopened solid and of the STL must be within the deviation of the other surface. Three more measurements are made on the same reopened solid and written to the report and the log:

| Judge | What it answers | How | What it catches that the others miss |
|---|---|---|---|
| Surface area, total | Does the whole area match? | Rebuilt area beside the STL's, after allowing for what smoothing facets adds and for threads being replaced | Thin features: a missing rib or engraved letter barely changes volume |
| Surface area, per surface | Does each recognised plane, cylinder, cone, sphere and torus carry the area the STL has on it? | Exact face areas, no sampling. Allowance: the surface's perimeter times the deviation | Which face is wrong, by name. Errors on different faces cannot cancel. Faces lying on no recognised surface are counted too |
| Volume overlay | Where is material missing, where is there extra, and how much? | Both bodies rasterised in place onto one grid of sample points; points inside only one are grouped and measured | The direction of each difference. A missing boss and an extra pocket no longer cancel as they do in the net volume change |

A constructed result that is within the deviation but whose areas disagree is still published, with a warning that names the surface. A solid face that the kernel cannot triangulate cannot be measured, so a result with such a face does not count as complete.

## What changed in v0.5.16-preview

- **v0.5.15's second change is withdrawn.** Keeping coaxial runs exact up to a partly-loose corner (all but their edge
  at that corner) made two edits of the Fusion test pack fail on the left magazine rear, which pass in v0.5.14 and
  again here: press-pulling its blue face ("the operation could not create a valid result") and offsetting the channel
  ("an existing fillet or chamfer could not be deleted"). Its faces were the same; only those edges had changed. Found
  by the session that runs the pack, the morning v0.5.15 came out.
- **The narrow bands of v0.5.15 stay cones.** This version is v0.5.14 with that change alone: on the arm among the
  benchmark parts, edges that state a gap 206 -> 48 and deviation 0.0122 -> 0.0034 mm, and Fusion offsets its side
  face (edit B); every other benchmark part and fixture gives the same STEP file as v0.5.14.

## What changed in v0.5.15-preview

Again only the STL-surface route changed; parts built from sections or by carving, and the fixtures, give the same
STEP files as before.

- **A narrow band between two circles is a cone.** The blend search names what recognition left: where a band has no
  vertex but on its two edges, as the corner piece of a chamfer chain does, many tori pass through both circles, and
  the search, which judges the axis of so narrow a band poorly, could find one of them instead of the cone the band's
  flat triangles say. A named torus whose vertices all lie on two circles about its axis is now the cone through them
  (`rebuild_blends._bands_as_cones`); it stands on the axis of the surfaces beside it and is drawn with them.
- **Partly loose takes less beside surfaces on the same axis too.** Where a corner has every run there on straight
  edges, a run between two surfaces about one axis keeps all but its edge at that corner exact, cut alike on both sides
  (the edges are collected for all patches before their outlines are drawn).
- **Measured** on the 55 benchmark files from the source tree: all 55 complete; the 28 fixtures and 20 of the 27 real
  parts give the same STEP files as v0.5.14. Over the 19 parts built on the STL surface: 5,117 edges that state a gap
  instead of 5,445 (v0.5.12: 8,624), 17,705 triangles left instead of 17,704 (Left magazine gives one up at a corner
  where it has 62 gap edges fewer). arm: gap edges 206 -> 48, largest gap 0.0122 -> 0.0024 mm, deviation 0.0122 ->
  0.0034 mm; left magazine rear 275 -> 232 gap edges, trigger 454 -> 433, Left magazine 490 -> 428.
- **In Fusion** (run by the session that started this work, release/fusion-test-pack/arm-compare/ARM_CHECK.md, section
  "0.5.15-dev"): arm's side face now takes Offset Face (edit B), which failed in every earlier version.

## What changed in v0.5.14-preview

Again only the STL-surface route changed; parts built from sections or by carving, and the fixtures, give the same
STEP files as v0.5.12 and v0.5.13.

- **What a curved surface shares with a flat face stays exact piece by piece.** A curved patch's outline is cut at
  its corners into runs, so a stretch it shares with one flat face can come out as several pieces: an arc, and one
  edge at a corner that lies neither on the arc nor along the surface. When one piece could not be drawn exactly, the
  whole stretch went onto the STL's straight edges, because the flat face takes the edges of what it shares by the
  whole stretch and found nothing for pieces. Then the flat faces beside such patches missed corners and gave up
  triangles, and patches were cut down to facets. Now each piece is drawn as it can be, exact or on straight edges,
  and the flat face takes their edges in order (`shared` runs in `_outline`, joined in `_assemble`).
- **Partly loose takes less.** Where a corner's runs go onto straight edges, a run with a flat face beyond keeps all
  but its own edge at that corner exact (TRIM_MESHED).
- **Measured** on the 55 benchmark files from the source tree: all 55 complete; the 28 fixtures and 14 of the 27 real
  parts give the same STEP files as v0.5.13. Over the 19 parts built on the STL surface: 5,445 edges that state a gap
  instead of 6,677, 17,704 triangles left instead of 18,624 (v0.5.12: 8,624 and 20,279). arm: 95 faces instead of
  1,055 (14 triangles instead of 926, 206 gap edges instead of 1,170); left magazine rear 275 gap edges instead of 318,
  trigger 454 instead of 531, Left magazine 490 instead of 533. No part has more triangles or gap edges than in
  v0.5.13, and deviations are unchanged.
- **In Fusion** (run by the session that started this work, release/fusion-test-pack/arm-compare/ARM_CHECK.md): arm
  keeps every verdict of v0.5.13, and extruding its side face now adds 16 faces instead of 348, the outline being exact.

## What changed in v0.5.13-preview

Only the STL-surface route (step 4) changed; the routes built from sections or by carving, and every fixture, give the
same STEP files as v0.5.12. The work is logged step by step, with the measurements behind each change, in
[WORKLOG-corner-solver.md](WORKLOG-corner-solver.md).

- **Corners where surfaces of different axes meet.** Coaxial surfaces are fitted together as a stack, and each stack
  put a corner it shares with another stack at its own exact point. Where the two points differed, or lay too far
  from the STL's vertex, the patch was drawn whole on the STL's straight edges, every edge of it stating its gap. Now
  each stack also says along which curve it could put the corner (a line along a cylinder, a circle round its axis),
  and where two such curves meet within the fit's limits (RIM_FIT_MM, 0.005 mm, or a tenth of the feature beside it)
  both put the corner there (`_meet`). A corner on such a curve with a flat face across goes where the curve passes
  through that face's plane.
- **Partly loose.** A patch whose corner still cannot be met keeps its exact edges everywhere else: first only the run
  with fewer STL edges at that corner follows the straight edges (the corner then lies on the other run's exact
  curve), then every run there, at up to MAX_MESHED (8) corners; only after that is it drawn whole on straight edges
  as before.
- **Rolling-ball fillets as one face.** A fillet between two crossing cylinders, such as round the end of a slot cut
  into a curved channel, was a chain of tori, tilted cylinders and facets. It is now recognised as the pipe of its
  radius about the curve where the two cylinders, each offset by that radius, cross (`flatface/rebuild_pipes.py`), and
  drawn as one rational B-spline face: across, an exact circular arc in two quadratic spans; along, a cubic through
  cross-sections set closer until it is within 2e-8 mm of the true pipe. The two cylinders draw the curves where the
  ball touches them as exact edges, and a straight fillet of the same radius that continues the pipe meets it in one
  exact arc, its end circle. If any such fillet of a part cannot be drawn so, the part is built as before.
- **Spindle tori.** A corner blend whose tube is a little wider than its ring (a fillet turning round a corner a little
  tighter than its own radius) was refused and left as triangles. It is drawn now when its ring is at least 0.9 of its
  tube and its patch lies on the torus's outer part, a quarter of a tube radius or more from the axis and at least 10
  degrees round the tube from where the surface crosses itself. STEP has no torus of that shape, so the file carries
  it as a surface of revolution of a circle; Fusion reads it as one face. (A fatter one, on Magazine_body, strayed
  0.12 mm from the STL; those stay triangles.)
- **Ends on one facet edge.** An end on facets that would close a sliver bulging less than 0.1 micrometre past a single
  facet edge ends on that edge instead; where the kernel refuses that, the end is closed with a thin face as before.
- **Small flat faces kept whole.** A chamfer strip of two or three triangles that meets its flat neighbours at a crease
  of 20 degrees or more, beside a corner that a curved patch put off its plane, gave up those triangles. The patch now
  draws its runs at that corner on straight edges instead. It gives that back, and the flat face gives up its triangles
  as before, when the patch would otherwise have to be eased any further, or where the self-check finds the surface
  meeting itself beside it.
- **Measured** on the 55 benchmark files from the source tree (the packaged runs are in the verification record): all
  55 complete, as with v0.5.12. The 28 fixtures and the 8 real parts built from sections or by carving give
  byte-identical STEP files. Over the 19 parts built on the STL surface: 26,946 faces instead of 28,754, 6,677 edges
  that state a gap instead of 8,624, 18,624 triangles left instead of 20,279, 436 surfaces drawn whole on straight
  edges instead of 468. The left magazine rear has 501 faces instead of 879 (gap edges 318 instead of 713, triangles
  258 instead of 569); Left magazine 1,538 instead of 1,909; Right magazine rear 696 instead of 940.
- **Where it is a trade.** Partly loose keeps exact edges where a whole patch used to be drawn on straight edges, but
  the corner then lies on an exact curve that a small flat face beside it may miss, and that face gives up the
  triangles there: Magazine_body and Magazine_body_200mm_1 have 33 and 32 triangles more (and 108 and 94 gap edges
  fewer), Hebel 3 more (13 fewer). trigger and slide block have 40 and 11 gap edges more (207 and 352 triangles
  fewer). Deviations stay within their limits; trigger's goes from 0.0097 to 0.0136 mm, where its two corner blends
  are true surfaces now instead of facets.
- **Slower.** Parts built on the STL surface take longer: each corner met, each corner drawn on straight edges and
  each small flat face kept costs the part another plan of all its patches (Right magazine: 37 plans instead of 20).
  The search for rolling-ball fillets runs its Newton steps for all points at once (10 to 20 times faster than a first
  version). Times of the packaged build are in the verification record.
- **In Fusion** (the test pack in `release/fusion-test-pack`, run through Fusion's API on this work's builds; see
  `corner-solver-v12/` and `native-reference/NATIVE_PARITY.md` there): the left magazine rear's channel now takes
  Offset Face (edit C, which failed in every earlier version); extrude, press-pull and fillet still work. Deleting the
  channel or the fillet at its end works when the faces that run into them are deleted with them, which is how
  Fusion's own fillets behave: in a model Fusion built itself, a fillet that others run into does not delete alone
  either. The compressed slider takes all six edits with 26 faces instead of 37, with the same volume changes as
  v0.5.12.

## What changed in v0.5.12-preview

- **The same STL gives the same STEP file every time.** Local carving (step 5) cuts a block of stock with the surfaces found in a box. It gathered them in a set of labels such as `('plane', 3)`, and a set of strings, or of tuples holding strings, comes out in an order that follows Python's string hashing, which is seeded afresh in every process. So the stock was cut in another order in every run, and OpenCascade's booleans gave cells that differed in their last digits: the cross-drilled fixture came out different from run to run, by up to 4.2e-08 mm, since v0.5.6, and so did the carved bodies kept for inspection beside parts built on the STL surface, and a repair box of Right magazine rear's unused route. The labels are now sorted (`rebuild_repair._tools_in_box`). Rebuilding seven parts that carve, splice or keep a carved attempt in processes with two different hash seeds gave the same result, sections-only and constructed-attempt STEP files and the same reports but for times; before the change two seeds gave cross-drilled two different results (`tests/test_rebuild.py` holds that case).
- **Checked on all 55 benchmark files**, with the packaged EXE as the desktop app runs a part: on workers started for each part and on warm workers every STEP file the parts wrote is byte-identical, the 55 results, the 24 sections-only bodies and the 5 carved attempts alike, and two runs of cross-drilled and of pikatinirail on fresh workers give the same files, where v0.5.10's did not. Against v0.5.11 every part keeps its status, route, faces and kinds, and 54 STEP files are byte-identical; cross-drilled now has the result of the fixed order. All 55 are the same as v0.5.9's but for the names of their products. The times are v0.5.10's.
- What is still written differently each time: the time in a STEP file's header, the dates and random GUIDs of a section DXF and the order of two objects in it (the DXF library's own string hashing), and the times and memory in the report.
- **Where the time goes now** (warm workers, real parts two at a time). The final writing and checking of the result takes 142 s of the 908 s added up (16%), most of it on the largest parts: Magazine_body_200mm_1 23.6 s, Magazine_body 23.3 s, arm 17.0 s. Magazine_body_200mm_1 is held up by its sections route, 149 s (mostly OpenCascade merging faces, twice), while its STL-surface route takes 112 s beside it; most other parts built on the STL surface wait for that route (Left and Right magazine about 31 s of their 49 s). Timed in one process, Left magazine (47.8 s) spends 28.1 s building the STL-surface solid, and in it the planner and the assembly run 15 times each: after every patch the kernel rejects, and after every place where the surface met itself, the whole solid is planned (`_plan`, 11.8 s in all; `_fit_stack` 6.8 s, `_outline` 2.6 s, `_place` 1.6 s) and assembled (`_assemble`, 9.0 s) again; naming blends takes 2.7 s, recognition 4.5 s. A profile finds no single Python call that stands out (395,000 vector norms, 762,000 NumPy reductions). The larger gain is in the rounds: planning again only the patches a round changed, which needs care because patches meet one another (crossing curves, ends on facets), before compiling `_fit_stack`.

## What changed in v0.5.11-preview

- **Warm from the start.** v0.5.10 started a run's warm workers when Analyze or Build was pressed, so a single part, and the first part of each slot of a batch, still waited for a worker to load the engine. The app now starts them as soon as STLs are chosen (Browse STL…, STL Folder…, and again when the workflow or the profile changes while STLs are chosen), and keeps them from one run to the next, so a part chosen a few seconds before Build starts at once. They are kept while the profile's thread count stays the same (the compiled kernels take theirs once per process), and a run that does more parts at once adds to them (`grow` in `worker_pool.py` and `helper_pool.py`). A cancelled run leaves its slots without a process; they are started again as soon as the run is over. A profile with one process per part (Light) keeps no helpers. Warm workers and helpers left unused for 10 minutes are stopped, and all of them close with the window.
- **Measured.** Through the real window (from the source tree on the build machine, Balanced profile), each of the seven example STLs chosen with Browse STL… and built 6 s later took 1.9 to 6.6 s from Build STEP to done, 22.3 s in all, all on one warm worker; with `FLATFACE_WARM_WORKERS=0`, a worker started for each part (which is also what v0.5.10 did for a single part), they took 5.8 to 11.5 s, 54.9 s in all. That is about 4.7 s a part: the start of the process, the engine's import and what a process's first part loads as it goes (`timing-through-the-window.txt` in the record).
- **Memory while the window is open.** A warm worker of the packaged app holds about 270 MiB when it has loaded the engine and up to about 650 MiB after large parts, a helper a little less; with Balanced that is one of each, with Maximum on a large computer two. They are what a run would start anyway, held for at most 10 minutes after the last run or the last choice of STLs.
- **The same results.** The engine is unchanged: of the modules frozen into the app only the desktop window, its smoke test, the two pools and two version strings differ from v0.5.10. The 55 benchmark files on warm workers keep their status, route, faces and kinds, and 54 STEP files are byte-identical to v0.5.10's (cross-drilled differs, as between any two runs), as are the nine STEP files of the smoke test. The smoke test also checks that the analysis and the build of the plate run on one warm worker kept between the two runs, that the batch's three parts are done by the two workers started when its STLs were chosen, and that no warm process is left once the window has closed.

## What changed in v0.5.10-preview

- **Warm workers.** The desktop app does each part in a worker process that it can stop at any moment. It used to start that process for each part, and the start (Python, OpenCascade and the engine loading) came before any of the part's work: about 3 s on the build machine (2.8 to 4.1 s on the fixtures), more than many small parts take. A run now keeps one worker for each part it does at once and hands it part after part (`flatface/worker_pool.py`), so in a batch only the first part of each slot waits for a start. Stopping a part (Cancel, the time or memory limit) still stops its worker, and its slot gets a fresh one, as it does after a worker that ended without finishing its part. A warm worker gives what a worker started for the part gives: the same STEP file, byte for byte, and the same report but for times, memory and process ids. `FLATFACE_WARM_WORKERS=0` starts a worker for every part as before.
- **Warm helpers.** With two processes per part (Balanced and Maximum), a run also keeps a helper for each part it does at once (`flatface/helper_pool.py`). A part of 4,000 triangles or more hands its STL-surface route to that helper instead of starting one. A helper whose solid is not needed is no longer ended but stops at its next check (`flatface/stopping.py`, every 50 ms at most) and waits for the next part. Warm, a helper still does not pay below 4,000 triangles: on the parts under that size whose constructed route matched, handing the route over cost about a quarter of a second each (+1.9 s over 7 real parts), and the parts built on the STL surface gained less than that (-0.8 s over 4 real parts, +0.4 s over 2 fixtures). So a warm helper takes a part from the same size as a cold one (`first-build/warm-threshold.txt` in the record). Tools that keep helpers themselves hand the route over with `--helper-inbox` and set the size with `--warm-helper-min-triangles`; `scripts/Benchmark-Rebuild.py --warm-helpers` does this as the app does.
- **Memory between parts.** A warm process keeps some memory from one part to the next: on the real parts a worker kept 270 to 400 MiB more than when it had started, a helper 60 to 150 MiB. The next part's memory limit counts it, so a warm worker or helper that holds more than an eighth of the part's limit beyond what it held when it started is replaced before the next part, as is one that has done 500 parts; it says so with the part's result, so no part is handed to a process that is about to end. Each part reports its own peak memory: the process's peak where the part raised it, which is exact, and otherwise the highest working set sampled every 50 ms. (Windows keeps one peak per process, so without this every part after a large one would report that part's peak.)
- **The part's name in its STEP file.** OpenCascade names the product in each STEP file it writes `Open CASCADE STEP translator 7.9 <n>`, n counting the files the process has written, and a CAD program that shows product names shows that one. The product is now named after the STL, in both workflows, written as ISO 10303-21 asks (`\X2\` and `\X4\` for characters outside ASCII); a result of several solids is written as an assembly with a product for each solid, and those are named `<part> 1`, `<part> 2` and so on (they had carried `7.9 <n>.1`, `7.9 <n>.2`). The assembly's links to its solids carry ids from another counter that runs on over the files a process writes; they are now numbered from 1 in each file. Together this makes a part's STEP file the same bytes whether a fresh or a warm worker wrote it. Two builds were replaced on the way: one named only the top product, and the fixture of two bodies came out of a warm worker with the counter of its eighteenth file in the names of its solids; the next one left the links, and arm, a part of two solids, came out of a warm worker with links 13 and 14 instead of 3 and 4.
- **Faster batches.** The desktop request through the packaged EXE, a worker started for each part against warm workers, both with warm helpers (`scripts/Benchmark-Rebuild.py --worker-mode cold|warm`): before its work a part waited on the clock 3.1 s on average for a worker started for it on the fixtures (2.8 to 4.2 s) and 3.0 s on the real parts, and 0.24 s and 0.37 s for a warm one. Every part after the first of each slot took 3.9 s less on the fixtures and 3.1 s less on the real parts, a little more than the wait, since a process's first part also pays for what the engine loads as it goes. The 28 fixtures three at a time took 105 s added up instead of 211 s, 63 s on the clock instead of 74 s (held up by all-edges-filleted, a minute on its own); the 27 real parts two at a time 915 s instead of 993 s, 7 min 44 s instead of 8 min 20 s.
- **The same results.** On warm workers all 55 benchmark files keep their status, route, faces and kinds of face, and 54 STEP files are byte-identical to those from workers started for each part. The 55th, cross-drilled, differs in numbers, and it does so between two runs with workers started for it too, as since v0.5.6; so do the carved bodies kept for inspection beside four parts built on the STL surface, which are not results (`run-to-run.txt` in the record). The reports differ in times, peak memory, process ids and the helper's inbox folder, and in the checksums of files that carry the time of writing. The section DXF files differ in their dates, random GUIDs and the order of two objects, which the DXF library writes in an order that depends on the process (in v0.5.9 as well; a warm worker keeps one order for all its parts). Against v0.5.9 on the command line all 55 keep their status, route, faces and kinds, and 54 STEP files are the same but for the names of their products and the ids of their assembly links.
- **Measuring the desktop's way.** `scripts/Benchmark-Rebuild.py --worker-mode cold|warm` runs each file as the desktop app runs a part, its request on a worker started for it or on a warm worker, and records the time on the clock from handing it over to its end; `cli`, the default, runs the command line as before. The portable smoke test now builds a batch of three through the frozen window on the Maximum profile with a warm helper for every part, and checks that two warm workers did the three.
- The measured results further down, made with v0.5.6-preview, stand for this version apart from the times.

## What changed in v0.5.9-preview

- **Compiled kernels.** The steps that spent their time in many small Python and NumPy operations now run in Rust (`native/`, imported as `flatface._native`), each kept beside its NumPy original, which runs without the kernels (a source checkout that has not built them, or `FLATFACE_NATIVE=0`):
  - the Levenberg-Marquardt polish of a cylinder, cone or torus in the blend search (`_polish` with the residuals of `fit_cylinder` and `fit_revolved`);
  - the circle fit of recognition and of the STL-surface route (`_fit_circle`);
  - recognition's cylinder refit (`refine_cylinder`, SciPy's MINPACK before), solved by QR to the bottom of the valley as MINPACK solves it;
  - the distance of sample points from the STL (`Target`, VTK's `vtkImplicitPolyDataDistance` before): a bounding-volume tree queried on every thread, within 1e-12 mm of VTK's answer and about 20 times faster;
  - the outlines of flat regions (`converter._region_loops`), integer work that gives exactly the loops the Python function gives.
  The kernels use the profile's thread count, as OpenCascade does.
- **Exact shortcuts around OpenCascade.** OCP's Python iteration over OpenCascade's lists costs most of a millisecond even for one item, and over a face's triangle array about a tenth of a millisecond a triangle. Meshing a solid for measuring now reads its triangles by index and meshes on several threads (the same mesh, checked), and the merge of faces reads its check results and its history directly. These change nothing: with the kernels switched off the engine gives v0.5.8's report and STEP file, byte for byte (checked on Right magazine). Single cross products are worked out without `np.cross`, with the same numbers.
- **Faster.** The packaged EXE took 997 s on the 27 real parts two at a time, where v0.5.8 took 1,427 s and v0.5.7 1,735 s (9 minutes against 12.5 and 15 on the clock): Magazine_body_200mm_1 196 s (240), Magazine_body 146 s (202), arm 100 s (158). The 28 fixtures took 227 s (271). In one process arm went from 160 s to about 102 s; its distance queries from 14.3 s to 0.7 s, its cylinder refits from 14.9 s to about 1.4 s, its meshing for measurement from 24.9 s to 8.0 s.
- **The same faces.** All 55 benchmark files keep their status, route, faces and kinds of face. Numbers in the STEP files differ from v0.5.8's, by at most 4.8e-06 where nothing else differs; nine files also label some B-spline curves quasi-uniform; one fixture's cylinder is written from a frame turned a quarter turn (the frame follows the smallest component of its axis, which a last digit can change). Two parts changed in the STL-surface route's counts: on Left magazine four surfaces that ended in exact circles are drawn whole up to the STL's straight edges (edges stating a gap 729 to 769), on Magazine_body_200mm_1 four fewer edges state a gap. With the kernels off the engine gives v0.5.8's report and STEP file byte for byte (`release/verification/v0.5.9-preview/same-as-v0.5.8.txt`).
- **The helper threshold was measured again** (`--helper-min-triangles`, new; default 4,000). With the kernels, a helper for every STL still made the parts built on the STL surface under 4,000 triangles slower (5 of 6, by up to 2.8 s), changed little where a constructed route matched, and came out even from 4,000 to 8,000 triangles: what a helper costs is the start of a second process, which the kernels do not touch. The threshold stays at 4,000 (`threshold.txt` in the record).
- **Building** needs a Rust toolchain now: `scripts/build_native.py` compiles the kernels, `scripts/rust_licenses.py` keeps `docs/third_party_licenses/rust` in step with `native/Cargo.lock`, and the portable build refuses to package an app without them (see the build guide).
- **Where the time goes now.** Magazine_body_200mm_1, the slowest part, is held up by its sections route, which it does not use: OpenCascade's ShapeUpgrade_UnifySameDomain merges its faces in 45 s, leaves three of them invalid, and runs again for another 46 s. Skipping that merge would change what the repair and the splice start from, so it is a decision, not a speed-up. Elsewhere the time is mostly OpenCascade's own: the checks of the finished solid, its assembly and writing, and the bounds of shapes.

## What changed in v0.5.8-preview

- **Everything in the app's own folder.** The desktop app writes its results to `Output` beside `FlatFaceFusion.exe`, its logs to `Logs` and its last choices to `settings.json`; only if that folder cannot be written to does it use `%LOCALAPPDATA%\FlatFace Fusion\v0.5.8-preview`. Each run gets a folder named by date, time and part, holding `<part>.step` and `<part>.report.json` when the result is complete and everything else in `Details`. Several STLs, or a folder of them, run as a batch: one folder, a folder per part in it and `summary.csv`.
- **Performance profiles** set how many parts run at once, how many processes and threads a part may use and how much memory, from what the computer has (see "Using it"). The memory limit covers a part's worker and its helper together: both run in one Windows job object, measured as one and stopped as one.
- **The STL-surface route runs beside the constructed routes.** With two processes per part (Balanced and Maximum, `--workers 2`) and an STL of 4,000 triangles or more, step 7 starts in a helper process as soon as the surfaces are recognised instead of after sections and carving have failed, and the worker stops it when a constructed body matches. A first build started a helper for every STL: the 27 real parts took 1,426 s instead of 1,735 s, but the 28 small fixtures took about a second longer each (298 s instead of 263 s), so a smaller STL now runs its routes in turn. On the 27 real parts two at a time the packaged EXE took 1,427 s where v0.5.7 took 1,735 s (12.5 minutes instead of 15): Magazine_body_200mm_1 240 s instead of 370 s, Magazine_body 202 s instead of 291 s. The 28 fixtures took 271 s (v0.5.7: 263 s).
- **The kernel's checks of a whole solid run on several threads** (the profile's number; all of them from the command line unless `--threads` says otherwise): on Magazine_body_200mm_1, with all 16, the check for faces that meet themselves takes 8 s instead of 16 s and the validity check 0.7 s instead of 1.7 s, with the same answers.
- **The same results.** The packaged EXE gives the same faces, routes and checks as v0.5.7's for all 55 benchmark files, and the same reports but for times for 53 of them. The other two vary from run to run in any version: cross-drilled, as noted since v0.5.6, and Right magazine rear in two records of a route its result does not use. 37 STEP files are identical; 17 parts built on the STL surface differ in some numbers by at most 10⁻¹², because the solid passes through the binary format; cross-drilled differs as usual (`release/verification/v0.5.8-preview/same-as-v0.5.7.txt`). A part's STEP file is the same with one process or two (`profiles.txt` there). The measured results below, made with v0.5.6-preview, stand for it apart from the times.
- **Tried, not shipped.** Drawing a free-form piece whole where its facets lie within half the deviation of the surface the blend search named, instead of a fifth (`WHOLE_FIT_SHARE` 0.5 instead of 0.2): one face more over the 19 parts built on the STL surface, fewer on Hebelhalter (718 to 662) and more on Magazine_body_200mm_1 (5,074 to 5,138) and Magazine_body (5,063 to 5,092), where more surfaces drawn whole met something and went back to facets. Most of what is still facets lies on surface that nothing names, such as free-form fillets and the walls of lettering: that needs new kinds of surface, not a setting.
- **Where the time goes.** A profile of Magazine_body_200mm_1 puts about 80 s in planning the STL-surface solid in Python (`_plan`, `_fit_stack`, `_place`), about 40 s in small numpy operations on single vectors, about 33 s in the blend search (least-squares fits with residuals in Python) and 16 to 26 s in recognition. Moving them into compiled code (Rust or C++) is the plan for v0.5.9.

## What changed in v0.5.7-preview

- **Volume first is no longer offered** in the desktop app, and Compare workflows went with it. Direct planar and Rebuild (prototype) remain. Rebuild checks every result against the STL as described under "What is measured": the volume and bounds of the reopened STEP, the distance both ways, the area of each recognised surface and an overlay of the two bodies. Volume first's code stays in `flatface/volume*.py`, which Rebuild uses.
- **The engine is unchanged.** The packaged EXE of v0.5.7-preview gives the same report and the same STEP file as that of v0.5.6-preview for all 55 benchmark files. The measured results below, made with v0.5.6-preview, stand for it.
- **An exact mold check was tried and left out.** The STL as a solid of its own triangles, intersected with the rebuilt solid by the kernel's boolean operations, took 0.2 to 4 s on four parts but was plausible only on the plate: a rebuilt solid shares thousands of faces exactly with the STL, and the kernel's settings for coinciding faces gave anything from no material in common to invalid shapes. Making the area and overlay checks binding would need calibrating first: at their present resolution they read 77% of the area as balanced on a sound result (slide block) and 78% of the overlay as coinciding on a thread fixture whose thread is replaced on purpose.

## Measured results

Everything in this section was produced by the packaged `FlatFaceFusion.exe` of v0.5.6-preview on 2026-12-07, at the default limits (0.1 mm, 150,000 triangles, 600 s), the fixtures three files at a time and the real parts two at a time: the same files, limits and pace as the run of v0.5.5-preview further down. The run folders, STEP files and `summary.csv` are under `release/verification/v0.5.6-preview/`.

| Set | Complete | Partial | Refused | In v0.5.5-preview |
|---|---:|---:|---:|---|
| 28 synthetic fixtures | 28 | 0 | 0 | 28 complete. 1 fixture changed: cross-drilled-equal is now 10 faces (6 plane, 4 cylinder) on the STL surface, where it was 466 on the STL surface. The others are as before |
| 27 real parts | 27 | 0 | 0 | 27 complete, 0 partial |

The 27 real parts have **29,388 faces where v0.5.5-preview gave 48,674**, and 1,094 true curved faces where it gave 784.

| Route | Parts | Rebuilt faces | Direct planar faces for the same parts | True curved faces | In v0.5.5-preview |
|---|---:|---:|---:|---:|---|
| Sections | 4 | 291 | 1,179 | 130 | 4 parts, 291 faces, 130 true curved faces |
| Sections + local carving | 2 | 157 | 3,315 | 41 | 2 parts, 157 faces, 41 true curved faces |
| Whole-part carving | 2 | 186 | 2,615 | 8 | 2 parts, 186 faces, 8 true curved faces |
| On the STL surface | 19 | 28,754 | 83,943 | 915 | 19 parts, 48,040 faces, 605 true curved faces |

- **The STL-surface route** gives 67% fewer faces than Direct planar on the 18 of its 19 parts for which Direct planar faces were counted (v0.5.5-preview: 46% fewer on 18 of its 19), with 707 true cylinders, 80 true cones, 122 true tori and 6 true spheres among them (v0.5.5-preview: 500, 39, 66 and 0). All 19 were built at the first attempt, and 2 needed a repair after the self-intersection check.
- **Drawn whole.** 464 true faces on 16 parts are drawn whole up to the STL's own straight edges where their outline is no exact curve: Magazine_body_200mm_1 75, Magazine_body 64, Left magazine 46, left magazine rear 41, trigger 41, slide block 40, Right magazine 37, Right magazine rear 36, arm 32, Right magazine front 19, left magazine front 18, Hebelhalter 5, washer 4, Hebel 2, Magazine_body_200mm_2 2, Compressed slider 2. 8,588 edges state a gap. The largest gap on a part is between 0.0010 and 0.0386 mm.
- **Crossing curves.** 10 edges on 3 parts follow the curve in which two true cylinders cross, exactly: left magazine front 4, Right magazine front 4, Magazine_body 2.
- **Taken in.** Cylinders and cones on 12 parts took in 1,046 triangles beside them that lie on them: slide block 378, left magazine front 161, Right magazine front 159, Magazine_body_200mm_1 95, Magazine_body 79, Right magazine rear 48, trigger 38, left magazine rear 37, Hebel 25, Left magazine 12, Right magazine 12, Magazine_body_200mm_2 2.
- **Blends drawn.** 122 true tori and 6 true spheres on 12 parts (66 in v0.5.5-preview): Left magazine 20, arm 17, Right magazine 16, Magazine_body_200mm_1 14, Magazine_body 13, Right magazine rear 12, slide block 12, left magazine rear 11, left magazine front 5, Right magazine front 5, trigger 2, Compressed slider 1.
- **Ends on facets.** 252 thin flat faces on 11 parts close true surfaces where facets go on beyond them (484 in v0.5.5-preview): arm 48, Magazine_body_200mm_1 44, Magazine_body 37, slide block 30, trigger 25, Left magazine 20, Right magazine rear 15, Right magazine 13, left magazine rear 8, left magazine front 7, Right magazine front 5.
- **Ellipses drawn.** 90 edges of true cylinders on 13 parts are ellipses, where a flat face cuts the cylinder at a slant or two fillets meet in a mitre (49 in v0.5.5-preview): Magazine_body 28, Magazine_body_200mm_1 22, Magazine_body_200mm_2 8, Left magazine 7, left magazine rear 4, Right magazine 4, slide block 4, pikatinirail_lang 3, trigger 3, Compressed slider 2, left magazine front 2, Right magazine rear 2, Right magazine front 1.
- **17 parts changed.** slide block 3,415 faces (6,191), Left magazine 1,909 faces (4,140), Right magazine 1,900 faces (4,118), left magazine rear 879 faces (2,972), Right magazine rear 940 faces (2,971), arm 1,056 faces (2,414), Magazine_body 5,063 faces (6,411), Magazine_body_200mm_1 5,074 faces (6,333), washer 145 faces (1,318), left magazine front 1,952 faces (3,006), Right magazine front 1,992 faces (3,036), trigger 2,823 faces (3,359), Compressed slider 37 faces (111), Magazine_body_200mm_2 297 faces (335), Hebelhalter 718 faces (750), Hebel 218 faces (241), pikatinirail_lang 98 faces (96). The others are as they were.
- **More faces than before:** pikatinirail_lang (98, 96 before).
- **Named.** Among the triangles recognition had left unnamed on these 19 parts, the search for blends names 24,070 as torus, 10,087 as cylinder, 5,587 as cone, 552 as sphere. The solids still keep 20,279 triangles as facets (37,626 before). See "Where the facets are" below for what they lie on.
- **Time.** 1,738 s for the 27 parts (1,603 s in v0.5.5-preview), peak worker memory 1,041 MiB. Apart by 20 s or more: arm (194 s to 168 s), Magazine_body (243 s to 291 s), Magazine_body_200mm_1 (297 s to 371 s). Building the STL-surface solid, the search for blends included, takes 138 s on the slowest part, Magazine_body_200mm_1, which needs 371 s in all.

| Part | Triangles | Direct planar faces | Route | Rebuilt faces | True curved faces | Faces in v0.5.5-preview | Farthest from STL (mm) | Seconds | Seconds in v0.5.5-preview |
|---|---:|---:|---|---|---:|---:|---:|---:|---:|
| HP OfficeJet 9020 Tray Extension v1 | 262 | 69 | sections | 37 (33 plane, 4 cylinder) | 4 | 37 | 0.049 | 6 | 5 |
| Magazine_lock | 954 | 202 | sections | 24 (12 cylinder, 12 plane) | 12 | 24 | 0.0267 | 5 | 5 |
| i6-30x30n | 1,246 | 315 | sections | 75 (38 plane, 37 cylinder) | 37 | 75 | 0.0233 | 10 | 10 |
| i6-30x30l | 2,410 | 593 | sections | 155 (78 plane, 77 cylinder) | 77 | 155 | 0.0233 | 16 | 16 |
| Load mechanism | 2,732 | 1,190 | sections + local carving | 82 (65 plane, 17 cylinder) | 17 | 82 | 0.004 | 9 | 9 |
| Buckle | 4,902 | 2,125 | sections + local carving | 75 (51 plane, 24 cylinder) | 24 | 75 | 0.0836 | 11 | 11 |
| Picatinny Rail front | 1,838 | 1,187 | whole-part carving | 66 (62 plane, 4 cylinder) | 4 | 66 | 0.0039 | 37 | 36 |
| Picatinny Rail rear | 2,972 | 1,428 | whole-part carving | 120 (116 plane, 4 cylinder) | 4 | 120 | 0.0723 | 73 | 72 |
| Hebel | 792 | 405 | on the STL surface | 218 (206 plane, 11 cylinder, 1 cone) | 12 | 241 | 0.0252 | 12 | 11 |
| pikatinirail_lang | 912 | 535 | on the STL surface | 98 (93 plane, 5 cylinder) | 5 | 96 | 0.0123 | 25 | 24 |
| pikatinirail | 982 | 426 | on the STL surface | 60 (55 plane, 5 cylinder) | 5 | 60 | 0.0091 | 20 | 20 |
| Hebelhalter | 2,572 | 1,448 | on the STL surface | 718 (698 plane, 20 cylinder) | 20 | 750 | 0.0089 | 18 | 17 |
| Magazine_body_200mm_2 | 4,162 | 1,675 | on the STL surface | 297 (263 plane, 29 cylinder, 5 cone) | 34 | 335 | 0.0219 | 43 | 43 |
| Picatinny Rail  v1 | 4,464 | 2,958 | on the STL surface | 178 (172 plane, 6 cylinder) | 6 | 178 | 0.0178 | 25 | 24 |
| trigger | 4,596 | 3,917 | on the STL surface | 2,823 (2,774 plane, 32 cylinder, 15 cone, 2 torus) | 49 | 3,359 | 0.0097 | 57 | 46 |
| washer | 7,192 | 3,962 | on the STL surface | 145 (137 plane, 5 cone, 3 cylinder) | 8 | 1,318 | 0.0042 | 17 | 29 |
| Right magazine front | 7,360 | 4,889 | on the STL surface | 1,992 (1,960 plane, 26 cylinder, 5 torus, 1 cone) | 32 | 3,036 | 0.0057 | 48 | 54 |
| left magazine front | 7,576 | 4,990 | on the STL surface | 1,952 (1,920 plane, 26 cylinder, 5 torus, 1 cone) | 32 | 3,006 | 0.0064 | 34 | 38 |
| Compressed slider | 8,020 | 3,977 | on the STL surface | 37 (27 plane, 8 cylinder, 1 torus, 1 cone) | 10 | 111 | 0.0034 | 21 | 21 |
| slide block | 9,788 | 8,302 | on the STL surface | 3,415 (3,370 plane, 30 cylinder, 10 torus, 3 cone, 2 sphere) | 45 | 6,191 | 0.0121 | 81 | 85 |
| Right magazine rear | 10,782 | 5,075 | on the STL surface | 940 (872 plane, 54 cylinder, 12 torus, 2 cone) | 68 | 2,971 | 0.0102 | 96 | 81 |
| left magazine rear | 11,956 | 5,847 | on the STL surface | 879 (797 plane, 63 cylinder, 11 torus, 8 cone) | 82 | 2,972 | 0.039 | 82 | 77 |
| Right magazine | 13,998 | 7,166 | on the STL surface | 1,900 (1,829 plane, 52 cylinder, 16 torus, 3 cone) | 71 | 4,118 | 0.0139 | 80 | 65 |
| Left magazine | 15,204 | 7,713 | on the STL surface | 1,909 (1,819 plane, 61 cylinder, 20 torus, 9 cone) | 90 | 4,140 | 0.0142 | 84 | 70 |
| Magazine_body_200mm_1 | 18,596 | 10,891 | on the STL surface | 5,074 (4,939 plane, 113 cylinder, 12 torus, 8 cone, 2 sphere) | 135 | 6,333 | 0.0281 | 371 | 297 |
| Magazine_body | 21,068 | 9,767 | on the STL surface | 5,063 (4,894 plane, 145 cylinder, 11 cone, 11 torus, 2 sphere) | 169 | 6,411 | 0.0464 | 291 | 243 |
| arm | 52,876 | not counted | on the STL surface | 1,056 (1,014 plane, 18 cylinder, 17 torus, 7 cone) | 42 | 2,414 | 0.0118 | 168 | 194 |

**What still stays faceted.** The 19 STL-surface solids keep 20,279 triangles as facets. The curved patches that could not be drawn, in whole or in part, hold 6,435 triangles in 216 patches (a patch that stays faceted also leaves its flat strips as faces of their own):

| Triangles | Patches | Why the patch stays faceted |
|---:|---:|---|
| 3,667 | 60 | Part of its outline is no exact curve, and the patch could not be drawn whole either, so it was cut down as before (a stretch of a free-form fillet that the search for blends named piece by piece and whose facets lie further off it than a fifth of the deviation; a cone that reaches its own point; a surface drawn as before where the solid met itself) |
| 912 | 12 | An end meets neither a flat face square to the axis nor another surface about the same axis, could not be closed as an end on facets, and the patch could not be drawn whole (as in the row above) |
| 665 | 5 | Its outline is not a set of simple loops |
| 480 | 8 | Its outline passes over the pole of a sphere, which is not drawn on straight edges yet |
| 346 | 121 | Drawn whole, it would state a gap larger than a quarter of a short edge beside it: the triangles at that vertex were given up, and the rest of the patch is drawn where enough of it is left |
| 224 | 2 | Its outline goes round the axis in a way that is not drawn yet (a hole in the side of a cone or torus, or of a cylinder that could not be fitted with it) |
| 104 | 1 | A round side of a torus or sphere meets facets and could not be closed (a sphere, or a torus that did not fit and was tried again without) |
| 31 | 3 | An end meets a surface about another axis |
| 6 | 4 | 2 other reasons |

In v0.5.5-preview the same 19 parts had 33,653 triangles in 786 such patches. A count of patches includes the pieces a patch was cut into before the rest of it was drawn. With surfaces drawn whole there are fewer of those: 153 patches were cut down to what can be drawn, at a corner or to their clear strips, where 368 were before.

**Where the facets are.** A census of the 19 solids on the STL surface, made from source with this version's engine. It counts the faces as they are planned: without the thin faces that close ends on facets, and before neighbours in one plane are merged, so its total is a little below the faces of the finished solids. Of 28,542 faces, 915 are true curved faces and 1,175 are flat regions of three triangles or more that no curved patch holds. The other 26,452 (93%) are facets, single triangles and flat strips of a few, and they lie on:

| What the triangles lie on | Faces | Share of all faces |
|---|---:|---:|
| A stretch that was named as a torus and could not be drawn | 3,239 | 11% |
| A stretch that was named as a cylinder and could not be drawn | 1,216 | 4% |
| A stretch that was named as a cone and could not be drawn | 64 | 0% |
| A stretch that was named as a sphere and could not be drawn | 943 | 3% |
| Nothing that has a name | 20,990 | 74% |

The triangles that nothing names lie in connected regions. In the regions of four triangles or more (26,268 triangles), 15,825 are in regions that are not swept along a line. That is free-form surface: fillets along curved edges, the saddle-shaped blends where such fillets meet, sculpted grips. 9,468 are in regions swept along a line whose section is not a circle: 8,758 of them are on Magazine_body and Magazine_body_200mm_1, in the walls of their raised lettering. 975 lie on cylinders that recognition missed. Looked at in pictures, most of what is named as a torus and not drawn is free-form fillet as well: the search names it piece by piece, and such a piece is drawn whole only where the STL's facets lie within a fifth of the deviation of it, which on a free-form fillet they mostly do not.

With recognised surfaces drawn whole, 5,462 faces (19%) are left on stretches that were named and could not be drawn, and 74% on surface that nothing names. What would take away the most facets now is a way to draw free-form fillets, and after that walls swept along a line.

## What changed since v0.5.5-preview

- **A recognised surface is drawn whole.** A cylinder, cone, torus or sphere used to be one true face only where every stretch of its outline could be drawn exactly; elsewhere it was cut down, strip by strip, until it could be, and often none of it was left. Now it is one face all the same: where its outline is no exact curve, it ends on the STL's own straight edges, which it shares with whatever lies beyond, and each of those edges states how far it lies off the true surface as its tolerance. See "The solid on the STL surface".
- **Not for free-form pieces.** A stretch of a free-form surface that the search for blends named as a torus, cylinder or sphere is drawn whole only where the STL's facets lie within a fifth of the deviation of it. What recognition found across a whole patch is drawn whole however coarse its facets.
- **No edge lies further off a flat face than a third of the kernel's tolerance.** A vertex now has to lie within 0.00000003 mm of each of its planes, not 0.0000001 mm. SolidCraft, which holds an edge to a third of the tolerance, listed 65 edges of a v0.5.5-preview part as repaired for that; none of those parts has such an edge now. Where four flat strips do not meet in one point that closely, one of them gives up its corner, which costs a few faces on some parts.
- **The final check knows about stated gaps.** A solid with edges that state a gap is defined only to within those gaps, and a program that reads the STEP works such a face's outline out again within them. The check that the volume and the bounds do not change when the STEP is opened again allows for that: the volume by the sum of each such edge's length times its gap, the bounds by the largest gap. A solid without such edges is held to a millionth as before.
- **Two cylinders that cross share one edge.** Where a cylinder about one axis runs through a cylinder about another, the two meet in a curve that is neither a circle nor an ellipse and lies in no plane. It is now drawn, as one edge that both faces share: a hole drilled into a bore or through the wall of a tube, a pin on a shaft, a keyway with round ends, a rounded corner that runs up into a channel, a hole through a fillet. See "The solid on the STL surface".
- **A cylinder may have a hole in its side.** A hole that enters a bore between its ends cuts a closed curve out of the bore's face. The bore stays one face, with that curve as an inner boundary. A window with straight sides is kept the same way: the wall of a tube with a square window in it is one face, where none of it was drawn before.
- **A cylinder or cone takes in the triangles that lie on it.** Triangles beside it that recognition gave to nothing, and smaller patches of the same surface, go to it when their corners are on it within 0.002 mm. On the real parts a crossing is often lined with such triangles, and without them neither cylinder reaches the curve.
- **A patch is cut back at a corner that cannot be placed.** One corner that could not be put where its surfaces meet used to cost a patch its ends on facets and its ellipses, and then all of it. Now the patch gives up the triangles at that corner and the rest of it is drawn.
- **A cone in pieces is one cone.** Pieces of one cone that other surfaces separate are fitted together, from the lowest and the highest circle.
- **A fillet waits for its blend.** A fillet that ends on a torus or sphere which failed in the same attempt is fitted again once the blend is settled, and is no longer marked as failed with it.
- **Nothing is risked for it.** Surfaces drawn whole, crossing curves, holes in faces, the triangles taken in and the cut-back belong to the first way of building only. A surface that cannot be drawn whole is cut down as before; if the solid cannot be built with surfaces drawn whole at all, it is the solid built with every surface cut down, and the ways back after that build without the rest (the report's `tier`).
- **The report** counts the surfaces drawn whole (`stages.on_mesh.drawn_whole_on_straight_edges`), the edges that state a gap (`edges_stating_a_gap`) and the largest gap (`largest_stated_gap_mm`), the edges where two cylinders cross (`crossing_edges`) and the triangles taken in (`stray_triangles_gathered`), and the log has a line for each.
- **Two new examples.** `examples/example_set_screw_boss.stl`: a bored boss on a plate, filleted at its foot, with a set-screw hole through both walls. The hole meets the outside of the boss and the bore in four curves, each one exact edge of both cylinders: 12 faces and no facets (v0.5.5-preview: 1,445; Direct planar: 1,475). `examples/example_channel_with_free_form_end.stl`: a half-round channel with rounded edges that runs out through a free-form end. The channel and the rounded edges are 6 true cylinder faces drawn whole: 141 faces (v0.5.5-preview: 302, all flat; Direct planar: 302). The portable smoke test checks both on the packaged EXE.

**Test shapes,** exported to STL as the tests export theirs. The second and third columns are the solid on the STL surface, built as the unit tests build it. The last column is what the packaged EXE of each version gives for the whole workflow. Shapes in which two cylinders cross, and that curve is drawn exactly:

| Shape | On the STL surface in v0.5.5-preview | On the STL surface now | True curved faces now | Edges where two cylinders cross | Through the whole workflow |
|---|---:|---:|---|---:|---|
| Hole drilled into a bore | 213 | 8 | 2 cylinders | 1 | 9 faces by sections + local carving, in both versions |
| Hole into a bore, off its axis and at a slant | 242 | 8 | 2 cylinders | 1 | 9 faces by sections + local carving, in both versions |
| Hole through a bore | 420 | 9 | 3 cylinders | 2 | 11 faces by sections + local carving, in both versions |
| Tube drilled through both walls | 788 | 6 | 4 cylinders | 4 | 10 faces by sections + local carving, in both versions |
| Pin on a shaft | 215 | 5 | 2 cylinders | 1 | 6 faces by sections + local carving, in both versions |
| Boss with a set-screw hole | 658 | 12 | 4 cylinders | 4 | 16 faces by sections + local carving, in both versions |
| Shaft with a keyway that has round ends | 203 | 8 | 3 cylinders | 2 | 14 faces by sections + local carving, in both versions |
| Slot with rounded corners in the floor of a channel | 249 | 16 | 5 cylinders | 4 | 16 faces by whole-part carving, in both versions |
| Hole through one of four mitred fillets | 230 | 13 | 6 cylinders | 2 | 13 faces on the STL surface (230 on the STL surface in v0.5.5-preview) |
| Three holes into one bore | 613 | 10 | 4 cylinders | 3 | 13 faces by sections + local carving, in both versions |
| Square window through one wall of a tube | 172 | 8 | 2 cylinders | 0 | 12 faces by sections, in both versions |
| Boss with a set-screw hole, filleted at its foot (an example) | 1,445 | 12 | 4 cylinders, 1 torus | 4 | 12 faces on the STL surface (1,445 on the STL surface in v0.5.5-preview) |

Read the last column first. Through the whole workflow a simple shape is completed by a constructed route before the STL surface is tried, in both versions, and with a few more faces than the STL surface now gives, because carved places are not merged with their neighbours. The crossing curves make the difference for a part that is built on the STL surface, as 19 of the 27 real parts are, and as the mitred block and the new example are here. The first nine shapes are in the unit tests: each must come out with exactly these faces and no facets, as a sound solid, and with no edge that needs more than the kernel's default tolerance once its STEP file is written and opened again.

Shapes whose surfaces are drawn whole up to the STL's own straight edges:

| Shape | On the STL surface in v0.5.5-preview | On the STL surface now | True curved faces now | Largest stated gap (mm) | Through the whole workflow |
|---|---:|---:|---|---:|---|
| Hole of the radius of the bore it crosses | 242 | 8 | 2 cylinders | 0.0190 | 12 faces by sections + local carving, in both versions |
| Tapered hole through one of four mitred fillets | 318 | 13 | 5 cylinders, 1 cone | 0.0059 | 13 faces on the STL surface (318 on the STL surface in v0.5.5-preview) |
| Cone with a hole drilled across it | 476 | 9 | 1 cylinder, 1 cone | 0.0025 | 9 faces by sections + local carving, in both versions |
| Hole into a rounded rim | 347 | 9 | 2 cylinders, 1 torus | 0.0014 | 9 faces on the STL surface (347 on the STL surface in v0.5.5-preview) |
| Bore through a lens off its axis | 439 | 372 | 2 cylinders, 2 cones | 0.0034 | 372 faces on the STL surface (439 on the STL surface in v0.5.5-preview) |
| Channel that runs out through a free-form end | 142 | 78 | 1 cylinder | 0.0063 | 78 faces on the STL surface (142 on the STL surface in v0.5.5-preview) |
| Rounded channel that runs out through a free-form end (an example) | 302 | 141 | 6 cylinders | 0.0062 | 141 faces on the STL surface (302 on the STL surface in v0.5.5-preview) |

**On the real parts** the 27 have 29,388 faces where v0.5.5-preview gave 48,674, and 1,094 true curved faces where it gave 784. The 16 parts with fewer faces are the 16 built on the STL surface that have surfaces drawn whole (464 such faces in all), 19,288 faces fewer between them: slide block has 3,415 faces where it had 6,191; Left magazine has 1,909 faces where it had 4,140; Right magazine has 1,900 faces where it had 4,118. Cylinders that cross are drawn exactly on 3 parts (left magazine front: 4 edges, Magazine_body: 2 edges, Right magazine front: 4 edges). pikatinirail_lang has 2 faces more than before (98, 96 before): where four flat strips do not meet in one point within a third of the kernel's tolerance, one of them now gives up its corner. No other part has more faces. See "Measured results", and "Where the facets are" there for what the remaining facets lie on.

## Measured results of v0.5.5-preview

This section is the previous release, kept for comparison. Everything in it was produced by the packaged `FlatFaceFusion.exe` of v0.5.5-preview on 2026-12-07, at the default limits (0.1 mm, 150,000 triangles, 600 s), the fixtures three files at a time and the real parts two at a time: the same files, limits and pace as the run of v0.5.4-preview further down. The run folders, STEP files and `summary.csv` are under `release/verification/v0.5.5-preview/`.

| Set | Complete | Partial | Refused | In v0.5.4-preview |
|---|---:|---:|---:|---|
| 28 synthetic fixtures | 28 | 0 | 0 | 28 complete; every fixture takes the same route and has the same face count as before |
| 27 real parts | 27 | 0 | 0 | 27 complete, 0 partial |

The 27 real parts that v0.5.4-preview completed have **48,674 faces where it gave 86,483**, and 784 true curved faces where it gave 571.

| Route | Parts | Rebuilt faces | Direct planar faces for the same parts | True curved faces | In v0.5.4-preview |
|---|---:|---:|---:|---:|---|
| Sections | 4 | 291 | 1,179 | 130 | 4 parts, 291 faces, 130 true curved faces |
| Sections + local carving | 2 | 157 | 3,315 | 41 | 2 parts, 157 faces, 41 true curved faces |
| Whole-part carving | 2 | 186 | 2,615 | 8 | 2 parts, 186 faces, 8 true curved faces |
| Constructed body with STL surface spliced in | 0 | 0 | 0 | 0 | 1 part, 255 faces, 4 true curved faces |
| On the STL surface | 19 | 48,040 | 83,943 | 605 | 18 parts, 85,594 faces, 388 true curved faces |

- **The STL-surface route** gives 46% fewer faces than Direct planar on the 18 of its 19 parts for which Direct planar faces were counted (v0.5.4-preview: 36% fewer on 17 of its 18), with 500 true cylinders, 39 true cones, 66 true tori and 0 true spheres among them. All 19 were built at the first attempt, and 2 needed a repair after the self-intersection check.
- **Blends drawn.** 66 true tori on 12 parts (1 in v0.5.4-preview): arm 16, Magazine_body_200mm_1 7, Magazine_body 6, left magazine rear 6, Left magazine 6, Right magazine rear 5, Right magazine 5, slide block 4, trigger 4, left magazine front 3, Right magazine front 3, Compressed slider 1.
- **Ends on facets.** 484 thin flat faces on 15 parts close true surfaces where facets go on beyond them: Magazine_body_200mm_1 55, left magazine rear 54, arm 52, Magazine_body 50, Left magazine 45, Right magazine rear 44, trigger 42, slide block 38, Right magazine 36, left magazine front 29, Right magazine front 29, Compressed slider 5, Hebel 2, Magazine_body_200mm_2 2, washer 1.
- **Ellipses drawn.** 49 edges of true cylinders on 10 parts are ellipses, where a flat face cuts the cylinder at a slant or two fillets meet in a mitre: Magazine_body_200mm_1 14, Magazine_body 10, Magazine_body_200mm_2 8, left magazine rear 4, Left magazine 4, pikatinirail_lang 3, Hebel 2, Right magazine rear 2, left magazine front 1, Right magazine 1.
- **16 parts changed.** arm 2,414 faces (32,118), slide block 6,191 faces (7,366), Right magazine 4,118 faces (5,230), Left magazine 4,140 faces (5,233), Right magazine front 3,036 faces (4,030), left magazine front 3,006 faces (3,996), left magazine rear 2,972 faces (3,670), washer 1,318 faces (2,013), Right magazine rear 2,971 faces (3,646), Magazine_body_200mm_1 6,333 faces (6,622), pikatinirail_lang 96 faces (255, spliced), trigger 3,359 faces (3,446), Magazine_body 6,411 faces (6,492), Compressed slider 111 faces (164), Hebel 241 faces (243), Magazine_body_200mm_2 335 faces (337). The others are as they were.
- **No part that completes at the default limits has more faces than before.**
- **Named.** Among the triangles recognition had left unnamed on these 19 parts, the search for blends names 24,070 as torus, 10,087 as cylinder, 5,587 as cone, 552 as sphere. The solids still keep 37,626 triangles as facets (57,100 before). What is named and still faceted is mostly blends that meet another curved surface along a curve of higher order, and patches whose border is ragged.
- **Time.** 1,603 s for the 27 parts that v0.5.4-preview completed (1,751 s before), peak worker memory 1,032 MiB. Most of the difference is on arm (391 s to 194 s): fewer faces take less time to check. Slower: Magazine_body (182 s to 243 s): more surfaces are fitted there, and a place where the kernel finds the surface meeting itself is given back to the STL and the solid built again. Building the STL-surface solid, the search for blends included, takes 67 s on the slowest part, Magazine_body_200mm_1, which needs 297 s in all.

| Part | Triangles | Direct planar faces | Route | Rebuilt faces | True curved faces | Faces in v0.5.4-preview | Farthest from STL (mm) | Seconds | Seconds in v0.5.4-preview |
|---|---:|---:|---|---|---:|---:|---:|---:|---:|
| HP OfficeJet 9020 Tray Extension v1 | 262 | 69 | sections | 37 (33 plane, 4 cylinder) | 4 | 37 | 0.049 | 5 | 5 |
| Magazine_lock | 954 | 202 | sections | 24 (12 cylinder, 12 plane) | 12 | 24 | 0.0267 | 5 | 6 |
| i6-30x30n | 1,246 | 315 | sections | 75 (38 plane, 37 cylinder) | 37 | 75 | 0.0233 | 10 | 10 |
| i6-30x30l | 2,410 | 593 | sections | 155 (78 plane, 77 cylinder) | 77 | 155 | 0.0233 | 16 | 16 |
| Load mechanism | 2,732 | 1,190 | sections + local carving | 82 (65 plane, 17 cylinder) | 17 | 82 | 0.004 | 9 | 9 |
| Buckle | 4,902 | 2,125 | sections + local carving | 75 (51 plane, 24 cylinder) | 24 | 75 | 0.0836 | 11 | 11 |
| Picatinny Rail front | 1,838 | 1,187 | whole-part carving | 66 (62 plane, 4 cylinder) | 4 | 66 | 0.0039 | 36 | 36 |
| Picatinny Rail rear | 2,972 | 1,428 | whole-part carving | 120 (116 plane, 4 cylinder) | 4 | 120 | 0.0723 | 72 | 72 |
| Hebel | 792 | 405 | on the STL surface | 241 (229 plane, 11 cylinder, 1 cone) | 12 | 243 | 0.0252 | 11 | 11 |
| pikatinirail_lang | 912 | 535 | on the STL surface | 96 (91 plane, 5 cylinder) | 5 | 255 (spliced) | 0.0123 | 24 | 26 |
| pikatinirail | 982 | 426 | on the STL surface | 60 (55 plane, 5 cylinder) | 5 | 60 | 0.0091 | 20 | 20 |
| Hebelhalter | 2,572 | 1,448 | on the STL surface | 750 (732 plane, 18 cylinder) | 18 | 750 | 0.0089 | 17 | 17 |
| Magazine_body_200mm_2 | 4,162 | 1,675 | on the STL surface | 335 (302 plane, 28 cylinder, 5 cone) | 33 | 337 | 0.0219 | 43 | 42 |
| Picatinny Rail  v1 | 4,464 | 2,958 | on the STL surface | 178 (172 plane, 6 cylinder) | 6 | 178 | 0.0178 | 24 | 25 |
| trigger | 4,596 | 3,917 | on the STL surface | 3,359 (3,341 plane, 12 cylinder, 4 torus, 2 cone) | 18 | 3,446 | 0.01 | 46 | 43 |
| washer | 7,192 | 3,962 | on the STL surface | 1,318 (1,312 plane, 3 cylinder, 3 cone) | 6 | 2,013 | 0.0041 | 29 | 32 |
| Right magazine front | 7,360 | 4,889 | on the STL surface | 3,036 (3,013 plane, 19 cylinder, 3 torus, 1 cone) | 23 | 4,030 | 0.0051 | 54 | 61 |
| left magazine front | 7,576 | 4,990 | on the STL surface | 3,006 (2,982 plane, 20 cylinder, 3 torus, 1 cone) | 24 | 3,996 | 0.0051 | 38 | 56 |
| Compressed slider | 8,020 | 3,977 | on the STL surface | 111 (101 plane, 8 cylinder, 1 torus, 1 cone) | 10 | 164 | 0.0034 | 21 | 22 |
| slide block | 9,788 | 8,302 | on the STL surface | 6,191 (6,166 plane, 19 cylinder, 4 torus, 2 cone) | 25 | 7,366 | 0.0027 | 85 | 87 |
| Right magazine rear | 10,782 | 5,075 | on the STL surface | 2,971 (2,923 plane, 42 cylinder, 5 torus, 1 cone) | 48 | 3,646 | 0.0102 | 81 | 81 |
| left magazine rear | 11,956 | 5,847 | on the STL surface | 2,972 (2,914 plane, 47 cylinder, 6 torus, 5 cone) | 58 | 3,670 | 0.039 | 77 | 75 |
| Right magazine | 13,998 | 7,166 | on the STL surface | 4,118 (4,071 plane, 40 cylinder, 5 torus, 2 cone) | 47 | 5,230 | 0.0135 | 65 | 64 |
| Left magazine | 15,204 | 7,713 | on the STL surface | 4,140 (4,081 plane, 47 cylinder, 6 cone, 6 torus) | 59 | 5,233 | 0.0135 | 70 | 66 |
| Magazine_body_200mm_1 | 18,596 | 10,891 | on the STL surface | 6,333 (6,266 plane, 58 cylinder, 7 torus, 2 cone) | 67 | 6,622 | 0.0281 | 297 | 282 |
| Magazine_body | 21,068 | 9,767 | on the STL surface | 6,411 (6,302 plane, 96 cylinder, 7 cone, 6 torus) | 109 | 6,492 | 0.0406 | 243 | 182 |
| arm | 52,876 | not counted | on the STL surface | 2,414 (2,382 plane, 16 cylinder, 16 torus) | 32 | 32,118 | 0.0034 | 194 | 391 |

**What still stays faceted.** The 19 STL-surface solids keep 37,626 triangles as facets. The curved patches that could not be drawn, in whole or in part, hold 33,653 triangles in 786 patches (a patch that stays faceted also leaves its flat strips as faces of their own):

| Triangles | Patches | Why the patch stays faceted |
|---:|---:|---|
| 19,324 | 523 | Part of its outline is neither an arc about the axis, a line along the surface nor an ellipse (it meets another curved surface along a curve of higher order, as at a cross-hole, or its border is ragged and trimming it left too little) |
| 9,237 | 125 | An end meets neither a flat face square to the axis nor another surface about the same axis, and could not be closed as an end on facets (a sphere; a surface that comes up level with facets in the plane of its end; a surface that did not fit with such an end and was tried again without) |
| 898 | 11 | A round side of it meets a surface that does not end there |
| 736 | 3 | Its outline is not a set of simple loops |
| 736 | 32 | A flat face it rests on is not exactly on one of its corners |
| 647 | 8 | A round side of a torus or sphere meets facets and could not be closed (a sphere, or a torus that did not fit and was tried again without) |
| 603 | 39 | An end meets a surface about another axis |
| 582 | 11 | It meets another curved surface along a line |
| 890 | 34 | 7 other reasons |

In v0.5.4-preview the same 19 parts had 111,929 triangles in 1,190 such patches. A count of patches now includes the pieces a patch was cut into before the rest of it was drawn.

## What changed since v0.5.4-preview

- **A cylinder, cone or torus may end on facets.** It ends in its true circle where the STL's facets go on, and one thin flat face closes the gap between that circle and the facets' straight edges. A fillet is drawn up to a piece that cannot be drawn, and one such piece no longer takes the whole run of blends with it. See "The solid on the STL surface".
- **A torus is cut down to what can be drawn,** as a cylinder or cone was: a rounded rim that another rim runs into is drawn round the rest. Single triangles that stick out of a patch are now taken off until none is left.
- **A flat face whose holes touch at one point is one face.** The strict grouping gives such a region up, and all of it stayed facets: the four largest faces of arm, 358 triangles each.
- **A blend stands on its fillets.** A torus with no cylinder on its own axis takes its place from the fillets that end on it, so the long fillets between two such tori, round a slot for one, are drawn with them.
- **Nothing is risked for it.** A surface whose end on facets cannot be built is tried again without that end. If the solid cannot be built with such ends at all, it is the solid v0.5.4-preview built, and the report's `tier` ends in "none ending on facets".
- **Two holes that touch count as one boundary** in the check of a solid's topology (`volume_exact.py`), which is what they are. Where no holes touch, nothing changes: Direct planar and Volume first give the faces they gave.
- **Merging faces works on a copy** (`rebuild_kernel.merge_faces`). The kernel's merge was found to alter the shape it is given where it joins the pieces of a circle, and the splice hands it pieces that share their faces with the solid on the STL surface.
- **The report** counts the thin faces (`stages.on_mesh.ends_on_facets`), and the log has a line for them. Like the other counts by kind, it is taken as the faces are made. The last step then merges neighbours that lie in one plane, a thin face and a flat face beside it for one, so on the 19 real parts built on the STL surface the counts by kind add up to 166 more than the faces of the finished solids.
- **A fifth example,** `examples/example_s_bend_plate.stl`: a plate with a filleted top edge whose long side swings out in a free-form bend. Its five straight fillets come back as true cylinders, two of them ending where the facets of the bend go on, 181 faces in all (v0.5.4-preview: 276; Direct planar: 291). The portable smoke test checks it on the packaged EXE.

**Ten test shapes,** exported to STL as the tests export theirs and built on the STL surface. Each has a part that no simple surface describes, which stays faceted in both versions:

| Shape | Faces in v0.5.4-preview | Faces now | True curved faces now |
|---|---:|---:|---|
| Plate with a filleted top and a free-form bend in one side (the new example) | 276 | 181 | 5 cylinders (1 before) |
| Pin under a dome | 437 | 299 | 1 cylinder, 1 torus |
| Bore that opens in a free-form flare | 409 | 358 | 1 cylinder |
| Cone under a dome | 562 | 292 | 1 cone, 1 torus |
| Half-round groove that swings aside | 485 | 408 | 2 cylinders |
| Plate whose side goes round a bend and on in a free-form curve | 386 | 300 | 1 torus, 1 cylinder (1 cylinder before) |
| Bore with a rounded rim and a barrel-shaped wall | 1,047 | 168 | 2 tori |
| Two bores whose rounded rims run into one another | 2,860 | 1,251 | 2 cylinders, 1 torus |
| Boss with a rounded top edge on a turned free-form body | 1,048 | 297 | 1 torus |
| Two countersinks whose rims touch at one point | 484, and the STEP did not reopen as a valid solid | 383 | 2 cylinders |

None had a true curved face in v0.5.4-preview except where the table says so. Seven of these shapes are in the unit tests; the pin under a dome is built there a second and a third time, to check both ways back to the earlier solid.

**On the real parts** the 27 have 48,674 faces where v0.5.4-preview gave 86,483, and 784 true curved faces where it gave 571. arm, the largest, goes from 32,118 faces to 2,414: its sixteen rounded rims are tori and its four largest faces are single faces. No part has more faces than before. See "Measured results".

## Measured results of v0.5.4-preview

This section is the previous release, kept for comparison. Everything in it was produced by the packaged `FlatFaceFusion.exe` of v0.5.4-preview on 2026-12-06, at the default limits (0.1 mm, 150,000 triangles, 600 s), the fixtures three files at a time and the real parts two at a time: the same files, limits and pace as the run of v0.5.3-preview further down. The run folders, STEP files and `summary.csv` are under `release/verification/v0.5.4-preview/`.

| Set | Complete | Partial | Refused | In v0.5.3-preview |
|---|---:|---:|---:|---|
| 28 synthetic fixtures | 28 | 0 | 0 | 28 complete; every fixture takes the same route and has the same face count as before |
| 27 real parts | 27 | 0 | 0 | 27 complete, 0 partial |

The 27 real parts that v0.5.3-preview completed have **86,483 faces where it gave 87,733**, and 571 true curved faces where it gave 534.

| Route | Parts | Rebuilt faces | Direct planar faces for the same parts | True curved faces | In v0.5.3-preview |
|---|---:|---:|---:|---:|---|
| Sections | 4 | 291 | 1,179 | 130 | 4 parts, 291 faces, 130 true curved faces |
| Sections + local carving | 2 | 157 | 3,315 | 41 | 2 parts, 157 faces, 41 true curved faces |
| Whole-part carving | 2 | 186 | 2,615 | 8 | 2 parts, 186 faces, 8 true curved faces |
| Constructed body with STL surface spliced in | 1 | 255 | 535 | 4 | 1 part, 255 faces, 4 true curved faces |
| On the STL surface | 18 | 85,594 | 83,408 | 388 | 18 parts, 86,844 faces, 351 true curved faces |

- **The STL-surface route** gives 36% fewer faces than Direct planar on the 17 of its 18 parts for which Direct planar faces were counted (v0.5.3-preview: 34% fewer on the same 17), with 355 true cylinders, 32 true cones, 1 true torus and 0 true spheres among them. All 18 were built at the first attempt, and none needed a repair after the self-intersection check.
- **Blends drawn.** Compressed slider has 1 true torus and comes out as 164 faces (164 before).
- **Ellipses drawn.** 116 edges of true cylinders on 10 parts are ellipses, where a flat face cuts the cylinder at a slant or two fillets meet in a mitre: Magazine_body 34, trigger 28, arm 24, Magazine_body_200mm_1 12, Magazine_body_200mm_2 8, Left magazine 4, left magazine rear 3, left magazine front 1, Right magazine rear 1, Right magazine 1.
- **10 parts changed.** Left magazine 5,233 faces (5,500), Magazine_body_200mm_2 337 faces (578), Magazine_body_200mm_1 6,622 faces (6,849), left magazine rear 3,670 faces (3,853), Magazine_body 6,492 faces (6,633), left magazine front 3,996 faces (4,127), arm 32,118 faces (32,138), Right magazine rear 3,646 faces (3,661), Right magazine 5,230 faces (5,245), trigger 3,446 faces (3,456). The others are as they were.
- **No part that completes at the default limits has more faces than before.**
- **Named, but mostly not drawn yet.** Among the triangles recognition had left unnamed on these 18 parts, the search for blends names 24,070 as torus, 10,087 as cylinder, 5,587 as cone, 552 as sphere. The solids still keep 56,804 triangles as facets (57,917 before): a fillet becomes a true face only together with what it runs into at both ends, and on these parts most runs of fillets pass through a mitre, a slanted cut or a piece that is no simple surface.
- **Time.** 1,751 s for the 27 parts that v0.5.3-preview completed (1,940 s before), peak worker memory 1,579 MiB. Most of the difference is on Magazine_body_200mm_1 (339 s to 282 s), arm (437 s to 391 s), Magazine_body (207 s to 182 s): fewer faces take less time to check. Building the STL-surface solid, the search for blends included, takes 69 s on the slowest part, arm, which needs 391 s in all.

| Part | Triangles | Direct planar faces | Route | Rebuilt faces | True curved faces | Faces in v0.5.3-preview | Farthest from STL (mm) | Seconds | Seconds in v0.5.3-preview |
|---|---:|---:|---|---|---:|---:|---:|---:|---:|
| HP OfficeJet 9020 Tray Extension v1 | 262 | 69 | sections | 37 (33 plane, 4 cylinder) | 4 | 37 | 0.049 | 5 | 5 |
| Magazine_lock | 954 | 202 | sections | 24 (12 cylinder, 12 plane) | 12 | 24 | 0.0267 | 6 | 6 |
| i6-30x30n | 1,246 | 315 | sections | 75 (38 plane, 37 cylinder) | 37 | 75 | 0.0233 | 10 | 10 |
| i6-30x30l | 2,410 | 593 | sections | 155 (78 plane, 77 cylinder) | 77 | 155 | 0.0233 | 16 | 15 |
| Load mechanism | 2,732 | 1,190 | sections + local carving | 82 (65 plane, 17 cylinder) | 17 | 82 | 0.004 | 9 | 9 |
| Buckle | 4,902 | 2,125 | sections + local carving | 75 (51 plane, 24 cylinder) | 24 | 75 | 0.0836 | 11 | 12 |
| Picatinny Rail front | 1,838 | 1,187 | whole-part carving | 66 (62 plane, 4 cylinder) | 4 | 66 | 0.0039 | 36 | 36 |
| Picatinny Rail rear | 2,972 | 1,428 | whole-part carving | 120 (116 plane, 4 cylinder) | 4 | 120 | 0.0723 | 72 | 71 |
| pikatinirail_lang | 912 | 535 | constructed body with STL surface spliced in | 255 (251 plane, 4 cylinder) | 4 | 255 | 0.0123 | 26 | 32 |
| Hebel | 792 | 405 | on the STL surface | 243 (233 plane, 9 cylinder, 1 cone) | 10 | 243 | 0.0252 | 11 | 11 |
| pikatinirail | 982 | 426 | on the STL surface | 60 (55 plane, 5 cylinder) | 5 | 60 | 0.0091 | 20 | 25 |
| Hebelhalter | 2,572 | 1,448 | on the STL surface | 750 (732 plane, 18 cylinder) | 18 | 750 | 0.0089 | 17 | 17 |
| Magazine_body_200mm_2 | 4,162 | 1,675 | on the STL surface | 337 (306 plane, 26 cylinder, 5 cone) | 31 | 578 | 0.0219 | 42 | 58 |
| Picatinny Rail  v1 | 4,464 | 2,958 | on the STL surface | 178 (172 plane, 6 cylinder) | 6 | 178 | 0.0178 | 25 | 28 |
| trigger | 4,596 | 3,917 | on the STL surface | 3,446 (3,440 plane, 4 cylinder, 2 cone) | 6 | 3,456 | 0.0097 | 43 | 44 |
| washer | 7,192 | 3,962 | on the STL surface | 2,013 (2,009 plane, 2 cone, 2 cylinder) | 4 | 2,013 | 0.0021 | 32 | 33 |
| Right magazine front | 7,360 | 4,889 | on the STL surface | 4,030 (4,022 plane, 8 cylinder) | 8 | 4,030 | 0.0051 | 61 | 59 |
| left magazine front | 7,576 | 4,990 | on the STL surface | 3,996 (3,987 plane, 9 cylinder) | 9 | 4,127 | 0.0051 | 56 | 65 |
| Compressed slider | 8,020 | 3,977 | on the STL surface | 164 (156 plane, 6 cylinder, 1 torus, 1 cone) | 8 | 164 | 0.0034 | 22 | 25 |
| slide block | 9,788 | 8,302 | on the STL surface | 7,366 (7,359 plane, 7 cylinder) | 7 | 7,366 | 0.0026 | 87 | 88 |
| Right magazine rear | 10,782 | 5,075 | on the STL surface | 3,646 (3,617 plane, 28 cylinder, 1 cone) | 29 | 3,661 | 0.0096 | 81 | 82 |
| left magazine rear | 11,956 | 5,847 | on the STL surface | 3,670 (3,632 plane, 33 cylinder, 5 cone) | 38 | 3,853 | 0.0097 | 75 | 84 |
| Right magazine | 13,998 | 7,166 | on the STL surface | 5,230 (5,201 plane, 28 cylinder, 1 cone) | 29 | 5,245 | 0.0128 | 64 | 64 |
| Left magazine | 15,204 | 7,713 | on the STL surface | 5,233 (5,194 plane, 34 cylinder, 5 cone) | 39 | 5,500 | 0.0128 | 66 | 80 |
| Magazine_body_200mm_1 | 18,596 | 10,891 | on the STL surface | 6,622 (6,574 plane, 46 cylinder, 2 cone) | 48 | 6,849 | 0.0281 | 282 | 339 |
| Magazine_body | 21,068 | 9,767 | on the STL surface | 6,492 (6,406 plane, 79 cylinder, 7 cone) | 86 | 6,633 | 0.0406 | 182 | 207 |
| arm | 52,876 | not counted | on the STL surface | 32,118 (32,111 plane, 7 cylinder) | 7 | 32,138 | 0.0034 | 391 | 437 |

**What still stays faceted.** The 18 STL-surface solids keep 56,804 triangles as facets. The curved patches that could not be drawn, in whole or in part, hold 111,651 triangles in 1,187 patches (a patch that stays faceted also leaves its flat strips as faces of their own):

| Triangles | Patches | Why the patch stays faceted |
|---:|---:|---|
| 71,799 | 719 | Part of its outline is neither an arc about the axis, a line along the surface nor an ellipse (a ragged border with triangles that belong to no drawn face, a cross-hole, a curve of higher order) |
| 32,311 | 326 | An end meets neither a flat face square to the axis nor another surface about the same axis (what it runs into is not drawn, or has no name) |
| 3,693 | 25 | A round side of a torus or sphere meets facets (the fillet that should end there is not drawn) |
| 736 | 32 | A flat face it rests on is not exactly on one of its corners |
| 628 | 33 | An end meets a surface about another axis |
| 582 | 11 | It meets another curved surface along a line |
| 486 | 2 | Its outline is not a set of simple loops |
| 398 | 5 | A round side of it meets a surface that does not end there |
| 1,018 | 34 | 6 other reasons |

The first two rows are mostly consequences: a curved face needs every neighbour across an arc to be drawn too, so one piece that cannot be drawn leaves the faces beside it ending on facets.

## What changed since v0.5.3-preview

- **A cylinder may end in an ellipse:** where a flat face cuts it at a slant, and where it meets a cylinder of its own radius in a mitre, as two fillets do at a sharp corner. The ellipse is one exact edge, shared by both faces. See "The solid on the STL surface".
- **Nothing is risked for it.** A patch whose slanted end cannot be drawn exactly is tried once more without it, together with the patches fitted about the same axis, before anything is left faceted; a flat face that had given up a corner for it gets the corner back. Built without blends, the solid is also built without ellipses.
- **The report** counts the elliptical edges (`stages.on_mesh.elliptical_edges`), and the log has a line for them.
- **A fourth example,** `examples/example_mitred_block.stl`: a block with four filleted top edges that meet in mitres, and a hole drilled through it at an angle. It comes back as 11 faces, 5 of them true cylinders, with 6 elliptical edges and no facets left (v0.5.3-preview: 75 faces; Direct planar: 147). The portable smoke test checks it on the packaged EXE.

**Ten test shapes,** exported to STL as the tests export theirs and built on the STL surface as the unit test builds them, each come back with the faces of the CAD model (nine are in the unit test, the tenth is the new example). Built without ellipses, as in v0.5.3-preview, the five of them that were tried give 74 to 122 faces.

| Shape | Rebuilt faces |
|---|---|
| Hole through a slanted face | 7: 6 planes, 1 cylinder |
| Pin cut off at a slant | 8: 7 planes, 1 cylinder |
| Pin with a roof (two slanted faces) | 9: 8 planes, 1 cylinder |
| Rounded corners under a slanted top | 10: 6 planes, 4 cylinders |
| Hole across the edge of a chamfer | 8: 7 planes, 1 cylinder (the CAD model has the hole in two faces) |
| Block with four filleted top edges | 10: 6 planes, 4 cylinders |
| Pocket with sharp corners and a filleted floor | 15: 11 planes, 4 cylinders |
| Hexagon with filleted top edges | 14: 8 planes, 6 cylinders |
| L with filleted top edges, one mitre at an inner corner | 14: 8 planes, 6 cylinders |
| Block with four filleted top edges and a hole drilled at an angle (the new example) | 11: 6 planes, 5 cylinders |

Through the whole workflow, two of the ten are completed by a constructed route before the STL surface is tried, and that result is used, as in v0.5.3-preview: the hole through a slanted face comes out as 8 faces and the rounded wedge as 22, because carved places are not merged with their neighbours. See "Known limits".

**Why the gain on the real parts is small.** Few of the fillets that stay faceted were waiting for an ellipse: see the table of reasons under "Measured results". A mitre is drawn only when both fillets can be drawn. Most cylinder patches that are still faceted end on the facets of a piece that is not drawn, or have a ragged border with triangles that belong to no drawn face. A fillet that ends on facets is the next thing to draw: its true end circle and the chords of the facets beyond it do not meet, and no curve lies on both the cylinder and those facets.

## Measured results of v0.5.3-preview

This section is the previous release, kept for comparison. Everything in it was produced by the packaged `FlatFaceFusion.exe` of v0.5.3-preview on 2026-12-06, at the default limits (0.1 mm, 150,000 triangles, 600 s), the fixtures three files at a time and the real parts two at a time: the same files, limits and pace as the run of v0.5.2-preview further down. The run folders, STEP files and `summary.csv` are under `release/verification/v0.5.3-preview/`.

| Set | Complete | Partial | Refused | In v0.5.2-preview |
|---|---:|---:|---:|---|
| 28 synthetic fixtures | 28 | 0 | 0 | 28 complete. 1 fixture changed: all-edges-filleted is now 26 faces (12 cylinder, 8 sphere, 6 plane) on the STL surface, where it was 1,772 spliced. The others are as before |
| 27 real parts | 27 | 0 | 0 | 26 complete, 1 partial |

The 26 real parts that v0.5.2-preview completed have **55,595 faces where it gave 58,422**, and 528 true curved faces where it gave 518. The 27th, arm, was partial at the default limits in v0.5.2-preview and is complete now (see below).

| Route | Parts | Rebuilt faces | Direct planar faces for the same parts | True curved faces | In v0.5.2-preview |
|---|---:|---:|---:|---:|---|
| Sections | 4 | 291 | 1,179 | 130 | 4 parts, 291 faces, 130 true curved faces |
| Sections + local carving | 2 | 157 | 3,315 | 41 | 2 parts, 157 faces, 41 true curved faces |
| Whole-part carving | 2 | 186 | 2,615 | 8 | 2 parts, 186 faces, 8 true curved faces |
| Constructed body with STL surface spliced in | 1 | 255 | 535 | 4 | 1 part, 255 faces, 4 true curved faces |
| On the STL surface | 18 | 86,844 | 83,408 | 351 | 17 parts, 57,533 faces, 335 true curved faces |

- **The STL-surface route** gives 34% fewer faces than Direct planar on the 17 of its 18 parts for which Direct planar faces were counted (v0.5.2-preview: 31% fewer on its 17), with 318 true cylinders, 32 true cones, 1 true torus and 0 true spheres among them. All 18 were built at the first attempt, and none needed a repair after the self-intersection check.
- **Blends drawn.** Compressed slider has 1 true torus and comes out as 164 faces (2,944 before).
- **5 parts changed.** Compressed slider 164 faces (2,944), Magazine_body_200mm_1 6,849 faces (6,869), slide block 7,366 faces (7,379), Hebelhalter 750 faces (758), Magazine_body 6,633 faces (6,639). The others are as they were.
- **No part that completes at the default limits has more faces than before.**
- **Named, but mostly not drawn yet.** Among the triangles recognition had left unnamed on these 18 parts, the search for blends names 24,070 as torus, 10,087 as cylinder, 5,587 as cone, 552 as sphere. The solids still keep 57,917 triangles as facets (58,790 before, counting arm from its run with the longer limit): a fillet becomes a true face only together with what it runs into at both ends, and on these parts most runs of fillets pass through a mitre, a slanted cut or a piece that is no simple surface.
- **Time.** 1,503 s for the 26 parts that v0.5.2-preview completed (2,106 s before), peak worker memory 1,572 MiB. Most of the gain is on Magazine_body (501 s to 207 s), Magazine_body_200mm_1 (457 s to 339 s), Right magazine (105 s to 64 s), Compressed slider (61 s to 25 s), Left magazine (115 s to 80 s), Right magazine rear (106 s to 82 s), left magazine rear (108 s to 84 s): see "Faster" under what changed. Building the STL-surface solid, the search for blends included, takes 79 s on the slowest part, arm, which needs 437 s in all.

| Part | Triangles | Direct planar faces | Route | Rebuilt faces | True curved faces | Faces in v0.5.2-preview | Farthest from STL (mm) | Seconds | Seconds in v0.5.2-preview |
|---|---:|---:|---|---|---:|---:|---:|---:|---:|
| HP OfficeJet 9020 Tray Extension v1 | 262 | 69 | sections | 37 (33 plane, 4 cylinder) | 4 | 37 | 0.049 | 5 | 5 |
| Magazine_lock | 954 | 202 | sections | 24 (12 cylinder, 12 plane) | 12 | 24 | 0.0267 | 6 | 6 |
| i6-30x30n | 1,246 | 315 | sections | 75 (38 plane, 37 cylinder) | 37 | 75 | 0.0233 | 10 | 10 |
| i6-30x30l | 2,410 | 593 | sections | 155 (78 plane, 77 cylinder) | 77 | 155 | 0.0233 | 15 | 16 |
| Load mechanism | 2,732 | 1,190 | sections + local carving | 82 (65 plane, 17 cylinder) | 17 | 82 | 0.004 | 9 | 10 |
| Buckle | 4,902 | 2,125 | sections + local carving | 75 (51 plane, 24 cylinder) | 24 | 75 | 0.0836 | 12 | 15 |
| Picatinny Rail front | 1,838 | 1,187 | whole-part carving | 66 (62 plane, 4 cylinder) | 4 | 66 | 0.0039 | 36 | 38 |
| Picatinny Rail rear | 2,972 | 1,428 | whole-part carving | 120 (116 plane, 4 cylinder) | 4 | 120 | 0.0723 | 71 | 76 |
| pikatinirail_lang | 912 | 535 | constructed body with STL surface spliced in | 255 (251 plane, 4 cylinder) | 4 | 255 | 0.0123 | 32 | 28 |
| Hebel | 792 | 405 | on the STL surface | 243 (233 plane, 9 cylinder, 1 cone) | 10 | 243 | 0.0252 | 11 | 12 |
| pikatinirail | 982 | 426 | on the STL surface | 60 (55 plane, 5 cylinder) | 5 | 60 | 0.0091 | 25 | 22 |
| Hebelhalter | 2,572 | 1,448 | on the STL surface | 750 (732 plane, 18 cylinder) | 18 | 758 | 0.0089 | 17 | 19 |
| Magazine_body_200mm_2 | 4,162 | 1,675 | on the STL surface | 578 (553 plane, 20 cylinder, 5 cone) | 25 | 578 | 0.0219 | 58 | 55 |
| Picatinny Rail  v1 | 4,464 | 2,958 | on the STL surface | 178 (172 plane, 6 cylinder) | 6 | 178 | 0.0178 | 28 | 30 |
| trigger | 4,596 | 3,917 | on the STL surface | 3,456 (3,453 plane, 2 cone, 1 cylinder) | 3 | 3,456 | 0.0097 | 44 | 45 |
| washer | 7,192 | 3,962 | on the STL surface | 2,013 (2,009 plane, 2 cone, 2 cylinder) | 4 | 2,013 | 0.0021 | 33 | 34 |
| Right magazine front | 7,360 | 4,889 | on the STL surface | 4,030 (4,022 plane, 8 cylinder) | 8 | 4,030 | 0.0051 | 59 | 67 |
| left magazine front | 7,576 | 4,990 | on the STL surface | 4,127 (4,119 plane, 8 cylinder) | 8 | 4,127 | 0.0051 | 65 | 69 |
| Compressed slider | 8,020 | 3,977 | on the STL surface | 164 (156 plane, 6 cylinder, 1 torus, 1 cone) | 8 | 2,944 | 0.0034 | 25 | 61 |
| slide block | 9,788 | 8,302 | on the STL surface | 7,366 (7,359 plane, 7 cylinder) | 7 | 7,379 | 0.0026 | 88 | 98 |
| Right magazine rear | 10,782 | 5,075 | on the STL surface | 3,661 (3,633 plane, 27 cylinder, 1 cone) | 28 | 3,661 | 0.0096 | 82 | 106 |
| left magazine rear | 11,956 | 5,847 | on the STL surface | 3,853 (3,818 plane, 30 cylinder, 5 cone) | 35 | 3,853 | 0.0097 | 84 | 108 |
| Right magazine | 13,998 | 7,166 | on the STL surface | 5,245 (5,217 plane, 27 cylinder, 1 cone) | 28 | 5,245 | 0.0128 | 64 | 105 |
| Left magazine | 15,204 | 7,713 | on the STL surface | 5,500 (5,465 plane, 30 cylinder, 5 cone) | 35 | 5,500 | 0.0128 | 80 | 115 |
| Magazine_body_200mm_1 | 18,596 | 10,891 | on the STL surface | 6,849 (6,808 plane, 39 cylinder, 2 cone) | 41 | 6,869 | 0.0281 | 339 | 457 |
| Magazine_body | 21,068 | 9,767 | on the STL surface | 6,633 (6,557 plane, 69 cylinder, 7 cone) | 76 | 6,639 | 0.0406 | 207 | 501 |
| arm | 52,876 | not counted | on the STL surface | 32,138 (32,132 plane, 6 cylinder) | 6 | partial; 32,141 with the limit at 1,800 s | 0.0034 | 437 | 362 (partial); 751 with the limit at 1,800 s |

**What still stays faceted.** The 18 STL-surface solids keep 57,917 triangles as facets. The curved patches that could not be drawn, in whole or in part, hold 114,012 triangles in 1,208 patches (a patch that stays faceted also leaves its flat strips as faces of their own):

| Triangles | Patches | Why the patch stays faceted |
|---:|---:|---|
| 74,441 | 750 | Part of its outline is neither an arc about the axis nor a line along the surface (a mitre between fillets, a slanted cut, a cross-hole, a ragged edge) |
| 31,124 | 309 | An end meets neither a flat face square to the axis nor another surface about the same axis (what it runs into is not drawn, or has no name) |
| 3,813 | 27 | A round side of a torus or sphere meets facets (the fillet that should end there is not drawn) |
| 828 | 6 | Two walls along one side are not one plane |
| 806 | 33 | A flat face it rests on is not exactly on one of its corners |
| 612 | 31 | An end meets a surface about another axis |
| 582 | 11 | It meets another curved surface along a line |
| 486 | 2 | Its outline is not a set of simple loops |
| 1,320 | 39 | 7 other reasons |

The first two rows are mostly consequences: a curved face needs every neighbour across an arc to be drawn too, so one piece that cannot be drawn leaves the faces beside it ending on facets.

**arm now completes at the default limits.** It is the largest part (52,876 triangles). In v0.5.2-preview recognition took 291 s and the sections attempt 56 s there, so at the default 600 s the STL-surface route was not started, and with the limit raised to 1,800 s the part needed 751 s. Recognition now takes 50 s and the sections attempt 2 s, and the part completes in 437 s on the STL surface with 32,138 faces, among them 6 true cylinders (v0.5.2-preview: 32,141 faces). That is 73% of the default time limit on the build machine, so a slower computer may still need a longer limit.

## What changed since v0.5.2-preview

- **Blends are named** (`rebuild_blends.py`). Recognition gives a patch a name only when all of it is one surface, so a run of fillets stayed unnamed. For the solid on the STL surface, the cylinders, cones, tori and spheres among those triangles are now found piece by piece (see "The solid on the STL surface").
- **Tori and spheres are drawn** on the STL surface, and a fillet may end on one: the arc where they meet is shared by two faces that stand on different axes. The blends of one run get one radius, the torus or sphere is fitted first, and the fillet must then pass through the corners it set.
- **Seams and ragged patches.** A triangle on the seam between a fillet and a blend goes to the blend unless one of its edges runs along the fillet. Single triangles that stick out of a cylinder or cone patch are trimmed off, and a patch may keep the strips that are clear of a part of its outline that cannot be drawn.
- **Three safeguards** for the many more curved patches now tried. A flat face that gave up triangles at a corner that a curved patch had moved gets them back when that patch is not drawn after all. When the kernel rejects a flat face, the blends on it are withdrawn first, and only then everything curved that touches it. And if the solid cannot be built with blends, it is built without them, as v0.5.2-preview built it, before anything more is given up.
- **Counting edges.** A sphere face has an edge of no length at its pole. The check that a shell is one closed surface counted it as an edge, which made a sound solid with one such face look broken. It is no longer counted.
- **The report and the log** count true tori and spheres and say how many triangles the search for blends named. The per-surface area check knows the named blends, so a true torus is not counted as area on no recognised surface.
- **Faster on large parts, with the same results.** Slicing, the growing of flat regions and the search for cylinders read the mesh's arrays one triangle or one region at a time. `trimesh` marks a mesh as possibly changed whenever one of its own arrays is indexed, and then hashes the whole mesh again at the next read of its normals or areas. Once per triangle, that was most of the time the sections attempt took on a large part (about 380 of 430 s on Magazine_body) and most of the recognition time on arm. The arrays are now read once, as plain arrays. Only the times changed: run without the fix and with it, all 55 benchmark files give the same report and the same STEP file apart from its time of writing (`release/verification/v0.5.3-preview/speed-fix-equivalence.txt`). A regression test counts the hashes.
- **The splice gives way to the time limit.** Splicing refines a result that is already complete. It is now tried only while the time limit leaves room for it and for the final check after it; otherwise the solid on the STL surface is checked and published as it is, and the log says so.
- **A third example,** `examples/example_filleted_pocket.stl`: a pocket with rounded corners and a filleted floor, which comes back as 23 faces with 4 true tori.

## Measured results of v0.5.2-preview

This section is the previous release, kept for comparison. Everything in it was produced by the packaged `FlatFaceFusion.exe` of v0.5.2-preview on 2026-12-06, at the default limits (0.1 mm, 150,000 triangles, 600 s), the fixtures three files at a time and the real parts two at a time: the same files, limits and pace as the run of v0.5.1-preview further down. The run folders, STEP files and `summary.csv` are under `release/verification/v0.5.2-preview/`.

| Set | Complete | Partial | Refused | In v0.5.1-preview |
|---|---:|---:|---:|---|
| 28 synthetic fixtures | 28 | 0 | 0 | 28 complete; every fixture takes the same route and has the same face count as before |
| 27 real parts | 26 | 1 | 0 | 26 complete, 1 partial |

The 26 complete real parts have **58,422 faces where v0.5.1-preview gave 74,823**, and 518 true curved faces where it gave 252.

| Route | Parts | Rebuilt faces | Direct planar faces for the same parts | True curved faces | In v0.5.1-preview |
|---|---:|---:|---:|---:|---|
| Sections | 4 | 291 | 1,179 | 130 | 4 parts, 291 faces |
| Sections + local carving | 2 | 157 | 3,315 | 41 | 1 part, 75 faces |
| Whole-part carving | 2 | 186 | 2,615 | 8 | 2 parts, 186 faces |
| Constructed body with STL surface spliced in | 1 | 255 | 535 | 4 | 5 parts, 2,155 faces |
| On the STL surface | 17 | 57,533 | 83,408 | 335 | 14 parts, 72,116 faces, 15 true curved faces |

- **The STL-surface route** now gives 31% fewer faces than Direct planar on its 17 parts (v0.5.1-preview: 11% fewer on its 14), with 304 true cylinders and 31 true cones among them. All 17 were built with flat faces, cylinders and cones at the first attempt, and none needed a repair after the self-intersection check.
- **2 parts have no facets left.** Picatinny Rail v1 comes out as 178 faces (2,856 before) and pikatinirail comes out as 60 faces (158 before).
- **Large flat faces are single faces again.** The share of a part's area lying on no recognised surface fell on 15 of the 17 STL-surface parts: Hebelhalter from 31.4% to 1.1%, Compressed slider from 34.9% to 17.5%, washer from 42.8% to 29.7%, Magazine_body from 11.6% to 7.4%. On Magazine_body_200mm_2 it went from 1.3% to 1.8% as that part moved from the splice to this route, with 578 faces in place of 1,036. It was already zero on pikatinirail.
- **4 parts changed route.** Load mechanism is now complete from sections and local carving with 82 faces (255 spliced before), after the recognition change described under "What changed since v0.5.1-preview". Hebel, Magazine_body_200mm_2 and pikatinirail are now on the STL surface, because that solid has fewer faces than the spliced one.
- **No part that completes at the default limits has more faces than before.** Among the 14 parts that were already on the STL surface the smallest gain is on slide block (7,379 from 7,785), which is mostly blends.
- **Time.** 2,468 s for the 27 parts (2,502 s before), peak worker memory 978 MiB. Building the STL-surface solid takes 32 s on the largest complete part, Magazine_body; that part still needs 501 s, of which 354 s go into a sections attempt that fails.

| Part | Triangles | Direct planar faces | Route | Rebuilt faces | True curved faces | Faces in v0.5.1-preview | Farthest from STL (mm) | Seconds |
|---|---:|---:|---|---|---:|---:|---:|---:|
| HP OfficeJet 9020 Tray Extension v1 | 262 | 69 | sections | 37 (33 plane, 4 cylinder) | 4 | 37 | 0.049 | 5 |
| Magazine_lock | 954 | 202 | sections | 24 (12 cylinder, 12 plane) | 12 | 24 | 0.0267 | 6 |
| i6-30x30n | 1,246 | 315 | sections | 75 (38 plane, 37 cylinder) | 37 | 75 | 0.0233 | 10 |
| i6-30x30l | 2,410 | 593 | sections | 155 (78 plane, 77 cylinder) | 77 | 155 | 0.0233 | 16 |
| Load mechanism | 2,732 | 1,190 | sections + local carving | 82 (65 plane, 17 cylinder) | 17 | 255 (spliced) | 0.004 | 10 |
| Buckle | 4,902 | 2,125 | sections + local carving | 75 (51 plane, 24 cylinder) | 24 | 75 | 0.0836 | 15 |
| Picatinny Rail front | 1,838 | 1,187 | whole-part carving | 66 (62 plane, 4 cylinder) | 4 | 66 | 0.0039 | 38 |
| Picatinny Rail rear | 2,972 | 1,428 | whole-part carving | 120 (116 plane, 4 cylinder) | 4 | 120 | 0.0723 | 76 |
| pikatinirail_lang | 912 | 535 | constructed body with STL surface spliced in | 255 (251 plane, 4 cylinder) | 4 | 454 | 0.0123 | 28 |
| Hebel | 792 | 405 | on the STL surface | 243 (233 plane, 9 cylinder, 1 cone) | 10 | 252 (spliced) | 0.0252 | 12 |
| pikatinirail | 982 | 426 | on the STL surface | 60 (55 plane, 5 cylinder) | 5 | 158 (spliced) | 0.0091 | 22 |
| Hebelhalter | 2,572 | 1,448 | on the STL surface | 758 (741 plane, 17 cylinder) | 17 | 1,309 | 0.0089 | 19 |
| Magazine_body_200mm_2 | 4,162 | 1,675 | on the STL surface | 578 (553 plane, 20 cylinder, 5 cone) | 25 | 1,036 (spliced) | 0.0219 | 55 |
| Picatinny Rail  v1 | 4,464 | 2,958 | on the STL surface | 178 (172 plane, 6 cylinder) | 6 | 2,856 | 0.0178 | 30 |
| trigger | 4,596 | 3,917 | on the STL surface | 3,456 (3,453 plane, 2 cone, 1 cylinder) | 3 | 3,836 | 0.0097 | 45 |
| washer | 7,192 | 3,962 | on the STL surface | 2,013 (2,009 plane, 2 cone, 2 cylinder) | 4 | 3,649 | 0.0021 | 34 |
| Right magazine front | 7,360 | 4,889 | on the STL surface | 4,030 (4,022 plane, 8 cylinder) | 8 | 4,454 | 0.0051 | 67 |
| left magazine front | 7,576 | 4,990 | on the STL surface | 4,127 (4,119 plane, 8 cylinder) | 8 | 4,547 | 0.0051 | 69 |
| Compressed slider | 8,020 | 3,977 | on the STL surface | 2,944 (2,938 plane, 6 cylinder) | 6 | 3,223 | 0.0011 | 61 |
| slide block | 9,788 | 8,302 | on the STL surface | 7,379 (7,376 plane, 3 cylinder) | 3 | 7,785 | 0.0026 | 98 |
| Right magazine rear | 10,782 | 5,075 | on the STL surface | 3,661 (3,633 plane, 27 cylinder, 1 cone) | 28 | 4,287 | 0.0096 | 106 |
| left magazine rear | 11,956 | 5,847 | on the STL surface | 3,853 (3,818 plane, 30 cylinder, 5 cone) | 35 | 5,779 | 0.0097 | 108 |
| Right magazine | 13,998 | 7,166 | on the STL surface | 5,245 (5,217 plane, 27 cylinder, 1 cone) | 28 | 7,166 | 0.0128 | 105 |
| Left magazine | 15,204 | 7,713 | on the STL surface | 5,500 (5,465 plane, 30 cylinder, 5 cone) | 35 | 7,713 | 0.0128 | 115 |
| Magazine_body_200mm_1 | 18,596 | 10,891 | on the STL surface | 6,869 (6,829 plane, 38 cylinder, 2 cone) | 40 | 7,744 | 0.0281 | 457 |
| Magazine_body | 21,068 | 9,767 | on the STL surface | 6,639 (6,565 plane, 67 cylinder, 7 cone) | 74 | 7,768 | 0.0406 | 501 |
| arm | 52,876 | not counted | sections (partial) | 524 (514 plane, 10 cylinder) | 10 | 524 (partial) | 3.6134 | 362 |

**What still stays faceted.** The 17 STL-surface solids keep 42,156 triangles as facets:

| Triangles kept as facets | What recognition calls them |
|---:|---|
| 33,008 | Nothing: curved, but no surface was named. Much of this is fillets (tori round holes and rounded corners, and the short straight fillets between them); the rest is free-form |
| 7,816 | A recognised cylinder or cone whose outline could not be drawn exactly |
| 947 | A recognised sphere or torus, which this route does not draw yet |
| 385 | Flat |

A cylinder or cone that stays faceted also leaves its flat strips as faces of their own, so the patches that could not be drawn are larger than their share of the facets: 30,992 triangles in 482 patches, for these reasons:

| Triangles | Patches | Why the patch stays faceted |
|---:|---:|---|
| 17,451 | 323 | Part of its outline is neither an arc about the axis nor a line along the surface (a slanted cut, a cross-hole, a ragged edge against a blend) |
| 12,843 | 123 | An end meets neither a flat face square to the axis nor another cylinder or cone about the same axis (it ends on a fillet, a sphere or unrecognised triangles) |
| 313 | 19 | A wall beside it does not reach the cylinder |
| 208 | 4 | Its ends are not exactly parallel |
| 141 | 11 | A corner would have to move further than is allowed |
| 36 | 2 | One of its corners is held somewhere else by another surface |

The channels that carry the balls in the magazine parts are in the second row: each ends in a rounded blend.

**The one partial part** is still arm, for the same reason as before: recognition and the constructed attempts take about 352 s there, and at the default 600 s the STL-surface route is then not started, because it is only started when 6 ms per triangle are left. With the limit raised to 1,800 s it completes in 751 s on the STL surface with 32,141 faces, 6 of them true cylinders (v0.5.1-preview: 842 s, 31,844 flat faces). That is 297 faces more than before (0.9%). A tenth of this part is tori, tessellated in flat strips whose corners do not meet exactly; 9,381 triangles of such strips stay single here, where the earlier build could merge more of them in pairs. 12 of its cylinder patches end on tori and stay faceted.

## What changed since v0.5.1-preview

- **The solid on the STL surface is assembled directly and exactly** (see "The solid on the STL surface"). Flat regions are no longer dropped when one vertex does not fit, cylinders become true wherever their outline is arcs and lines, and cones are drawn.
- **Recognition.** The first guess of an axis for a curved patch was rough for a narrow band and for irregular triangles. A chamfer one strip wide fits a sphere as well as a cone and was named a sphere; a hole triangulated without regular strips was not named at all. Every guess is now refined on the vertex positions, a second guess is taken from the normals, and cylinder and cone are tried before sphere and torus.
- **The report** names how many flat faces, true cylinders and true cones the STL-surface solid has, how many triangles it keeps, and why recognised patches stayed faceted.

## Measured results of v0.5.1-preview

This section is an earlier release, kept for comparison. Everything in it was produced by the packaged `FlatFaceFusion.exe` of v0.5.1-preview on 2026-12-06, at the default limits (0.1 mm, 150,000 triangles, 600 s), the fixtures three files at a time and the real parts two at a time. The run folders, STEP files and `summary.csv` are under `release/verification/v0.5.1-preview/`.

| Set | Complete | Partial | Refused | In v0.5.0-preview |
|---|---:|---:|---:|---|
| 28 synthetic fixtures | 28 | 0 | 0 | 26 complete, 2 partial |
| 27 real parts (downloaded or exported models) | 26 | 1 | 0 | 7 complete, 13 partial, 7 refused |

**Synthetic fixtures.** 23 complete from sections alone, among them a sealed void, two separate bodies, and M4 and M8 threaded rods that each come out as 3 faces with a thread note. 3 complete with local carving: a countersink rebuilt with a true cone, a cross-drilled block and an L-bracket with a cross-hole. The two that were partial in v0.5.0 complete through the fallback. The box with every edge filleted has the STL surface spliced in where corner spheres meet edge fillets: 1,772 faces, 4 of them true cylinders. The block with two crossing bores of equal diameter is built on the STL surface: 466 faces, the same as Direct planar.

**Real parts**, by the route that produced the published solid:

| Route | Parts | Rebuilt faces | Direct planar faces for the same parts | True curved faces |
|---|---:|---:|---:|---:|
| Sections | 4 | 291 | 1,179 | 130 |
| Sections + local carving | 1 | 75 | 2,125 | 24 |
| Whole-part carving | 2 | 186 | 2,615 | 8 |
| Constructed body with STL surface spliced in | 5 | 2,155 | 4,231 | 75 |
| On the STL surface | 14 | 72,116 | 80,902 | 15 |

"Complete" covers a wide range, and the face count beside the Direct planar figure is the thing to read:

- The first three routes give few faces, nearly all of them true. These seven parts also completed in v0.5.0.
- The splice keeps the true faces of a body that was mostly right. Hebel comes out with 252 faces including 10 cylinders and a cone (405 with Direct planar), Load mechanism with 255 faces including 15 cylinders (1,190), and Magazine_body_200mm_2 with 1,036 faces including 38 cylinders and 5 cones (1,675).
- The STL-surface route is close to what Direct planar gives: valid and within 0.01 mm of the STL, but faceted, with about 11% fewer faces. A cylinder is true only where a hole or boss is a plain ring, which gave 15 across these 14 parts. In 5 of the 14 the ring step failed, because a flat face at the end of a ring could not be built with its true circle, and the part was built from flats and facets only.

| Part | Triangles | Direct planar faces | Outcome | Route | Rebuilt faces | True curved faces | Farthest from STL (mm) | Seconds |
|---|---:|---:|---|---|---|---:|---:|---:|
| HP OfficeJet 9020 Tray Extension v1 | 262 | 69 | complete | sections | 37 (33 plane, 4 cylinder) | 4 | 0.049 | 6 |
| Magazine_lock | 954 | 202 | complete | sections | 24 (12 cylinder, 12 plane) | 12 | 0.0267 | 5 |
| i6-30x30n | 1,246 | 315 | complete | sections | 75 (38 plane, 37 cylinder) | 37 | 0.0233 | 10 |
| i6-30x30l | 2,410 | 593 | complete | sections | 155 (78 plane, 77 cylinder) | 77 | 0.0233 | 16 |
| Buckle | 4,902 | 2,125 | complete | sections + local carving | 75 (51 plane, 24 cylinder) | 24 | 0.0836 | 13 |
| Picatinny Rail front | 1,838 | 1,187 | complete | whole-part carving | 66 (62 plane, 4 cylinder) | 4 | 0.0039 | 37 |
| Picatinny Rail rear | 2,972 | 1,428 | complete | whole-part carving | 120 (116 plane, 4 cylinder) | 4 | 0.0723 | 74 |
| Hebel | 792 | 405 | complete | constructed body with STL surface spliced in | 252 (241 plane, 10 cylinder, 1 cone) | 11 | 0.0252 | 11 |
| pikatinirail_lang | 912 | 535 | complete | constructed body with STL surface spliced in | 454 (452 plane, 2 cylinder) | 2 | 0.0123 | 13 |
| pikatinirail | 982 | 426 | complete | constructed body with STL surface spliced in | 158 (154 plane, 4 cylinder) | 4 | 0.0091 | 12 |
| Load mechanism | 2,732 | 1,190 | complete | constructed body with STL surface spliced in | 255 (240 plane, 15 cylinder) | 15 | 0.004 | 14 |
| Magazine_body_200mm_2 | 4,162 | 1,675 | complete | constructed body with STL surface spliced in | 1,036 (993 plane, 38 cylinder, 5 cone) | 43 | 0.0219 | 57 |
| Hebelhalter | 2,572 | 1,448 | complete | on the STL surface | 1,309 (1309 plane) | 0 | 0.0003 | 26 |
| Picatinny Rail  v1 | 4,464 | 2,958 | complete | on the STL surface | 2,856 (2850 plane, 6 cylinder) | 6 | 0.006 | 58 |
| trigger | 4,596 | 3,917 | complete | on the STL surface | 3,836 (3836 plane) | 0 | 0.0001 | 42 |
| washer | 7,192 | 3,962 | complete | on the STL surface | 3,649 (3649 plane) | 0 | 0.0001 | 45 |
| Right magazine front | 7,360 | 4,889 | complete | on the STL surface | 4,454 (4454 plane) | 0 | 0.0013 | 72 |
| left magazine front | 7,576 | 4,990 | complete | on the STL surface | 4,547 (4547 plane) | 0 | 0.0013 | 93 |
| Compressed slider | 8,020 | 3,977 | complete | on the STL surface | 3,223 (3220 plane, 3 cylinder) | 3 | 0.0011 | 57 |
| slide block | 9,788 | 8,302 | complete | on the STL surface | 7,785 (7785 plane) | 0 | 0.0009 | 90 |
| Right magazine rear | 10,782 | 5,075 | complete | on the STL surface | 4,287 (4285 plane, 2 cylinder) | 2 | 0.0057 | 104 |
| left magazine rear | 11,956 | 5,847 | complete | on the STL surface | 5,779 (5775 plane, 4 cylinder) | 4 | 0.0057 | 115 |
| Right magazine | 13,998 | 7,166 | complete | on the STL surface | 7,166 (7166 plane) | 0 | 0.001 | 114 |
| Left magazine | 15,204 | 7,713 | complete | on the STL surface | 7,713 (7713 plane) | 0 | 0.001 | 130 |
| Magazine_body_200mm_1 | 18,596 | 10,891 | complete | on the STL surface | 7,744 (7744 plane) | 0 | 0.0005 | 447 |
| Magazine_body | 21,068 | 9,767 | complete | on the STL surface | 7,768 (7768 plane) | 0 | 0.0005 | 487 |
| arm | 52,876 | not counted | partial | sections | 524 (514 plane, 10 cylinder) | 10 | 3.6134 | 352 |

"Direct planar faces" is what the established Direct planar workflow predicts for the same STL. "True curved faces" counts the cylinders, cones, spheres and tori in the solid. The 27 parts took 2,502 s in all; peak worker memory was 1,001 MiB. Magazine_body and Magazine_body_200mm_1 finish in 487 s and 447 s, so on a slower machine they would need a longer time limit.

**The one partial part** is arm (52,876 triangles in two separate bodies). Recognition and the constructed attempts take about 340 s there. The STL-surface route needs about 317 s for this many triangles, so it is not started inside the 600 s limit; the report says so, and the closest constructed body, 3.6 mm off in places, is kept as `partial.step`. With the limit raised to 1,800 s the packaged EXE completes it in 842 s as 31,844 flat faces (run folder `rebuild-arm-1800s`).

**What the area and overlay measurements show on these runs.**

- 27 of the 28 fixtures carry the STL's area on every recognised surface. The exception is the fully filleted box, where 22.6% of the area is spliced-in facets that lie on no recognised surface.
- Of the 7 real parts from the constructed routes, 5 balance fully and the Buckle at 99.4%. The seventh, the HP tray extension, balances at 83.8%: one large face is tilted by 0.06 degrees and the rebuild flattens most of it onto the neighbouring plane 0.1 mm away. Every sampled point is within 0.049 mm, so the distance check passes. The area check names the two planes involved, and the result is published with that warning.
- The 5 spliced parts balance at 98.6% to 100%.
- On the 14 parts on the STL surface, 4% to 43% of the area lies on no recognised surface. That is the faceted share, and the report names the largest recognised surfaces that stayed faceted, such as a 49.4 mm cylinder on Hebelhalter.
- As one total, area is a weak judge. Complete results change by at most 0.16%, and the partial arm by 1.6%, although only 9.5% of its area sits on the right surfaces. The overlay of the same result finds 2,358 mm3 of material missing and 749 mm3 extra, in 22 separate places.

**Thread sample plate (396,098 triangles, 30 tapped holes).** Not run again with this version. With v0.5.0-preview, run from source with raised limits (`--analyze --max-triangles 500000 --timeout-seconds 1500`), Analyze found all 30 threads, from M0.25 to M15. The thread search took 4 seconds; recognising the other surfaces took 8 minutes; peak memory was 530 MiB. Names are nearest matches: two different holes were both named M0.55, so at least one of the sub-millimetre names is off by a size. Building this plate was not attempted.

## What changed since v0.5.0-preview

**Two fallback routes** (steps 7 and 8 of "How it works"). v0.5.0 had only the three constructed routes, so a part they could not match was partial or refused. Of the two fallback solids the one with fewer faces is used, and on a tie the STL-surface solid. If a spliced solid fails the final check (its STEP does not reopen cleanly, or a face cannot be triangulated), the STL-surface solid is used instead and the report says what was set aside.

**Three more measurements**, described under "What is measured".

**What stopped the seven parts v0.5.0 refused:**

| Cause | Parts | Now |
|---|---|---|
| Slab levels were taken from single triangles. Faces meant to be coplanar that differ in the fourth decimal, or a face a few thousandths of a degree out of square, became a staircase of slabs 0.0001 mm thick, and the fused stack split into several solids. | six of the seven | Levels come from recognised flat faces, one per face |
| The kernel's face merge produced one face that its own check rejects. | Magazine_body_200mm_2 | The merge is undone for that group of faces only and repeated |
| Triangulating a solid for measuring left triangles inside it, and the validity check then judged those: a sound solid with four faces the mesher could not handle was reported invalid. | both rear halves | Measuring leaves the solid as it was |
| The extruded stack touches itself along edges. Each slab is extruded from one section taken inside it, so where the true outline changes within a slab (a ramp that starts flush with a step, a textured grip) neighbouring prisms meet edge to edge and four faces share an edge. The STLs themselves have no such contact. Left and Right magazine have 11 such edges at one level; Magazine_body_200mm_1 has 1,161 and Magazine_body 3,935, spread over a few levels. | Left magazine, Right magazine, Magazine_body, Magazine_body_200mm_1 | Fuse settings do not help, so these parts are built on the STL surface |

**Also changed:** among partial candidates the one with the smaller share of its surface beyond the limit is kept, where before the first of two equally bad ones was.

## Related projects looked at (December 2026)

Opened and read directly:

- [Stepifi](https://github.com/voron69-bit/Stepifi): a web front end to headless FreeCAD. One flat face per triangle, sewn, exactly coplanar faces merged. No curved-surface recognition and no validity check; its README says cylinders stay as triangles. Comparable to this project's Direct planar workflow, without the checks.
- [A fork of Stepifi, branch phase1-fixes](https://github.com/nledenyi/Stepifi/tree/phase1-fixes) (archived): planes and cylinders on OpenCascade. It never fuses pieces. Mesh vertices are moved onto the fitted surfaces and each region is built into one face on edges shared with its neighbours; anything that cannot be built validly falls back to facets, so a closed mesh always gives a valid solid.
- [mesh2cad](https://github.com/emirmrkaljevic/mesh2cad) (MIT): planes, cylinders, cones, spheres and constant-radius rounds for simple mechanical parts; writes STEP plus parametric CadQuery, OpenSCAD and FreeCAD scripts; a poor fit falls back to a faceted but valid solid and the report says so.
- [stlToSolid](https://github.com/Crypto69/stlToSolid): prismatic STEP solids aimed at Fusion 360, with a documented route for running generated scripts in Fusion.

Reported by a literature and forum search, not opened here: breptile and 2STEP-Converter (open source, planes and cylinders with a deviation report), FreeCAD's Detessellate and MeshRemodel add-ons, Fusion's paid Prismatic conversion, Geomagic Design X, QuickSurface, InStep, and Backflip's scan-to-CAD service.

The pattern the open tools share is a per-region fallback to facets: recognised regions become true faces, everything else stays faceted, and the solid is always valid. v0.5.0-preview lacked it; the two fallback routes of v0.5.1-preview add it. Building each recognised region directly into a face on the mesh's own edges, as the Stepifi fork does, is what v0.5.2-preview does for flat regions, cylinders and cones (see "The solid on the STL surface").

## Known limits

- **How much is true surface varies.** A result is complete when it is a valid solid within the deviation, whatever share of it is facets. A part with little that is recognisable comes out close to what Direct planar gives: valid and exact, but faceted. Read the face count beside the Direct planar figure.
- **Engraved or embossed lettering stays faceted.** Thousands of tiny flats make sections with thousands of lines that the kernel fails to fuse, so the part is rebuilt on the STL surface.
- **Stacks that touch themselves.** Where a ramp starts flush with a step, or across a textured grip, the extruded slabs meet edge to edge and the stack is not a valid solid. Such a part is rebuilt on the STL surface.
- **Slightly tilted faces are flattened.** A face within 0.1 degree of square to the extrusion direction is treated as a cap. The area check reports it; nothing repairs it yet.
- **Blends in the constructed routes.** Where fillets meet fillets (corner spheres, tori) the cut cells do not sort cleanly. Ball seats behave the same way. The constructed routes then fail there, and the part is built on the STL surface, where tori and corner spheres are drawn when their outlines allow it.
- **Crossing holes of equal diameter** eat each other's ruled strips and are often not recognised as cylinders, so they stay faceted. Where they are recognised, both are drawn whole up to the STL's straight edges where they cross: their crossing passes through two points at which the surfaces touch, and no exact curve is drawn there.
- **What stays faceted on the STL surface.** A recognised surface is drawn whole; what stays faceted is what no simple surface describes, and a few surfaces that are not drawn yet:
  - *Free-form surface:* fillets along an edge that is not a line or a circle, the short pieces that lead a fillet from one level to another, the blends where such fillets meet, lofted and sculpted faces, the walls of raised lettering. A stretch of it that the search for blends names as a torus, cylinder or sphere is drawn whole where the STL's facets lie within a fifth of the deviation of that surface; it is then an approximation of the designer's surface, within the deviation, and not the surface itself.
  - *A cone that reaches its own point,* and *a sphere whose outline passes over its pole:* the surface's parameters do not cover that point the way a face drawn whole needs. Such a surface is cut down to what can be drawn exactly, as before.
  - *A vertex with too little room.* Where a gap a surface would state is more than a quarter of the shortest edge beside it, the surface gives up its triangles at that vertex.
  - *Flat strips of a curved surface that stayed faceted.* Each strip is its own flat face, and where four strips meet in a point that is not exact one of them falls back to two triangles.
- **Edges that state a gap.** Where a surface is drawn whole on the STL's own straight edges, those edges and their vertices carry the gap as their tolerance, up to the STL's chord error. SolidCraft lists such edges as repaired when it opens the STEP; how Fusion shows them, and how they behave when a face is moved or offset, is not known. Near such an edge the true face and the facet beside it do not meet exactly: they are the gap apart.
- **Crossing curves are splines.** The edge two cylinders share is exact to a fifth of the kernel's tolerance, but it is a spline, not a curve with a name. How Fusion shows it, and whether it keeps the edge or works it out again when one of the two faces is moved, is not known.
- **Thin faces.** Every end on facets adds one flat face about as wide as the STL's own chord error, often a few thousandths of a millimetre, and its circle is drawn in as many pieces as the facets have edges there. These faces are valid and exact, but they are slivers: expect hairlines at the ends of such fillets, and expect them to stand in the way of an edit that would move the face beside them. How Fusion shows and edits them is not known.
- **The STL-surface solid is not the STL vertex for vertex.** Outline vertices are moved by up to 0.002 mm onto their planes and corners of curved faces by up to 0.005 mm, the vertices of facets along an end on facets are put 0.001 mm inside its circle, a true curved face sits up to the STL's own chord error away from its facets, near-parallel planes are made parallel, and the blends of one run get one radius. All of it is inside what the final check measures.
- **A constructed body that matches is used, even where the STL surface would give fewer faces.** The solid on the STL surface is built only when no constructed route completes. A rounded wedge is completed by local carving as 22 faces, because carved places are not merged with their neighbours; built on the STL surface it would have 10.
- **Sealed cavities** are not sewn by the fallback. A part with one that the constructed routes cannot match still comes out partial.
- **Large parts can need a longer time limit.** The STL-surface route is not started when it would not fit in the time left (it needs about 6 ms per triangle). The part is then partial and the log says how much time the route needs. The splice is left out on the same reckoning. Both reckonings were measured on the build machine, where the slowest of the 27 real parts (Magazine_body_200mm_1, 18,596 triangles) uses 62% of the default 600 s. On a computer much slower than that, such a part can be stopped at the limit with nothing published; raise the time limit and run it again.
- **Crowded places.** A difference box with more than 28 surfaces is not carved; the place is spliced in as facets instead.
- **Seams.** A carved or spliced place joins the body along faces that are not merged with their neighbours, so face counts are higher than a designer's model would have.
- **Blind or chamfered threaded holes.** A threaded hole that stops short, or has a lead-in chamfer, needs local carving, and a place with a thread in it is not carved. Expect such a part to fall back to the STL surface, where the thread stays as facets, or to come out partial. No test part covers this case yet.
- **Thread names** are the nearest ISO metric coarse or common fine size. Inch and other standards get the nearest metric name; the report's `metric_mismatch` shows how loose the match is.
- **The deviation cuts both ways.** A shape within the deviation of a cylinder becomes a cylinder (a 24-sided prism 20 mm across is within 0.1 mm of one), and detail shallower than the deviation, such as light engraving, can vanish from a result that still passes.
- **The referee samples.** Points are spaced at the larger of 0.25 mm and 0.6% of the part's diagonal, plus every vertex. It is strong evidence, not a proof.
- **Speed.** Recognition is plain Python. Simple parts take seconds, complex ones minutes.
- **No history in the STEP.** Faces are editable; sketches, constraints and features are not recovered into the STEP. The DXF and the Fusion script carry the sketches only for pure extrusion stacks.

## Not verified

- No rebuilt STEP has been opened in Fusion 360 or SolidCraft as part of this work. In particular, how Fusion shows, selects and edits the thin faces that close a surface on facets, the circles drawn in pieces beside them, a flat face whose holes touch at one point, the splines in which two cylinders cross, a cylinder with a hole in its side and the edges that state a gap where a surface is drawn whole is not known. SolidCraft opened a v0.5.5-preview part and listed 65 edges as repaired; this version has no such edge between flat faces, but every edge that states a gap is one it will list.
- The generated Fusion script was run in Fusion for four test parts only. For any other part it is only syntax-checked.
- The packaged build was tested on the build machine only, not in a clean offline Windows Sandbox.
- The thread sample plate (396,098 triangles) has not been run since v0.5.0-preview.

## Where the code is

| File | Role |
|---|---|
| `flatface/rebuild.py` | Routes, final check, report, command line, desktop worker entry |
| `flatface/rebuild_recognise.py` | Flats, cylinders, cones, spheres, tori; which triangle lies on what |
| `flatface/rebuild_threads.py` | Thread finder and metric naming |
| `flatface/rebuild_sections.py` | Slicing, sketch entities, extrusion, DXF and Fusion script |
| `flatface/rebuild_repair.py` | Local carving, whole-part carving and the splice |
| `flatface/rebuild_patches.py` | The solid on the STL surface: flat regions, cylinders, cones, tori and spheres as single faces, exact where their outline is, the curves in which cylinders cross, ends on facets closed by thin flat faces, the rest facets |
| `flatface/rebuild_blends.py` | Names the fillets and other blends recognition leaves unnamed, for the solid on the STL surface |
| `flatface/rebuild_kernel.py` | OpenCascade helpers, occupancy test, distance sampling, what edges that state a gap leave open |
| `flatface/rebuild_helper.py` | The helper process that builds the STL-surface route beside the others, started for one part or warm, and the binary hand-over of its solid |
| `flatface/helper_pool.py`, `flatface/worker_pool.py` | Warm helpers and warm workers for a run: one of each per part done at once, handed part after part, replaced when stopped or when they hold too much memory between parts |
| `flatface/stopping.py` | Stops a warm helper's solid at its next check once the worker no longer needs it |
| `flatface/native.py`, `native/` | The compiled kernels, in Rust (`scripts/build_native.py`): the blend and cylinder fits, the circle fit, distances to the STL, region outlines. `native.kernels` is None without them, or with FLATFACE_NATIVE=0, and the NumPy routes run |
| `flatface/rebuild_ledger.py` | Surface area, total and per recognised surface |
| `flatface/rebuild_overlap.py` | Overlay of the STL and the rebuilt solid on one grid |
| `flatface_rebuild_panel.py`, `flatface_rebuild_report.py` | Desktop settings panel; log and summary text |
| `tests/test_rebuild.py` | 53 regressions: recognition, each route including both fallbacks, the faces drawn on the STL surface (partial cylinders, cones, tangent walls, a face giving up one corner, fillets with the tori and spheres they run into, the naming of blends, cylinders that end in ellipses at slanted faces and mitres, cylinders that share the curve in which they cross, surfaces drawn whole up to the STL's straight edges, the solid as before where they cannot be and the order in which the self-check eases them, surfaces that end on facets and both ways back to the solid without such ends, a flat face whose holes touch), the splice giving way to the time limit, the mesh not being hashed again for every triangle, threads, units, refusals, the area and overlay measurements, command line, desktop worker, the routes side by side or in turn, a warm helper part after part, without a free one, and when it holds too much memory |
| `tests/test_native.py` | 8 checks: each compiled kernel against the route it stands in for, a cylinder refit from far off, the exact shortcuts against CadQuery and OpenCascade, and the same faces on three examples with or without the kernels |
| `tests/test_pools.py` | 6 checks: a warm worker gives what a worker started for each part gives, byte for byte; a stopped part, and a worker holding too much memory, each leave a fresh worker; each part reports its own peak memory; the STEP product is named after the part |
| `../experiments/displacement_surfaces/` | The experiments this engine was consolidated from, each with its question in the docstring |
