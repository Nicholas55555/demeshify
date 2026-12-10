"""apply_hook.py <project root> [--check]

Merges "Merge smooth facet patches (experimental)" into the engine: copies flatface/grouping/ and
tests/test_grouping.py from this folder, and makes small anchored edits to flatface/rebuild.py,
flatface_rebuild_panel.py and flatface_rebuild_report.py. Every anchor must occur exactly once in its file, so edits
made there by others in the meantime are kept, and a missing or doubled anchor stops the merge before anything is
written. --check only reports whether every anchor is found. Running it twice is refused (the files already have
the setting).

Off by default: without --merge-smooth-patches (CLI) or the panel's box ticked, the options, the route and every
output are exactly as before.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

REBUILD = [
    ('add the time estimate',
     "SPLICE_SECONDS_PER_TRIANGLE = 0.006   # measured: the splice, comparing its result, and the final check after it\n",
     "SPLICE_SECONDS_PER_TRIANGLE = 0.006   # measured: the splice, comparing its result, and the final check after it\n"
     "GROUPING_SECONDS_PER_FACE = 0.08      # measured on 19 parts: merging smooth facet patches, at most 0.075 s per face\n"),
    ('add the CLI flag',
     "    return cli\n",
     "    cli.add_argument('--merge-smooth-patches', action='store_true', default=argparse.SUPPRESS,\n"
     "                     help='Experimental: make each smooth patch of facets left in an STL-surface result one fitted '\n"
     "                          'face with exact borders. In Fusion these faces are fixed geometry: they cannot be offset, '\n"
     "                          'and deleting a wall face can leave a wrong body (the report lists those). Big parts can '\n"
     "                          'need a higher --timeout-seconds. Off by default.')\n"
     "    return cli\n"),
    ('validate the option',
     "    inbox = options.get('helper_inbox')\n"
     "    if inbox is not None and (type(inbox) is not str or not Path(inbox).is_dir()):\n",
     "    if type(options.get('merge_smooth_patches', False)) is not bool:\n"
     "        raise ConversionError('Merge smooth facet patches must be on or off (true or false).')\n"
     "    inbox = options.get('helper_inbox')\n"
     "    if inbox is not None and (type(inbox) is not str or not Path(inbox).is_dir()):\n"),
    ('add the post-pass',
     "def _build(data, mesh, found, axis, options, source_path, helper=None):\n",
     '''def _grouping_note(stage):
    note = (f'Merged {stage["merged"]:,} smooth facet patch(es) into single faces (experimental): '
            f'{stage["faces_before"]:,} faces became {stage["faces_after"]:,}, {stage["new_faces"]:,} of them new fitted '
            f'faces and {stage["grown_faces"]:,} grown. In Fusion these faces are fixed geometry: offsetting one fails '
            f'and deleting some works')
    if stage.get('wall_faces_at_delete_risk'):
        note += (f', but deleting any of the {stage["wall_faces_at_delete_risk"]:,} wall face(s) listed in report.json '
                 '(stages, grouping, wall_faces) can leave a wrong body without an error')
    note += '.'
    if stage.get('fusion_split_estimate'):
        note += (f' Fusion may split about {stage["fusion_split_estimate"]:,} of them further along creases when it '
                 'opens the STEP.')
    return note


def _merge_smooth_patches(data, mesh, outcome, judged_by, limit, target, check):
    """Opt-in (--merge-smooth-patches): merge the smooth facet patches of the accepted STL-surface solid into single
    faces (flatface.grouping), then referee the merged solid exactly as the solid it came from. Returns the outcome
    to keep: the merged one when it passes the final check, else the one it was given."""
    from .grouping import GroupingTimeUp, merge_smooth_patches
    from .rebuild_kernel import compare, deviation_of

    stage = {}
    triangles, faces = len(mesh.faces), outcome['result']['faces']
    margin = max(30.0, ON_MESH_SECONDS_PER_TRIANGLE * triangles)        # the final check after it
    needed = GROUPING_SECONDS_PER_FACE * faces + margin
    left = data['_stop'] - monotonic()
    if left < needed:
        stage['left_alone'] = (f'it needs about {needed:.0f} s for a solid of {faces:,} faces and {max(left, 0):.0f} s '
                               'of the time limit were left; raise the time limit to let it run')
        data['stages']['grouping'] = stage
        return outcome
    try:
        solid = _read_step(outcome['payload'])
        merged, facts = _measure(data, 'rebuild_grouping', lambda: merge_smooth_patches(
            solid, mesh.vertices, mesh.faces, deadline=data['_stop'] - margin))
        stage.update(facts)
        if merged is not None and monotonic() > data['_stop'] - margin:
            stage['merged'] = 0                 # it ran into the time the final check needs: keep the solid from before
            raise GroupingTimeUp()
        if merged is not None:
            picture = _measure(data, 'rebuild_compare', lambda: compare(mesh, merged, judged_by, limit, target))
            attempt = _measure(data, 'rebuild_write', lambda: check((outcome['route'], merged, picture,
                                                                     deviation_of(picture))))
            if attempt['complete']:
                attempt['notes'].append(_grouping_note(stage))
                data['stages']['grouping'] = stage
                return attempt
            stage['set_aside'] = attempt['problem'] or 'it was not within the deviation limit'
    except GroupingTimeUp:
        stage['left_alone'] = 'the time limit came during the merge, so the result is the solid from before it'
    except Exception as exc:
        traceback.print_exc()
        stage['error'] = _reason(exc)
    data['stages']['grouping'] = stage
    return outcome


def _build(data, mesh, found, axis, options, source_path, helper=None):
'''),
    ('call the post-pass',
     "    outcome = attempts[-1] if attempts[-1]['complete'] else attempts[0]\n"
     "    route, is_complete = outcome['route'], outcome['complete']\n",
     "    outcome = attempts[-1] if attempts[-1]['complete'] else attempts[0]\n"
     "    route, is_complete = outcome['route'], outcome['complete']\n"
     "    if options.get('merge_smooth_patches') and is_complete and route in (ON_MESH, SPLICED):\n"
     "        outcome = _merge_smooth_patches(data, mesh, outcome, judging.get(route, found), limit, target, check)\n"
     "        route, is_complete = outcome['route'], outcome['complete']\n"),
]

PANEL = [
    ('add the hint',
     "        'where. Threads become plain cylinders and are listed with their nearest metric size.')\n",
     "        'where. Threads become plain cylinders and are listed with their nearest metric size.')\n"
     "MERGE_HINT = ('Off by default. Turns each smooth patch of facets left in an STL-surface result into one fitted '\n"
     "              'face with exact borders. In Fusion these faces are fixed geometry: they cannot be offset, and '\n"
     "              'deleting a wall face can leave a wrong body; the report lists those. Big parts can need a higher '\n"
     "              'time limit (Advanced).')\n"),
    ('add the variable',
     "        self.confirmed = tk.BooleanVar(self, value=False)\n",
     "        self.confirmed = tk.BooleanVar(self, value=False)\n"
     "        self.merge = tk.BooleanVar(self, value=False)\n"),
    ('add the box',
     "        self.advanced.grid(row=2, column=1, sticky='e', pady=(0, 4))\n",
     "        self.advanced.grid(row=2, column=1, sticky='e', pady=(0, 4))\n"
     "        self.merge_check = ttk.Checkbutton(self, text='Merge smooth facet patches (experimental)',\n"
     "                                           variable=self.merge)\n"
     "        self.merge_check.grid(row=3, column=0, columnspan=2, sticky='w', pady=(0, 2))\n"
     "        ttk.Label(self, text=MERGE_HINT, wraplength=575).grid(row=4, column=0, columnspan=2, sticky='w', pady=(0, 4))\n"),
    ('disable it while busy',
     "        for widget in (self.deviation_entry, self.acknowledge, self.advanced):\n",
     "        for widget in (self.deviation_entry, self.acknowledge, self.advanced, self.merge_check):\n"),
    ('name the options',
     "        return {\n            'method': 'rebuild',\n",
     "        options = {\n            'method': 'rebuild',\n"),
    ('pass the option only when on',
     "            'memory_mib': REBUILD_MEMORY_MIB,\n        }\n",
     "            'memory_mib': REBUILD_MEMORY_MIB,\n        }\n"
     "        if self.merge.get():\n"
     "            options['merge_smooth_patches'] = True\n"
     "        return options\n"),
]

REPORT = [
    ('add the report section',
     "    attempt = stages.get('constructed_attempt', {})\n",
     '''    grouping = stages.get('grouping', {})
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
'''),
    ('show the option',
     "    if report.get('last_stage'):\n",
     "    if options.get('merge_smooth_patches'):\n"
     "        lines.append('Merge smooth facet patches  on (experimental)')\n"
     "    if report.get('last_stage'):\n"),
]

FILES = [('flatface/rebuild.py', REBUILD), ('flatface_rebuild_panel.py', PANEL), ('flatface_rebuild_report.py', REPORT)]


def main():
    args = sys.argv[1:]
    check_only = '--check' in args
    args = [a for a in args if a != '--check']
    if len(args) != 1:
        raise SystemExit(__doc__.split('\n\n')[0])
    root = Path(args[0]).resolve()
    if not (root / 'flatface' / 'rebuild.py').is_file():
        raise SystemExit(f'{root} is not the project root (no flatface/rebuild.py)')
    texts, problems = {}, []
    for name, edits in FILES:
        with open(root / name, encoding='utf-8', newline='') as fh:       # byte-exact: keep the file's own line ends
            text = fh.read()
        eol = '\r\n' if '\r\n' in text else '\n'
        if 'merge_smooth_patches' in text or 'MERGE_HINT' in text:
            problems.append(f'{name}: already has the setting')
        for what, anchor, new in edits:
            anchor, new = anchor.replace('\n', eol), new.replace('\n', eol)
            count = text.count(anchor)
            if count != 1:
                problems.append(f'{name}: "{what}": anchor found {count} times')
            elif not check_only:
                text = text.replace(anchor, new)
        texts[name] = text
    if (root / 'flatface' / 'grouping').exists():
        problems.append('flatface/grouping/ exists already')
    if problems:
        print('not merged:\n  ' + '\n  '.join(problems))
        raise SystemExit(1)
    if check_only:
        print('every anchor found once; nothing written')
        return
    for name, _ in FILES:
        with open(root / name, 'w', encoding='utf-8', newline='') as fh:
            fh.write(texts[name])
        print('edited', name)
    eol = '\r\n' if b'\r\n' in (root / 'flatface' / 'rebuild.py').read_bytes() else '\n'
    (root / 'flatface' / 'grouping').mkdir()
    for path in sorted((HERE / 'flatface' / 'grouping').glob('*.py')):
        copy_text(path, root / 'flatface' / 'grouping' / path.name, eol)
    print('copied flatface/grouping/ (%d modules)' % len(list((root / 'flatface' / 'grouping').glob('*.py'))))
    copy_text(HERE / 'tests' / 'test_grouping.py', root / 'tests' / 'test_grouping.py', eol)
    print('copied tests/test_grouping.py')


def copy_text(source, target, eol):
    """Copy a text file with the project's line ends."""
    text = source.read_text(encoding='utf-8').replace('\r\n', '\n')
    with open(target, 'w', encoding='utf-8', newline='') as fh:
        fh.write(text.replace('\n', eol))


if __name__ == '__main__':
    main()
