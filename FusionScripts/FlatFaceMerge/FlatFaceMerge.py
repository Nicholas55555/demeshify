"""Fusion 360 script: merge planar BRep face patches in a NEW direct-model doc.

For existing BRep solids only, NOT STL meshes. Non-destructive copy.
Place this folder in Fusion's Scripts and Add-ins -> Scripts list.
Autodesk Fusion is required to execute this script.
"""
import math
import traceback
from collections import deque
import adsk.core
import adsk.fusion

MAX_INPUT_FACES = 10000
MAX_MERGE_GROUPS = 5000
ANGLE_DEGREES = 0.06
PLANE_DISTANCE_MM = 0.002


def coords(point):
    return (point.x, point.y, point.z)


def dot(a, b):
    return sum(x*y for x, y in zip(a,b))


def face_info(face):
    plane = adsk.core.Plane.cast(face.geometry)
    if not plane:
        return None
    result, normal_obj = face.evaluator.getNormalAtPoint(face.pointOnFace)
    if not result:
        return None
    normal = coords(normal_obj)
    length = math.sqrt(dot(normal, normal))
    if length < 1e-12:
        return None
    normal = tuple(x/length for x in normal)
    reference = coords(plane.rootPoint)
    vertices = [coords(v.geometry) for v in face.vertices]
    return (normal, reference, vertices)


def detect_groups(body):
    """Make a snapshot before any geometry modification invalidates temp IDs."""
    faces = [body.faces.item(i) for i in range(body.faces.count)]
    info = [face_info(face) for face in faces]
    key_to_index = {f.tempId: i for i, f in enumerate(faces)}
    graph = [set() for _ in faces]
    for i, face in enumerate(faces):
        for edge in face.edges:
            for other in edge.faces:
                j = key_to_index.get(other.tempId)
                if j is not None and j != i:
                    graph[i].add(j)
    threshold = math.cos(math.radians(ANGLE_DEGREES))
    dist_cm = PLANE_DISTANCE_MM / 10.0   # Fusion API internal units are cm
    seen = set()
    groups = []
    # Large patches first, or an unexpected tiny facet can anchor a large region.
    for seed in sorted(range(len(faces)), key=lambda i: -faces[i].area):
        if seed in seen:
            continue
        seen.add(seed)
        if info[seed] is None:
            continue
        normal, anchor, _ = info[seed]
        queue = deque([seed])
        region = [seed]
        while queue:
            i = queue.popleft()
            for neighbor in graph[i]:
                if neighbor in seen or info[neighbor] is None:
                    continue
                n2, _, vertices = info[neighbor]
                if dot(normal, n2) < threshold:
                    continue
                if any(abs(dot(normal, tuple(p[k]-anchor[k] for k in range(3)))) > dist_cm
                       for p in vertices):
                    continue
                seen.add(neighbor)
                region.append(neighbor)
                queue.append(neighbor)
        if len(region) > 1:
            groups.append([faces[i].entityToken for i in region])
            if len(groups) > MAX_MERGE_GROUPS:
                raise RuntimeError('Exceeded group limit; too many candidate merges')
    return sorted(groups, key=len, reverse=True)


def run(context):
    ui = None
    try:
        app = adsk.core.Application.get()
        ui = app.userInterface
        src_design = adsk.fusion.Design.cast(app.activeProduct)
        if not src_design:
            ui.messageBox('Open a Fusion Design containing a BRep solid first.')
            return
        selection = ui.selectEntity('Select a SOLID body to merge (will be copied into a new document)', 'Bodies')
        if not selection:
            return
        source_body = adsk.fusion.BRepBody.cast(selection.entity)
        if not source_body or not source_body.isSolid:
            ui.messageBox('Please select a solid BRep body, not an STL mesh or surface body.')
            return
        if source_body.faces.count > MAX_INPUT_FACES:
            ui.messageBox(f'Body has {source_body.faces.count:,} faces; safe limit is '
                          f'{MAX_INPUT_FACES:,}. Use the standalone STL-to-STEP tool first.')
            return
        # Make a temporary copy while the original assembly/document is active.
        manager = adsk.fusion.TemporaryBRepManager.get()
        copy_body = manager.copy(source_body)
        if not copy_body:
            ui.messageBox('Fusion could not copy the selected solid. Original unchanged.')
            return
        # A NEW document is critical. Switching an existing design to direct
        # modeling would delete its feature timeline.
        new_document = app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType)
        target_design = adsk.fusion.Design.cast(app.activeProduct)
        target_design.designType = adsk.fusion.DesignTypes.DirectDesignType
        target_body = target_design.rootComponent.bRepBodies.add(copy_body)
        target_body.name = 'FlatFace - ' + source_body.name
        before = target_body.faces.count
        groups = detect_groups(target_body)
        merge = target_design.rootComponent.features.mergeFacesFeatures
        success = 0
        skipped = 0
        for tokens in groups:
            current = []
            for token in tokens:
                matches = target_design.findEntityByToken(token)
                if len(matches) != 1:
                    current = []
                    break
                face = adsk.fusion.BRepFace.cast(matches[0])
                if not face or not face.isValid:
                    current = []
                    break
                current.append(face)
            if len(current) < 2:
                skipped += 1
                continue
            try:
                merge_input = merge.createInput(current, False)
                if merge_input and merge.add(merge_input):
                    success += 1
                else:
                    skipped += 1
            except Exception:
                # The kernel rejects unsupported topology; keep those faces.
                skipped += 1
        ui.messageBox('FlatFace Merge complete in a NEW direct-modeling document.\n\n'
                      f'Faces before: {before:,}\nFaces after: {target_body.faces.count:,}\n'
                      f'Successful patch merges: {success:,}\nSkipped / rejected: {skipped:,}\n\n'
                      'Your original Fusion document and feature timeline remain unchanged.\n'
                      'Review the resulting shape before exporting STEP.')
    except Exception:
        if ui:
            ui.messageBox('FlatFace Merge stopped. Original document unchanged.\n\n' + traceback.format_exc())


def stop(context):
    pass
