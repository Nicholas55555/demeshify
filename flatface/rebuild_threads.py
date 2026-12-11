"""Find modelled threads in an STL and read off their size (prototype rebuild engine).

A modelled thread is thousands of triangles lying on a few screw surfaces. Every one of those
surfaces is unchanged by the same screwing motion, so one fit over a connected curved patch
gives the thread's axis and pitch. The test is strict about what it calls a thread:

  * the patch must wind at least one and a half times round its axis
  * its normals must fit a screw clearly better than they fit a plain turning motion
  * its depth must be a sensible fraction of its pitch

Each thread is reported with pitch, hand, crest and root diameters, length and the nearest ISO
metric designation. The rebuild replaces it with a plain cylinder and says which thread to
re-apply in CAD.
"""
from __future__ import annotations

import math

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from .rebuild_recognise import outline, screw_motion

MIN_CLUSTER_TRIANGLES = 120

# ISO 261 coarse pitches, then the common fine ones
METRIC_COARSE = {0.25: 0.075, 0.3: 0.08, 0.35: 0.09, 0.4: 0.1, 0.45: 0.1, 0.5: 0.125, 0.55: 0.125, 0.6: 0.15,
                 0.7: 0.175, 0.8: 0.2, 0.9: 0.225, 1: 0.25, 1.1: 0.25, 1.2: 0.25, 1.4: 0.3, 1.6: 0.35, 1.8: 0.35,
                 2: 0.4, 2.2: 0.45, 2.5: 0.45, 3: 0.5, 3.5: 0.6, 4: 0.7, 4.5: 0.75, 5: 0.8, 5.5: 0.5, 6: 1.0, 7: 1.0,
                 8: 1.25, 9: 1.25, 10: 1.5, 11: 1.5, 12: 1.75, 14: 2.0, 15: 1.5, 16: 2.0, 17: 1.5, 18: 2.5, 20: 2.5,
                 22: 2.5, 24: 3.0, 27: 3.0, 30: 3.5, 36: 4.0, 42: 4.5, 48: 5.0, 56: 5.5, 64: 6.0}
METRIC_FINE = {8: (1.0, 0.75), 10: (1.25, 1.0, 0.75), 12: (1.5, 1.25, 1.0), 14: (1.5, 1.25), 16: (1.5, 1.0),
               18: (2.0, 1.5), 20: (2.0, 1.5), 22: (2.0, 1.5), 24: (2.0, 1.5), 27: (2.0,), 30: (2.0, 1.5),
               36: (3.0, 2.0), 42: (3.0, 2.0), 48: (3.0, 2.0)}


def curved_clusters(mesh, minimum=MIN_CLUSTER_TRIANGLES):
    """Connected groups of triangles that are not part of any sizeable flat face, largest first.

    Flat faces are found by bucketing each triangle's plane, which is fast on large meshes. What is
    left - thread flanks, rounded roots, fillets, lettering edges - is grouped by shared edges, so
    each threaded hole or stud comes out as its own cluster, separated by the flat faces around it.
    """
    normals, areas = mesh.face_normals, mesh.area_faces
    offsets = np.einsum('ij,ij->i', normals, mesh.triangles_center)
    keys = np.c_[np.round(normals, 3), np.round(offsets, 2)]
    _, bucket = np.unique(keys, axis=0, return_inverse=True)
    bucket = bucket.ravel()
    bucket_area = np.bincount(bucket, weights=areas)
    bucket_count = np.bincount(bucket)
    flat = (bucket_count[bucket] >= 6) & (bucket_area[bucket] >= max(0.5, 2e-4 * float(areas.sum())))
    pairs = mesh.face_adjacency
    pairs = pairs[~flat[pairs].any(axis=1)]
    count = len(mesh.faces)
    graph = coo_matrix((np.ones(len(pairs), dtype=bool), (pairs[:, 0], pairs[:, 1])), shape=(count, count))
    _, label = connected_components(graph, directed=False)
    label[flat] = -1
    if not (label >= 0).any():
        return [], flat
    sizes = np.bincount(label[label >= 0], minlength=label.max() + 1)
    order = np.argsort(-sizes)
    return [np.flatnonzero(label == index) for index in order if sizes[index] >= minimum], flat


def robust_screw(points, normals, weights, rounds=6):
    """Screw-motion fit that drops triangles which do not belong (end chamfers, run-outs, caps)."""
    keep = np.ones(len(points), dtype=bool)
    motion = None
    for _ in range(rounds):
        motion = screw_motion(points[keep], normals[keep], weights[keep])
        offset = points - motion['point']
        velocity = np.cross(motion['axis'], offset) + motion['axis'] * motion['pitch'] / (2 * math.pi)
        sine = np.abs((normals * velocity).sum(axis=1)) / np.maximum(np.linalg.norm(velocity, axis=1), 1e-12)
        limit = max(0.03, 3 * float(np.median(sine[keep])))
        again = sine <= limit
        if again.sum() < 0.3 * len(points) or np.array_equal(again, keep):
            break
        keep = again
    return motion, keep


def turning_only_rms(points, normals, weights, motion):
    """How well the triangles fit a plain rotation about the same axis (a thread fits it badly)."""
    offset = points - motion['point']
    velocity = np.cross(motion['axis'], offset)
    speed = np.maximum(np.linalg.norm(velocity, axis=1), 1e-12)
    sine = np.abs((normals * velocity).sum(axis=1)) / speed
    return math.sqrt(float(np.average(sine ** 2, weights=weights)))


def nearest_metric(diameter, pitch):
    """Closest ISO metric size to a measured crest diameter and pitch, and how far off it is."""
    best = None
    for nominal, coarse in METRIC_COARSE.items():
        for candidate in (coarse, *METRIC_FINE.get(nominal, ())):
            score = abs(diameter - nominal) / nominal + abs(pitch - candidate) / candidate
            if best is None or score < best[0]:
                name = f'M{nominal:g}' if candidate == coarse else f'M{nominal:g}x{candidate:g}'
                best = (score, name, nominal, candidate)
    return {'name': best[1], 'nominal_mm': best[2], 'pitch_mm': best[3], 'mismatch': round(best[0], 3)}


def find_threads(mesh):
    """Threads in a mesh, each with its triangles (key 'faces') and the screw motion it follows."""
    areas, normals, centres = mesh.area_faces, mesh.face_normals, mesh.triangles_center
    candidates, threads = [], []
    clusters, _ = curved_clusters(mesh)
    for cluster in clusters:
        try:
            motion, fits = robust_screw(centres[cluster], normals[cluster], areas[cluster])
        except (np.linalg.LinAlgError, ValueError, ZeroDivisionError):
            continue
        members = cluster[fits]
        if not len(members) or not all(np.isfinite(motion[key]).all() for key in ('axis', 'point', 'pitch', 'rms')):
            continue
        points = mesh.vertices[np.unique(mesh.faces[members])]
        along, away = outline(points, motion)
        # Whatever else sits inside the thread's own envelope belongs to the thread too: facets whose
        # normals fit the screw poorly (run-outs, slivers at the corners of the profile) and flat crests
        # or roots, which line up turn after turn and so looked like part of a flat face above.
        slack = 0.02 * max(abs(motion['pitch']), 1e-6)
        offset = mesh.vertices - motion['point']
        vertex_along = offset @ motion['axis']
        vertex_away = np.linalg.norm(offset - np.outer(vertex_along, motion['axis']), axis=1)
        enclosed = ((vertex_away >= away.min() - slack) & (vertex_away <= away.max() + slack)
                    & (vertex_along >= along.min() - slack) & (vertex_along <= along.max() + slack))
        members = np.union1d(members, np.flatnonzero(enclosed[mesh.faces].all(axis=1)))
        radial = centres[members] - motion['point']
        radial -= np.outer(radial @ motion['axis'], motion['axis'])
        outward = float(np.average(np.einsum('ij,ij->i', normals[members], radial), weights=areas[members]))
        length = float(along.max() - along.min())
        pitch = abs(motion['pitch'])
        turning = turning_only_rms(centres[members], normals[members], areas[members], motion)
        entry = {'triangles': int(len(members)), 'area_mm2': round(float(areas[members].sum()), 2),
                 'screw_fit': round(motion['rms'], 4), 'turning_fit': round(turning, 4),
                 'pitch_mm': round(pitch, 4), 'hand': 'right' if motion['pitch'] > 0 else 'left',
                 'inner_diameter_mm': round(2 * float(away.min()), 3), 'outer_diameter_mm': round(2 * float(away.max()), 3),
                 'length_mm': round(length, 3), 'turns': round(length / pitch, 2) if pitch > 1e-9 else 0.0,
                 'axis': [round(float(x), 4) for x in motion['axis']],
                 'axis_point': [round(float(x), 3) for x in motion['point']],
                 'kind': 'external (stud or bolt)' if outward > 0 else 'internal (tapped hole)', 'faces': members}
        depth = (entry['outer_diameter_mm'] - entry['inner_diameter_mm']) / 2
        if (motion['rms'] < 0.08 and turning > 2.5 * motion['rms'] and turning > 0.02
                and entry['turns'] >= 1.5 and 0.2 <= depth / max(pitch, 1e-9) <= 1.2):
            candidates.append(entry)
    # flanks, crest and root of one thread are separate patches about one axis: gather them
    for entry in candidates:
        home = next((t for t in threads
                     if abs(np.dot(t['axis'], entry['axis'])) > 0.999
                     and abs(t['pitch_mm'] - entry['pitch_mm']) < 0.05 * entry['pitch_mm']
                     and np.linalg.norm(np.cross(np.subtract(t['axis_point'], entry['axis_point']), entry['axis']))
                     < 0.05 * entry['outer_diameter_mm']), None)
        if home is None:
            threads.append({**entry, 'patches': 1})
        else:
            home.update(faces=np.union1d(home['faces'], entry['faces']),
                        area_mm2=round(home['area_mm2'] + entry['area_mm2'], 2),
                        inner_diameter_mm=min(home['inner_diameter_mm'], entry['inner_diameter_mm']),
                        outer_diameter_mm=max(home['outer_diameter_mm'], entry['outer_diameter_mm']),
                        length_mm=max(home['length_mm'], entry['length_mm']), patches=home['patches'] + 1)
    taken = np.zeros(len(mesh.faces), dtype=bool)
    for thread in threads:                  # a triangle belongs to one thread only
        thread['faces'] = thread['faces'][~taken[thread['faces']]]
        taken[thread['faces']] = True
        thread['triangles'] = int(len(thread['faces']))
        thread['turns'] = round(thread['length_mm'] / thread['pitch_mm'], 2)
        thread['nearest_metric'] = nearest_metric(thread['outer_diameter_mm'], thread['pitch_mm'])
    return [thread for thread in threads if thread['triangles']]


def describe(thread):
    """The facts about one thread that a person needs to re-apply it in CAD."""
    return {'designation': thread['nearest_metric']['name'], 'kind': thread['kind'], 'hand': thread['hand'],
            'pitch_mm': thread['pitch_mm'], 'crest_diameter_mm': thread['outer_diameter_mm'],
            'root_diameter_mm': thread['inner_diameter_mm'], 'length_mm': thread['length_mm'],
            'turns': thread['turns'], 'metric_mismatch': thread['nearest_metric']['mismatch'],
            'triangles': int(len(thread['faces']))}
