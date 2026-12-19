"""Assembly validation for generated models, exposed to generated Python as ``br.validate_model``.

Only the listed objects are measured, by their evaluated world axis-aligned bounding boxes
(modifiers included). Boxes approximate shapes: a passing gap means the boxes meet as asked
on that axis while overlapping across the other two, not that the meshes touch. The call is
read-only unless repair=True, which only translates the upper item of failed gap constraints
along each constraint's axis: all moves are planned first, applied with one scene update,
measured again, and rolled back together on any mismatch. Nothing is resized, deleted or
re-meshed. Malformed input raises ValueError before anything is measured or changed.
"""
import math
import bpy
from mathutils import Vector
from . import modeling as m

MAX_OBJECTS = 256
MAX_GAPS = 512
MAX_ISSUES = 20
MAX_GEOMETRY = 250_000  # Evaluated vertices plus faces read by geometry=True, over all objects.
METHOD = 'evaluated world axis-aligned bounding boxes; approximate, not a mesh contact test'
AXES = 'XYZ'
_FIXABLE = {'penetration', 'too_close', 'floating'}
_GEOMETRY_TYPES = {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META'}


def _r(value):
    return round(value, 6)


def _label(value, what):
    if isinstance(value, str):
        if len(value) > 256 or not value.strip():
            raise ValueError(f'{what} must be a non-empty object name up to 256 characters')
        return value
    if isinstance(value, bpy.types.Object):
        try:
            return value.name
        except ReferenceError:
            raise ValueError(f'{what} refers to a deleted object') from None
    raise ValueError(f'{what} must be an object name or object, not {type(value).__name__}')


def _sequence(value, what):
    if isinstance(value, (str, bytes, dict, bpy.types.Object)) or not isinstance(value, (list, tuple)):
        raise ValueError(f'{what} must be a list')
    return value


# ── Input ─────────────────────────────────────────────────────────────────────

def _parse_objects(objects):
    _sequence(objects, 'objects (object names or objects)')
    if not 1 <= len(objects) <= MAX_OBJECTS:
        raise ValueError(f'objects must list from 1 to {MAX_OBJECTS} components')
    scene = bpy.context.scene
    labels, found, missing = [], {}, {}
    for i, value in enumerate(objects):
        label = _label(value, f'objects[{i}]')
        if label in found or label in missing:
            raise ValueError(f'objects lists "{label}" twice')
        obj = scene.objects.get(label)
        if obj is None or (isinstance(value, bpy.types.Object) and obj != value):
            missing[label] = f'not in the current scene "{scene.name}"'
        else:
            found[label] = obj
        labels.append(label)
    return labels, found, missing


def _parse_dimensions(dimensions, labels):
    if dimensions is None:
        return {}
    if not isinstance(dimensions, dict):
        raise ValueError('dimensions must be a dict of name -> (x, y, z) world sizes')
    result = {}
    for key, value in dimensions.items():
        label = _label(key, 'a dimensions key')
        if label not in labels:
            raise ValueError(f'dimensions names "{label}", which is not in objects; list every component it checks')
        if label in result:
            raise ValueError(f'dimensions gives "{label}" twice')
        if isinstance(value, (str, bytes, dict)) or not isinstance(value, (list, tuple)) or len(value) != 3:
            raise ValueError(f'dimensions["{label}"] must be three sizes (x, y, z); use None to skip an axis')
        sizes = []
        for axis, size in zip(AXES, value):
            if size is not None:
                size = m._number(size, f'dimensions["{label}"] {axis}')
                if size < 0:
                    raise ValueError(f'dimensions["{label}"] {axis} must not be negative')
            sizes.append(size)
        if all(size is None for size in sizes):
            raise ValueError(f'dimensions["{label}"] skips every axis')
        result[label] = sizes
    return result


def _parse_gaps(gaps, labels):
    if gaps is None:
        return []
    _sequence(gaps, 'gaps (of (lower, upper, axis, gap))')
    if len(gaps) > MAX_GAPS:
        raise ValueError(f'at most {MAX_GAPS} gaps')
    rules, seen = [], set()
    for i, item in enumerate(gaps):
        if isinstance(item, (str, bytes, dict)) or not isinstance(item, (list, tuple)) or len(item) != 4:
            raise ValueError(f'gaps[{i}] must be (lower_name, upper_name, axis, gap)')
        lower, upper = _label(item[0], f'gaps[{i}] lower'), _label(item[1], f'gaps[{i}] upper')
        for label in (lower, upper):
            if label not in labels:
                raise ValueError(f'gaps[{i}] names "{label}", which is not in objects; list every component it checks')
        if lower == upper:
            raise ValueError(f'gaps[{i}] relates "{lower}" to itself')
        axis = item[2]
        if not isinstance(axis, str) or axis.upper() not in ('X', 'Y', 'Z'):
            raise ValueError(f"gaps[{i}] axis must be 'X', 'Y' or 'Z', not {axis!r}")
        a = AXES.index(axis.upper())
        gap = m._number(item[3], f'gaps[{i}] gap')
        if gap < 0:
            raise ValueError(f'gaps[{i}] gap must not be negative: penetration is never requested')
        if (lower, upper, a) in seen:
            raise ValueError(f'gaps lists "{lower}" -> "{upper}" on {AXES[a]} twice')
        seen.add((lower, upper, a))
        rules.append({'lower': lower, 'upper': upper, 'axis': a, 'gap': gap})
    return rules


# ── Measurement ───────────────────────────────────────────────────────────────

def _measure(labels, found, *, update=True):
    """label -> (low, high) or None, and label -> reason it has no box. One update, one depsgraph."""
    if update:
        bpy.context.view_layer.update()
    bounded = [label for label in labels if label in found and found[label].type not in m._NO_BOUNDS]
    boxes, reasons = {}, {}
    for label, (low, high) in zip(bounded, m._bounds_of([found[label] for label in bounded])):
        if all(math.isfinite(v) for v in (*low, *high)):
            boxes[label] = (low, high)
        else:
            reasons[label] = 'its transform or geometry has non-finite values'
    for label in labels:
        if label in found and label not in boxes and label not in reasons:
            reasons[label] = f'a {found[label].type.lower()} has no bounding box'
    return boxes, reasons


def _check(labels, missing, dims, rules, boxes, reasons, tolerance):
    """Issues in a fixed order (missing, unmeasurable, dimensions, gaps); sets rule['state']."""
    issues = [{'code': 'missing', 'object': label, 'reason': reason, 'hint': 'create it or correct the name'}
              for label, reason in missing.items()]
    referenced = set(dims) | {r['lower'] for r in rules} | {r['upper'] for r in rules}
    issues += [{'code': 'unmeasurable', 'object': label, 'reason': reason}
               for label, reason in reasons.items() if label in referenced or 'non-finite' in reason]
    for label, sizes in dims.items():
        if label not in boxes:
            continue
        low, high = boxes[label]
        for a, want in enumerate(sizes):
            size = high[a] - low[a]
            if want is not None and abs(size - want) > tolerance:
                issues.append({'code': 'dimension', 'object': label, 'axis': AXES[a], 'measured': _r(size),
                               'desired': _r(want), 'hint': 'rebuild or rescale it; validate_model never resizes'})
    for rule in rules:
        lower, upper, a, gap = rule['lower'], rule['upper'], rule['axis'], rule['gap']
        if lower not in boxes or upper not in boxes:
            rule['state'] = 'unmeasurable'  # The missing or unmeasurable part is reported above.
            continue
        lo, up = boxes[lower], boxes[upper]
        measured = up[0][a] - lo[1][a]
        tol = tolerance
        rule['measured'] = measured
        base = {'lower': lower, 'upper': upper, 'axis': AXES[a], 'measured': _r(measured), 'desired': _r(gap)}
        apart = []
        for b in range(3):
            if b != a:
                overlap = min(lo[1][b], up[1][b]) - max(lo[0][b], up[0][b])
                if overlap <= tol:
                    apart.append({'axis': AXES[b], 'overlap': _r(overlap)})
        if apart:
            rule['state'] = 'disjoint'
            issues.append({'code': 'disjoint', **base, 'projection': apart,
                           'hint': f'the boxes do not overlap across {"".join(p["axis"] for p in apart)}, so they cannot '
                                   f'meet along {AXES[a]}; move "{upper}" over "{lower}" first (never repaired)'})
        elif abs(measured - gap) <= tol:
            rule['state'] = 'passed'
        else:
            code = 'floating' if measured > gap else 'penetration' if measured < 0 else 'too_close'
            rule['state'] = code
            issues.append({'code': code, **base, 'move_upper': _r(gap - measured),
                           'hint': f'move "{upper}" along {AXES[a]} by {gap - measured:+.6g}, or pass repair=True'})
    return issues


def _geometry(labels, found):
    """Empty meshes and zero-area faces of the evaluated geometry, within MAX_GEOMETRY elements."""
    issues, skipped, checked, budget = [], [], 0, MAX_GEOMETRY
    depsgraph = bpy.context.evaluated_depsgraph_get()
    for label in labels:
        obj = found.get(label)
        if obj is None or obj.type not in _GEOMETRY_TYPES:
            continue
        evaluated = obj.evaluated_get(depsgraph)
        # Evaluated meshes are already available. Avoid copying a large mesh before checking the cap.
        converted = evaluated.type != 'MESH'
        mesh = evaluated.to_mesh() if converted else evaluated.data
        try:
            vertices = len(mesh.vertices) if mesh is not None else 0
            faces = len(mesh.polygons) if mesh is not None else 0
            if vertices + faces > budget:
                skipped.append(label)
                continue
            budget -= vertices + faces
            checked += 1
            if not vertices:
                issues.append({'code': 'empty_mesh', 'object': label,
                               'hint': 'nothing renders here unless it only instances copies (scatter, grass)'})
                continue
            co = [0.0] * (3 * vertices)
            mesh.vertices.foreach_get('co', co)
            if not all(math.isfinite(v) for v in co):
                issues.append({'code': 'nonfinite_geometry', 'object': label, 'hint': 'rebuild it'})
                continue
            if not faces:
                issues.append({'code': 'no_faces', 'object': label, 'vertices': vertices})
                continue
            areas = [0.0] * faces
            mesh.polygons.foreach_get('area', areas)
            flat = sum(1 for area in areas if area <= m.MIN_AREA)
            if flat:
                issues.append({'code': 'zero_area_faces', 'object': label, 'count': flat, 'faces': faces,
                               'hint': 'merge by distance or rebuild; never repaired automatically'})
        finally:
            if converted:
                evaluated.to_mesh_clear()
    return issues, {'checked': checked, 'complete': not skipped, 'skipped': skipped[:10],
                    'skipped_count': len(skipped), 'budget': MAX_GEOMETRY}


# ── Repair ────────────────────────────────────────────────────────────────────

def _plan(rules, boxes, tolerance):
    """{label: world offset} for every upper item to move, or raise ValueError (nothing changes)."""
    blocked = [r for r in rules if r['state'] in ('disjoint', 'unmeasurable')]
    if blocked:
        r = blocked[0]
        raise ValueError(f'gap "{r["lower"]}" -> "{r["upper"]}" is {r["state"]}; fix it first, so every move is known')
    nodes = sorted({r['lower'] for r in rules} | {r['upper'] for r in rules})
    incoming = {n: 0 for n in nodes}
    for r in rules:
        incoming[r['upper']] += 1
    queue, rank = [n for n in nodes if not incoming[n]], {}
    while queue:
        node = queue.pop(0)
        rank[node] = len(rank)
        for r in rules:
            if r['lower'] == node:
                incoming[r['upper']] -= 1
                if not incoming[r['upper']]:
                    queue.append(r['upper'])
    if len(rank) < len(nodes):
        loop = ', '.join(f'"{n}"' for n in nodes if n not in rank)
        raise ValueError(f'the gaps form a cycle through {loop}; no upper item can move without moving its own support')
    offsets, demands = {}, {}
    for r in sorted(rules, key=lambda r: rank[r['lower']]):
        lower, upper, a = r['lower'], r['upper'], r['axis']
        lifted = offsets.get(lower, Vector())[a]
        if r['state'] == 'passed' and lifted == 0.0:
            needed = 0.0
        else:
            needed = boxes[lower][1][a] + lifted + r['gap'] - boxes[upper][0][a]
        previous = demands.get((upper, a))
        if previous is not None and abs(previous[0] - needed) > tolerance:
            raise ValueError(f'"{upper}" would move {previous[0]:+.6g} on {AXES[a]} for "{previous[1]}" but '
                             f'{needed:+.6g} for "{lower}"; the constraints are ambiguous')
        demands[(upper, a)] = (needed, lower)
        offsets.setdefault(upper, Vector())[a] = needed
    return {label: offset for label, offset in offsets.items() if offset.length > 0.0}


def _repair(labels, found, rules, boxes, tolerance, geometry):
    """Plan, preflight, apply once, revalidate; returns the repair summary (never a false success)."""
    if not any(r['state'] in _FIXABLE for r in rules):
        return {'status': 'not_needed'}
    try:
        offsets = _plan(rules, boxes, tolerance)
        movers = [found[label] for label in offsets]
        fixed = [found[label] for label in boxes if label not in offsets]
        m._independent(movers, fixed)
        m._local_batch(movers)
        moving = set(movers)
        # One parent lookup per object for the batch. Unlisted descendants must stay put.
        for item in bpy.data.objects:
            if item.parent in moving:
                raise ValueError(f'moving "{item.parent.name}" would also move child "{item.name}"')
        steps = [(found[label], m._location_delta(found[label], offset)) for label, offset in offsets.items()]
    except ValueError as error:
        return {'status': 'refused', 'reason': f'{error}. Nothing was moved.'}

    def change():
        for obj, step in steps:
            obj.location += step

    def verify():
        after, reasons = _measure(labels, found, update=False)
        for label, (low, high) in boxes.items():
            if label not in after:
                return f'"{label}" could not be measured after the move'
            shift = offsets.get(label, Vector())
            n_low, n_high = after[label]
            if (n_low - low - shift).length > tolerance or (n_high - high - shift).length > tolerance:
                return f'"{label}" did not move as planned'
        # A correction on X can invalidate the perpendicular overlap of a Z connection.
        problems = _check(labels, {}, {}, [dict(rule) for rule in rules], after, reasons, tolerance)
        if geometry:
            defects, summary = _geometry(labels, found)
            if defects or not summary['complete']:
                return 'geometry changed or could not be verified'
        if problems:
            return f'gap verification failed ({problems[0]["code"]})'
        return None

    try:
        m._apply(m._snapshot(movers), change, verify)
    except Exception as error:  # _apply restored every mover before raising.
        return {'status': 'rolled_back', 'reason': str(error)[:300]}
    moved = [{'object': label, 'offset': [_r(v) for v in offset]} for label, offset in offsets.items()]
    return {'status': 'applied', 'moved': moved[:MAX_ISSUES], 'moved_count': len(moved)}


# ── Entry point ───────────────────────────────────────────────────────────────

def validate_model(objects, *, dimensions=None, gaps=None, tolerance=1e-4, repair=False, geometry=False):
    """Check the listed parts of an assembly against requested world sizes and gaps.

    objects: names or objects of every component (missing ones are reported, not raised).
    dimensions: {name: (x, y, z)} desired world bounding-box sizes; None skips an axis.
    gaps: [(lower, upper, axis, gap)]: the signed gap upper.min - lower.max along axis
    should equal gap (>= 0); the boxes must also overlap on the two other axes.
    tolerance is absolute in Blender units, independent of the world origin.
    repair=True moves only the upper items of failed gaps along their axis (chains in order).
    geometry=True also reports empty meshes and zero-area faces of the evaluated geometry.
    Returns {'status': 'passed'|'failed'|'incomplete', 'issues': [...], ...}.
    """
    labels, found, missing = _parse_objects(objects)
    dims = _parse_dimensions(dimensions, labels)
    rules = _parse_gaps(gaps, labels)
    tolerance = m._number(tolerance, 'tolerance', positive=True)
    for value, what in ((repair, 'repair'), (geometry, 'geometry')):
        if not isinstance(value, bool):
            raise ValueError(f'{what} must be True or False')
    boxes, reasons = _measure(labels, found)
    issues = _check(labels, missing, dims, rules, boxes, reasons, tolerance)
    report = {}
    if geometry:
        found_issues, report = _geometry(labels, found)
        issues += found_issues
    fixed = None
    if repair:
        if (geometry and not report['complete']) or any(issue['code'] not in _FIXABLE for issue in issues):
            fixed = {'status': 'refused', 'reason': 'Resolve missing, disjoint or invalid components first.'}
        else:
            fixed = _repair(labels, found, rules, boxes, tolerance, geometry)
        if fixed['status'] == 'applied':  # Report what is there now, measured again.
            boxes, reasons = _measure(labels, found, update=False)
            issues = _check(labels, missing, dims, rules, boxes, reasons, tolerance)
    status = 'failed' if issues else 'incomplete' if geometry and not report['complete'] else 'passed'
    result = {'status': status, 'method': METHOD,
              'checked': {'objects': len(labels), 'missing': len(missing), 'dimensions': len(dims), 'gaps': len(rules),
                          'gaps_passed': sum(1 for r in rules if r.get('state') == 'passed')},
              'issues': issues[:MAX_ISSUES], 'omitted_issues': max(0, len(issues) - MAX_ISSUES)}
    if geometry:
        result['geometry'] = report
    if fixed is not None:
        result['repair'] = fixed
    m._record(check='validate_model', objects=len(labels), gaps=len(rules), issues=len(issues),
              repaired=fixed.get('moved_count', 0) if fixed else 0,
              status='passed' if status == 'passed' else 'failed')
    return result
