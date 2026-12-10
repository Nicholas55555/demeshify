# Demeshify

Turn triangle meshes back into CAD solids with real, editable faces.

> No triangles unless the shape really is a triangle.

Downloaded 3D models usually come as meshes such as STL files, where every flat face, hole and fillet has been cut into triangles. That makes them hard to edit in CAD. Demeshify finds the shapes the part was designed with and rebuilds it as a STEP solid made of those faces, so you can offset a face, delete a fillet or resize a hole as you would on a native model.

## How it works

1. Reads the mesh: STL today, with 3MF, OBJ and other formats planned.
2. Recognises flat faces, cylinders, cones, fillets and chamfers.
3. Rebuilds the solid from those surfaces, with faces meeting on exact edges.
4. Keeps triangles only where no shape fits, so the result is always a valid closed solid.
5. Writes STEP, which any CAD program can open. It is tested mainly with Autodesk Fusion.

In progress: snapping recognised shapes to exact design sizes, axes and tangencies, and rebuilding whole parts feature by feature, as a sharp base shape plus its fillets. On test parts this has gone from about 2,000 faces to about 100.

## Status

Early development. No code has been published here yet.
