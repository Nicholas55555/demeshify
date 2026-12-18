"""Plain-text summaries of a prototype rebuild report.

Shared by the desktop log, the command line and validation.txt. No Tk and no CAD imports.
"""

from __future__ import annotations

from collections import Counter

REBUILD_STAGE_NAMES = {
    'source_checksum': 'Checking the STL',
    'rebuild_load': 'Reading the STL',
    'rebuild_threads': 'Looking for threads',
    'rebuild_recognise': 'Recognising planes, cylinders and other surfaces',
    'rebuild_direct_baseline': 'Counting the faces Direct planar would make',
    'rebuild_sections': 'Building the body from cross-sections',
    'rebuild_compare': 'Measuring the rebuilt solid against the STL',
    'rebuild_repair': 'Carving the places the sections missed',
    'rebuild_whole': 'Carving the whole part with the surfaces found',
    'rebuild_on_mesh': "Rebuilding on the STL's own surface",
    'rebuild_splice': 'Splicing the STL surface into the places that did not match',
    'rebuild_write': 'Checking and saving the STEP',
    'reduce': 'Reducing faces',
}

NORMAL_RESULT = 'result-normal.step'         # the engine's own file beside a reduced one (Reduce faces further)

_KIND_WORDS = {'planes': ('plane', 'planes'), 'cylinders': ('cylinder', 'cylinders'), 'cones': ('cone', 'cones'),
               'spheres': ('sphere', 'spheres'), 'tori': ('torus', 'tori'), 'threads': ('thread', 'threads')}


def _count(number, words):
    return f'{number:,} {words[0] if number == 1 else words[1]}'


def _thread_line(threads):
    tally = Counter((thread['designation'], thread['kind'].split(' ')[0]) for thread in threads)
    parts = [f'{count} x {name} ({kind})' for (name, kind), count in sorted(tally.items())]
    return ('Threads found: ' + ', '.join(parts) + '. Each is rebuilt as a plain cylinder; '
            're-apply the thread in CAD (sizes are the nearest ISO metric match).')


def format_rebuild_report(report):
    """Summarise what was measured. Nothing here infers acceptance from files on disk."""
    stages = report.get('stages', {})
    source = stages.get('source', {})
    if 'triangles' in source:
        line = f'Source: {source["triangles"]:,} STL triangles'
        if source.get('size_mm'):
            line += ', ' + ' x '.join(f'{value:g}' for value in source['size_mm']) + ' mm'
        if source.get('volume_mm3') is not None:
            line += f', {source["volume_mm3"]:,.7g} cubic mm'
        if source.get('shells', 1) != 1:
            line += f', {source["shells"]} shells'
        yield line

    recognition = stages.get('recognition', {})
    surfaces = recognition.get('surfaces')
    if surfaces:
        named = [_count(surfaces[key], words) for key, words in _KIND_WORDS.items()
                 if key != 'threads' and surfaces.get(key)]
        line = 'Recognised: ' + (', '.join(named) if named else 'no simple surfaces')
        share = recognition.get('area_percent', {})
        if share.get('unnamed'):
            line += f' ({share["unnamed"]:g}% of the surface area is curved in a way this prototype does not name)'
        yield line
    if recognition.get('threads'):
        yield _thread_line(recognition['threads'])
    if recognition.get('extrusion_share_percent') is not None:
        axis = recognition.get('extrusion_axis') or ()
        direction = '(' + ', '.join(f'{value:g}' for value in axis) + ')'
        yield (f'{recognition["extrusion_share_percent"]:g}% of the surface is caps and walls along {direction}.')
    for line in recognition.get('outlook', ()):
        yield str(line)

    sections = stages.get('sections', {})
    if 'slabs' in sections:
        pieces = ', '.join(f'{count:,} {name}{"" if count == 1 else "s"}'
                           for name, count in sorted(sections.get('sketch_entities', {}).items()))
        yield (f'Sections: {sections["slabs"]} slab(s) ({pieces}), '
               f'{sections["max_deviation_mm"]:g} mm from the STL at most')
    elif sections.get('error'):
        yield f'Sections could not build a body: {sections["error"]}'

    repair = stages.get('repair', {})
    if repair:
        if repair.get('skipped'):
            yield f'Local carving skipped: {repair["skipped"]}'
        else:
            outcomes = repair.get('outcomes', {})
            line = f'Local carving: {outcomes.get("carved", 0)} place(s) carved'
            reasons = repair.get('left_alone_because', {})
            if reasons:
                line += '; left alone: ' + ', '.join(f'{count} x {reason}' for reason, count in reasons.items())
            if repair.get('max_deviation_mm') is not None:
                line += f'; {repair["max_deviation_mm"]:g} mm from the STL at most afterwards'
            if repair.get('undone'):
                line += f' (undone: {repair["undone"]})'
            yield line

    whole = stages.get('whole_carve', {})
    if whole.get('left_alone'):
        yield f'Whole-part carve not used: {whole["left_alone"]}.'
    elif whole.get('error'):
        yield f'Whole-part carve failed: {whole["error"]}'
    elif 'cells' in whole:
        yield (f'Whole-part carve: {whole["tools"]} surfaces cut the stock into {whole["cells"]:,} cells, '
               f'{whole["cells_kept"]:,} kept; {whole.get("max_deviation_mm", 0):g} mm from the STL at most')

    on_mesh = stages.get('on_mesh', {})
    if on_mesh.get('left_alone'):
        yield f'STL-surface route not used: {on_mesh["left_alone"]}.'
    elif on_mesh.get('error'):
        yield f'STL-surface route failed: {on_mesh["error"]}'
    elif 'flat_faces' in on_mesh:
        blends = ''.join(f', {on_mesh[key]:,} true {name}' for key, name in (('torus_faces', 'tori'), ('sphere_faces', 'sphere(s)'))
                         if on_mesh.get(key))
        yield (f'On the STL surface: {on_mesh["flat_faces"]:,} flat faces, {on_mesh.get("cylinder_faces", 0):,} true '
               f'cylinder(s), {on_mesh.get("cone_faces", 0):,} true cone(s){blends}, {on_mesh["triangle_faces"]:,} triangles kept '
               f'as facets; {on_mesh["max_deviation_mm"]:g} mm from the STL at most')
        named = on_mesh.get('triangles_named_as_blends') or {}
        if named:
            yield ('  Named among the triangles recognition had left unnamed: '
                   + ', '.join(f'{count:,} on {kind} surfaces' for kind, count in sorted(named.items(), key=lambda item: -item[1])) + '.')
        if on_mesh.get('stray_triangles_gathered'):
            yield (f'  {on_mesh["stray_triangles_gathered"]:,} triangle(s) beside a cylinder or cone lie on it and were taken into '
                   'it, though recognition had not given them to it.')
        if on_mesh.get('elliptical_edges'):
            yield (f'  {on_mesh["elliptical_edges"]:,} edge(s) of true cylinders are ellipses: where a flat face cuts the '
                   'cylinder at a slant, or two fillets meet in a mitre.')
        if on_mesh.get('drawn_whole_on_straight_edges'):
            yield (f'  {on_mesh["drawn_whole_on_straight_edges"]:,} true face(s) are drawn whole although part of their '
                   f'outline is no exact curve: there they end on the straight edges of what lies beyond, '
                   f'{on_mesh.get("edges_stating_a_gap", 0):,} edge(s) in all, each with the gap it has to the true '
                   f'surface as its tolerance (at most {on_mesh.get("largest_stated_gap_mm", 0.0):.4f} mm).')
        if on_mesh.get('crossing_edges'):
            yield (f'  {on_mesh["crossing_edges"]:,} edge(s) follow the curve in which two true cylinders cross: a hole drilled '
                   'into a bore, a rounded corner that runs up into a channel.')
        if on_mesh.get('ends_on_facets'):
            yield (f'  {on_mesh["ends_on_facets"]:,} thin flat face(s) close true surfaces where facets go on beyond them: the '
                   'surface ends in its circle there, and the thin face lies between that circle and the straight edges of the facets.')
        left = on_mesh.get('curved_patches_left_faceted') or {}
        if left:
            reason, count = max(left.items(), key=lambda item: item[1])
            yield (f'  {sum(left.values()):,} curved patch(es) that were recognised stayed faceted, in whole or in part, because '
                   f'their outline could not be drawn exactly; most often ({count:,}): {reason}.')
    spliced = stages.get('splice', {})
    if spliced.get('error'):
        yield f'Splice failed: {spliced["error"]}'
    elif spliced.get('left_alone'):
        yield f'Splice not tried: {spliced["left_alone"]}.'
    elif 'places' in spliced:
        yield (f'Splice: STL surface put into {spliced["places"]} place(s) of the {spliced["base"]} body '
               f'({spliced["base_samples_beyond_limit_percent"]:g}% of its samples were off); '
               f'{spliced["faces"]:,} faces, {spliced["max_deviation_mm"]:g} mm from the STL at most')
    grouping = stages.get('grouping', {})
    if grouping.get('left_alone'):
        yield f'Merging smooth facet patches not used: {grouping["left_alone"]}.'
    elif grouping.get('error'):
        yield f'Merging smooth facet patches failed, so the result is the solid from before it: {grouping["error"]}'
    elif grouping.get('set_aside'):
        yield f'Merged solid set aside at the final check ({grouping["set_aside"]}); the result is the solid from before it.'
    elif grouping.get('merged'):
        yield (f'Smooth facet patches merged (experimental): {grouping["merged"]:,} of {grouping["patches"]:,}, '
               f'{grouping["faces_before"]:,} -> {grouping["faces_after"]:,} faces; the new faces lie within '
               f'{grouping.get("face_to_stl_max_mm") or 0:.4f} mm of the STL triangles')
    elif 'patches' in grouping:
        yield f'Merging smooth facet patches: none of {grouping["patches"]:,} patch(es) could be merged.'
    attempt = stages.get('constructed_attempt', {})
    if attempt:
        yield (f'Closest constructed body ({attempt["route"]}, {attempt["max_deviation_mm"]:g} mm off) is kept as '
               'constructed-attempt.step for inspection.')

    result = stages.get('result', {})
    if result:
        kinds = ', '.join(f'{count:,} {kind}' for kind, count in
                          sorted(result.get('face_kinds', {}).items(), key=lambda item: -item[1]))
        yield (f'Rebuilt solid ({result["route"]}): {result["faces"]:,} faces ({kinds}); '
               f'at most {result["max_deviation_mm"]:g} mm from the STL (limit {result["deviation_limit_mm"]:g} mm); '
               f'volume {result["volume_change_percent"]:+.4f}%')
        area = result.get('surface_area') or {}
        if area.get('total_area_change_percent') is not None:
            line = (f'Surface area: total {area["total_area_change_percent"]:+.3f}% against what the STL calls for; '
                    f'{area["surfaces_balanced"]:,} of {area["surfaces"]:,} recognised surfaces have the right area '
                    f'({area["balanced_area_percent"]:g}% of the area)')
            if area.get('rebuilt_area_on_no_recognised_surface_percent'):
                line += (f'; {area["rebuilt_area_on_no_recognised_surface_percent"]:g}% of the rebuilt area '
                         'lies on no recognised surface')
            yield line
            for gap in area.get('largest_gaps', ())[:3]:
                yield (f'  area gap: {gap["surface"]}: {gap["rebuilt_mm2"]:g} mm2 rebuilt where the STL has '
                       f'{gap["expected_mm2"]:g} mm2')
        elif area.get('skipped'):
            yield f'Surface area check skipped: {area["skipped"]}'
        overlay = result.get('volume_overlay') or {}
        if overlay.get('coinciding_percent') is not None:
            yield (f'Overlay: {overlay["coinciding_percent"]:g}% of the two volumes coincide; '
                   f'{overlay["missing_material_mm3"]:g} mm3 of the STL is missing from the rebuilt solid and '
                   f'{overlay["extra_material_mm3"]:g} mm3 is extra (sampled every {overlay["grid_pitch_mm"]:g} mm)')
            for place in overlay.get('largest_differences', ())[:3]:
                if place['volume_mm3'] >= 0.01 * max(overlay['missing_material_mm3'] + overlay['extra_material_mm3'], 1e-9):
                    centre = ', '.join(f'{value:g}' for value in place['centre_mm'])
                    extent = ' x '.join(f'{value:g}' for value in place['size_mm'])
                    yield f'  {place["kind"]}: {place["volume_mm3"]:g} mm3 around ({centre}), within {extent} mm'
        elif overlay.get('skipped'):
            yield f'Overlay check skipped: {overlay["skipped"]}'
        engine = stages.get('reduce', {}).get('engine_result') or {}
        if engine:
            kinds = ', '.join(f'{count:,} {kind}' for kind, count in
                              sorted(engine.get('face_kinds', {}).items(), key=lambda item: -item[1]))
            yield (f'Engine result before the reduction ({engine.get("route", "")}): {engine.get("faces", 0):,} faces '
                   f'({kinds}), kept as {NORMAL_RESULT}')
        if result.get('direct_planar_faces') is not None:
            yield f'Direct planar would make {result["direct_planar_faces"]:,} faces from this STL.'
    elif recognition.get('direct_planar_faces') is not None:
        yield f'Direct planar would make {recognition["direct_planar_faces"]:,} faces from this STL.'

    status = report.get('status')
    if status == 'diagnostics_only' and result:
        yield ('PARTIAL RESULT, not published: the solid differs from the STL by more than the limit'
               + (f' ({result["samples_beyond_limit_percent"]:g}% of the STL samples are off)'
                  if result.get('samples_beyond_limit_percent') is not None else '')
               + '. It is kept in the diagnostics folder as partial.step so you can inspect it.')
    for name in ('sections-dxf', 'fusion-script'):
        entry = report.get('artifacts', {}).get(name)
        if entry:
            label = 'Section sketch (DXF)' if name == 'sections-dxf' else 'Fusion 360 script (not run in Fusion)'
            yield f'{label}: {entry["path"]}'
    for warning in report.get('warnings', ()):
        yield str(warning)
    if report.get('error'):
        yield str(report['error'])
    metrics = []
    elapsed = report.get('process_elapsed_seconds', report.get('worker_elapsed_seconds'))
    memory = report.get('worker_peak_working_set_bytes') or report.get('parent_observed_peak_bytes')
    if elapsed is not None:
        metrics.append(f'{elapsed:.2f} seconds')
    if memory is not None:
        metrics.append(f'{memory / 1024**2:,.0f} MiB peak working set')
    if metrics:
        yield 'Worker: ' + ', '.join(metrics)


def rebuild_summary_lines(report):
    """The text of validation.txt for a rebuild run."""
    source = report.get('source', {})
    options = report.get('options', {})
    lines = [
        'Demeshify prototype rebuild',
        '',
        f'Outcome  {report.get("status", "")}',
        f'Source  {source.get("path", "")}',
        f'Source units  {source.get("units", "")}',
    ]
    if source.get('sha256'):
        lines.append(f'Source SHA-256  {source["sha256"]}')
    if options.get('max_deviation_mm') is not None:
        lines.append(f'Deviation limit in mm  {options["max_deviation_mm"]}')
    if options.get('merge_smooth_patches'):
        lines.append('Merge smooth facet patches  on (experimental)')
    if options.get('reduce_faces'):
        lines.append('Reduce faces further  on (experimental)')
    if report.get('last_stage'):
        lines.append(f'Last stage  {REBUILD_STAGE_NAMES.get(report["last_stage"], report["last_stage"])}')
    if report.get('accepted_step'):
        lines.append(f'Accepted STEP artifact  {report["accepted_step"]}')
    lines.append('')
    lines.extend(format_rebuild_report(report))
    if report.get('publication'):
        publication = report['publication']
        lines += ['', f'STEP publication  {publication["status"]}', f'STEP destination  {publication["destination"]}']
        if publication.get('error'):
            lines.append(f'STEP publication error  {publication["error"]}')
    if report.get('artifacts'):
        lines += ['', 'Artifacts']
        for entry in report['artifacts'].values():
            lines.append(f'  {entry["path"]}  SHA-256 {entry.get("sha256", "unavailable")}')
    lines += ['', 'This mode is a prototype. Compare the result with the STL before relying on it.',
              'See report.json for stage timings and the details behind each line.']
    return lines
