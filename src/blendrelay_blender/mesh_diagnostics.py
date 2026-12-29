# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded, read-only mesh diagnostics for the objects one execute job created or reshaped.

Only the named objects are read, never the whole scene; the depsgraph is not evaluated, so
the base mesh is measured and modifiers are not. Work is capped by object count, element
count and time; whatever the caps leave out is listed and the report says it is incomplete.
Nothing is ever changed: the agent decides what to fix.
"""
import math
import time
from array import array
from collections import Counter

MAX_OBJECTS = 12
MAX_ELEMENTS = 120_000  # Vertices plus face corners read over one job.
MAX_SECONDS = 0.08
MAX_ISSUES = 8
MAX_SKIPPED = 5
MIN_AREA = 1e-12  # As modeling.MIN_AREA: a face this small has no area to render or shade.
MERGE_DISTANCE = 1e-5
MIN_VOLUME = 1e-12
SCOPE = 'base mesh of created or reshaped objects; modifiers not evaluated'
HINTS = {
    'empty_mesh': 'no geometry; fine only if it instances copies',
    'nonfinite_geometry': 'NaN or infinite coordinates; rebuild it',
    'zero_scale': 'an axis scaled to zero flattens it',
    'no_faces': 'vertices or edges only; renders nothing',
    'zero_area_faces': 'degenerate faces; merge by distance or rebuild',
    'overlapping_vertices': 'unmerged duplicate vertices; merge by distance if unintended',
    'loose_vertices': 'vertices in no face',
    'open_edges': 'holes or an open shell; fine for planes, cards and cloth',
    'non_manifold_edges': 'edges shared by 3+ faces, usually doubled faces',
    'inside_out': 'closed shell whose normals point inward; recalculate normals outside',
}


def analyse(co, loop_vertices, loop_edges, loop_starts, loop_totals, areas, mirrored=False):
    """{code: count} for one mesh from flat arrays (as foreach_get fills them). Pure Python, read-only.

    co: x, y, z per vertex; loop_vertices / loop_edges: per face corner; loop_starts /
    loop_totals / areas: per face. mirrored: the object's matrix flips handedness.
    """
    vertices = len(co) // 3
    if not vertices:
        return {'empty_mesh': 1}
    if not all(map(math.isfinite, co)):
        return {'nonfinite_geometry': 1}
    found = {}
    scale = 1 / MERGE_DISTANCE
    keys = set(zip(*(map(round, (c * scale for c in co[axis::3])) for axis in range(3))))
    if len(keys) < vertices:
        found['overlapping_vertices'] = vertices - len(keys)
    if not len(loop_starts):
        found['no_faces'] = vertices
        return found
    loose = vertices - len(set(loop_vertices))
    if loose:
        found['loose_vertices'] = loose
    flat = sum(1 for area in areas if area <= MIN_AREA)
    if flat:
        found['zero_area_faces'] = flat
    uses = Counter(loop_edges).values()
    open_edges = sum(1 for count in uses if count == 1)
    non_manifold = sum(1 for count in uses if count > 2)
    if open_edges:
        found['open_edges'] = open_edges
    if non_manifold:
        found['non_manifold_edges'] = non_manifold
    if not open_edges and not non_manifold and _signed_volume(co, loop_vertices, loop_starts, loop_totals) * (
            -1 if mirrored else 1) < -MIN_VOLUME:
        found['inside_out'] = 1
    return found


def _signed_volume(co, loop_vertices, loop_starts, loop_totals):
    """Six times the enclosed volume, positive when faces wind counter-clockwise seen from outside."""
    xs, ys, zs = co[0::3], co[1::3], co[2::3]
    total = 0.0
    for start, count in zip(loop_starts, loop_totals):
        a = loop_vertices[start]
        ax, ay, az = xs[a], ys[a], zs[a]
        for corner in range(start + 1, start + count - 1):
            b, c = loop_vertices[corner], loop_vertices[corner + 1]
            bx, by, bz, cx, cy, cz = xs[b], ys[b], zs[b], xs[c], ys[c], zs[c]
            total += ax * (by * cz - bz * cy) + ay * (bz * cx - bx * cz) + az * (bx * cy - by * cx)
    return total


def _read(mesh):
    """Flat arrays of one mesh through foreach_get; no evaluation and no change to the mesh."""
    vertices, loops, faces = len(mesh.vertices), len(mesh.loops), len(mesh.polygons)
    co = array('f', bytes(12 * vertices))
    mesh.vertices.foreach_get('co', co)
    loop_vertices, loop_edges = array('i', bytes(4 * loops)), array('i', bytes(4 * loops))
    mesh.loops.foreach_get('vertex_index', loop_vertices)
    mesh.loops.foreach_get('edge_index', loop_edges)
    starts, totals, areas = array('i', bytes(4 * faces)), array('i', bytes(4 * faces)), array('f', bytes(4 * faces))
    mesh.polygons.foreach_get('loop_start', starts)
    mesh.polygons.foreach_get('loop_total', totals)
    mesh.polygons.foreach_get('area', areas)
    return co, loop_vertices, loop_edges, starts, totals, areas


def diagnose(names, truncated=False, lookup=None, clock=time.perf_counter):
    """A compact report on the mesh objects among `names`, or None when there is none.

    `truncated` says the caller's list of names is itself cut short. `lookup` maps a name to
    its object (bpy.data.objects.get by default).
    """
    if lookup is None:
        import bpy
        lookup = bpy.data.objects.get
    started = clock()
    meshes, seen = [], set()
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        obj = lookup(name)
        if obj is not None and getattr(obj, 'type', None) == 'MESH' and getattr(obj, 'data', None) is not None:
            meshes.append(obj)
    if not meshes:
        return None
    issues, skipped, reasons, read = [], [], set(), set()
    checked, budget = 0, MAX_ELEMENTS
    for index, obj in enumerate(meshes):
        reason = ('object limit' if index >= MAX_OBJECTS else
                  'time limit' if clock() - started > MAX_SECONDS else None)
        if reason:
            skipped.extend(other.name for other in meshes[index:])
            reasons.add(reason)
            break
        if any(abs(value) < 1e-9 for value in obj.scale):
            issues.append({'object': obj.name, 'code': 'zero_scale', 'count': 1})
        mesh = obj.data
        if getattr(mesh, 'is_editmode', False):
            skipped.append(obj.name)
            reasons.add('edit mode')
            continue
        key = mesh.as_pointer() if hasattr(mesh, 'as_pointer') else id(mesh)
        try:
            mirrored = obj.matrix_world.to_3x3().determinant() < 0
        except Exception:
            mirrored = False
        key = (key, mirrored)  # Linked copies may reverse winding independently.
        if key in read:
            checked += 1  # A linked copy: its mesh was just measured.
            continue
        size = len(mesh.vertices) + len(mesh.loops)
        if size > budget:
            skipped.append(obj.name)
            reasons.add('size limit')
            continue
        budget -= size
        read.add(key)
        for code, count in analyse(*_read(mesh), mirrored=mirrored).items():
            issues.append({'object': obj.name, 'code': code, 'count': count})
        checked += 1
    shown = issues[:MAX_ISSUES]
    report = {'scope': SCOPE, 'checked': checked, 'complete': not skipped and not truncated, 'issues': shown}
    if len(issues) > len(shown):
        report['omitted_issues'] = len(issues) - len(shown)
    if shown:
        report['hints'] = {code: HINTS[code] for code in dict.fromkeys(item['code'] for item in shown)}
    if skipped:
        report.update(skipped=skipped[:MAX_SKIPPED], skipped_count=len(skipped), skipped_reason=sorted(reasons))
    if truncated:
        report['note'] = 'more objects changed than were tracked; check the rest with validate_mesh_selection(names=[...])'
    return report
