"""Placement and construction helpers exposed to generated Python as ``br`` (see scene_helpers).

Coordinates are world space and lengths are Blender units unless a helper is given
``units='m'``, ``'cm'`` or ``'mm'``: those convert once using the scene's unit scale
(``scene.unit_settings.scale_length``, meters per Blender unit). Every helper checks its
input before it changes or creates anything, works on the current scene only, never
deletes or renames existing data, and removes only what it created itself when it fails.
Helpers that build return the new editable object (or a list, for array_radial); helpers
that move return the object they moved. Errors are ValueError with the reason.
"""
import math
import bmesh
import bpy
from mathutils import Matrix, Vector

TOLERANCE = 1e-4      # Positional tolerance for meter-scale fixtures, in Blender units.
MAX_SEGMENTS = 256    # Ring samples, cylinder sides.
MAX_POINTS = 4096     # Curve points, loft vertices per ring times rings is bounded by MAX_LOFT.
MAX_LOFT = 200000
MAX_COPIES = 512
_UNITS = {'bu': None, 'm': 1.0, 'cm': .01, 'mm': .001}


def _scale(units):
    """Blender units per given unit: 1 for 'bu'; otherwise from the scene's meters per Blender unit."""
    if units not in _UNITS:
        raise ValueError(f"units must be one of {sorted(_UNITS)}")
    if _UNITS[units] is None:
        return 1.0
    meters_per_unit = bpy.context.scene.unit_settings.scale_length or 1.0
    return _UNITS[units] / meters_per_unit


def _number(value, what, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f'{what} must be a finite number')
    if positive and value <= 0:
        raise ValueError(f'{what} must be greater than zero')
    return float(value)


def _point(value, what):
    try:
        values = [float(v) for v in value]
    except (TypeError, ValueError):
        raise ValueError(f'{what} must be three numbers (x, y, z)') from None
    if len(values) != 3 or not all(math.isfinite(v) for v in values) or any(isinstance(v, bool) for v in value):
        raise ValueError(f'{what} must be three finite numbers (x, y, z)')
    return Vector(values)


def _object(value, what):
    """An object of the current scene, given as the object or its name."""
    scene = bpy.context.scene
    obj = scene.objects.get(value) if isinstance(value, str) else value
    if not isinstance(obj, bpy.types.Object):
        raise ValueError(f'{what} {value!r} is not an object of the current scene "{scene.name}"')
    if scene.objects.get(obj.name) != obj:
        raise ValueError(f'{what} "{obj.name}" is not in the current scene "{scene.name}"; nothing was changed')
    return obj


def _scenes_sharing(collection):
    """Names of the other scenes that also show `collection` (linked collections are shared, not copied)."""
    scene = bpy.context.scene
    return [other.name for other in bpy.data.scenes if other != scene
            and (collection == other.collection or collection in other.collection.children_recursive)]


def _shared_error(what, name, scenes):
    listed = ', '.join(f'"{n}"' for n in scenes[:3]) + (' and others' if len(scenes) > 3 else '')
    return ValueError(f'{what} "{name}" is also in scene {listed}: changing it here would change it there too. '
                      'Nothing was changed. Use an object or collection of this scene only (for example a copy).')


def _local(obj, what):
    """Check the moving hierarchy without materializing unrelated scenes."""
    if len(bpy.data.scenes) == 1:
        return obj
    scene = bpy.context.scene
    others = [other.name for other in obj.users_scene if other != scene]
    if others:
        raise _shared_error(what, obj.name, others)
    for child in obj.children_recursive:
        for other in child.users_scene:
            if other != scene:
                raise ValueError(f'{what} "{obj.name}" has child "{child.name}" in scene "{other.name}": moving '
                                 'the parent would move that child there too. Nothing was changed.')
    return obj


def _collection(target):
    """Where new objects go: the given collection (object or name) or the active one, in the current scene
    and in no other (a new object in a shared collection would appear in those scenes too)."""
    scene = bpy.context.scene
    if target is None:
        collection = bpy.context.collection or scene.collection
    else:
        collection = bpy.data.collections.get(target) if isinstance(target, str) else target
        if not isinstance(collection, bpy.types.Collection):
            raise ValueError(f'target collection {target!r} does not exist')
    if collection != scene.collection and collection not in scene.collection.children_recursive:
        raise ValueError(f'collection "{collection.name}" is not part of the current scene "{scene.name}"')
    others = _scenes_sharing(collection)
    if others:
        raise _shared_error('collection', collection.name, others)
    return collection


def _material(material):
    if material is None:
        return None
    result = bpy.data.materials.get(material) if isinstance(material, str) else material
    if not isinstance(result, bpy.types.Material):
        raise ValueError(f'material {material!r} does not exist; create it with br.material first')
    return result


def _name(name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError('name must be a non-empty string')
    return name[:63]


def _owned(name, data, collection, material):
    """Link a new object for `data`; on failure remove only what this call made."""
    obj = None
    try:
        obj = bpy.data.objects.new(name, data)  # Blender adds a suffix when the name is taken.
        collection.objects.link(obj)
        if material is not None:
            data.materials.append(material)
        return obj
    except Exception:
        if obj is not None:
            bpy.data.objects.remove(obj, do_unlink=True)
        _remove_data(data)
        raise


def _remove_data(data):
    """Remove a mesh or curve this module just made (never one found by name alone)."""
    if isinstance(data, bpy.types.Mesh):
        bpy.data.meshes.remove(data)
    elif isinstance(data, bpy.types.Curve):
        bpy.data.curves.remove(data)


def _evaluated_corners(obj):
    """The object's eight evaluated bounding-box corners in world space, unrounded."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(depsgraph)
    return [evaluated.matrix_world @ Vector(corner) for corner in evaluated.bound_box]


def _world_bounds(obj):
    corners = _evaluated_corners(obj)
    low = Vector([min(c[i] for c in corners) for i in range(3)])
    high = Vector([max(c[i] for c in corners) for i in range(3)])
    return low, high


def _record(**entry):
    """Report a measured postcondition to the running job (see scene_helpers.end_checks)."""
    from . import scene_helpers
    scene_helpers.record_check({key: round(value, 6) if isinstance(value, float) else value
                                for key, value in entry.items()})


def _set_world(obj, matrix):
    """Give `obj` this world matrix, keeping its parent (the parent inverse is accounted for)."""
    obj.matrix_world = matrix
    bpy.context.view_layer.update()


# ── Placement ─────────────────────────────────────────────────────────────────

def place_on(obj, support, gap=0.0, units='bu'):
    """Lower or raise `obj` along world Z so its bottom rests `gap` above `support`.

    One strict downward ray is cast against the evaluated mesh of `support` at the XY
    center of `obj`'s evaluated world bounds (modifiers included). Only the object's
    world Z changes: X, Y, rotation, scale and parent stay. On an uneven surface the
    contact is exact under that center only; other parts may float or sink. A miss
    leaves everything unchanged and raises ValueError naming the point that missed.
    Returns `obj`.
    """
    obj = _local(_object(obj, 'object'), 'object')
    support = _object(support, 'support')
    if obj == support:
        raise ValueError('an object cannot be placed on itself')
    if support.type != 'MESH':
        raise ValueError(f'support "{support.name}" must be a mesh object, not {support.type}')
    gap = _number(gap, 'gap') * _scale(units)
    bpy.context.view_layer.update()  # Transforms changed by the script so far.
    low, high = _world_bounds(obj)
    s_low, s_high = _world_bounds(support)
    x, y = (low.x + high.x) / 2, (low.y + high.y) / 2
    start = Vector((x, y, max(high.z, s_high.z) + 1.0))
    depsgraph = bpy.context.evaluated_depsgraph_get()
    inverse = support.matrix_world.inverted_safe()
    origin = inverse @ start
    direction = (inverse.to_3x3() @ Vector((0, 0, -1)))
    if direction.length < 1e-12:
        raise ValueError(f'support "{support.name}" has a singular transform')
    hit, location, _normal, _index = support.ray_cast(origin, direction.normalized(), depsgraph=depsgraph)
    if not hit:
        raise ValueError(f'no surface of "{support.name}" lies straight below the bottom center of "{obj.name}" '
                         f'at x={x:.4f}, y={y:.4f}; nothing was moved. Move it over the support first.')
    surface = (support.matrix_world @ location).z
    delta = surface + gap - low.z
    matrix = obj.matrix_world.copy()
    matrix.translation.z += delta
    _set_world(obj, matrix)
    measured = _world_bounds(obj)[0].z - surface
    tolerance = TOLERANCE * max(1.0, abs(surface))
    _record(check='place_on', object=obj.name, support=support.name, gap=measured, requested=gap, tolerance=tolerance,
            status='passed' if abs(measured - gap) <= tolerance else 'failed',
            note='contact measured under the bottom center only')
    return obj


def fit_inside(obj, guide, margin=0.0, units='bu'):
    """Center `obj` in the oriented box of `guide` and scale it uniformly to fill it, `margin` in from each side.

    The box is the guide's local bounding box under its world matrix (rotation and scale
    included; shear is refused). The object keeps its rotation and aspect ratio: it is
    scaled about its own bounds center so its evaluated bounds, measured along the guide's
    axes, touch the inset box on the tightest axis. Every transformed corner is checked
    to lie inside. The guide is not changed. Returns `obj`.
    """
    obj = _local(_object(obj, 'object'), 'object')
    guide = _object(guide, 'guide')
    if obj == guide:
        raise ValueError('an object cannot be fitted inside itself')
    margin = _number(margin, 'margin') * _scale(units)
    if margin < 0:
        raise ValueError('margin must not be negative')
    bpy.context.view_layer.update()  # Transforms changed by the script so far.
    basis = guide.matrix_world.to_3x3()
    if abs(basis.determinant()) < 1e-12:
        raise ValueError(f'guide "{guide.name}" has a singular transform (a zero scale); nothing was changed')
    columns = [basis.col[i].copy() for i in range(3)]
    lengths = [c.length for c in columns]
    for i in range(3):
        for j in range(i + 1, 3):
            if abs(columns[i].dot(columns[j])) > 1e-6 * lengths[i] * lengths[j]:
                raise ValueError(f'guide "{guide.name}" is sheared (a parent with non-uniform scale and rotation); '
                                 'fit_inside needs a box with square corners')
    axes = [c / l for c, l in zip(columns, lengths)]
    local = [Vector(corner) for corner in guide.bound_box]
    local_low = Vector([min(c[i] for c in local) for i in range(3)])
    local_high = Vector([max(c[i] for c in local) for i in range(3)])
    half = [(local_high[i] - local_low[i]) * lengths[i] / 2 - margin for i in range(3)]
    if min(half) <= 0:
        raise ValueError(f'margin {margin:g} leaves no room inside "{guide.name}" '
                         f'(box size {[round(2 * (h + margin), 6) for h in half]}); nothing was changed')
    center = guide.matrix_world @ ((local_low + local_high) / 2)
    corners = _evaluated_corners(obj)
    projected = [[(c - center).dot(axis) for c in corners] for axis in axes]
    extent = [max(p) - min(p) for p in projected]
    ratios = [2 * half[i] / extent[i] for i in range(3) if extent[i] > 1e-12]
    if not ratios:
        raise ValueError(f'"{obj.name}" has no size to fit')
    factor = min(ratios)
    current = center + sum(((max(p) + min(p)) / 2 * axis for p, axis in zip(projected, axes)), Vector())
    matrix = (Matrix.Translation(center) @ Matrix.Scale(factor, 4) @ Matrix.Translation(-current)
              @ obj.matrix_world)
    original = obj.matrix_world.copy()
    _set_world(obj, matrix)
    tolerance = TOLERANCE * max(1.0, max(half))
    for corner in _evaluated_corners(obj):
        offset = corner - center
        if any(abs(offset.dot(axis)) > h + tolerance for axis, h in zip(axes, half)):
            _set_world(obj, original)
            raise ValueError(f'"{obj.name}" could not be fitted inside "{guide.name}"; it was left as it was')
    _record(check='fit_inside', object=obj.name, guide=guide.name, scale=factor, margin=margin, tolerance=tolerance,
            status='passed')
    return obj


# ── Spatial constraints: align, match_dimensions, distribute ─────────────────
# Each measures evaluated world bounding boxes (modifiers included), checks all input
# before changing anything, changes only location (align, distribute) or scale
# (match_dimensions) of the objects it moves, measures the result, and on any mismatch
# (a constraint, driver or modifier that fights the change) restores the exact original
# local transforms and raises ValueError.

MAX_DISTRIBUTE = 1024
_ANCHORS = {'MIN': 0.0, 'CENTER': 0.5, 'CENTRE': 0.5, 'MAX': 1.0}
_NO_BOUNDS = {'EMPTY', 'CAMERA', 'LIGHT', 'LIGHT_PROBE', 'LIGHTPROBE', 'SPEAKER'}


def _axes(axes):
    """'XYZ'-style text to sorted world axis indices; at least one, no repeats."""
    if not isinstance(axes, str) or not axes or any(a not in 'XYZ' for a in axes.upper()) \
            or len(set(axes.upper())) != len(axes):
        raise ValueError(f"axes must be a non-empty combination of 'X', 'Y', 'Z' without repeats, not {axes!r}")
    return sorted('XYZ'.index(a) for a in axes.upper())


def _anchor(value, what):
    key = value.upper() if isinstance(value, str) else None
    if key not in _ANCHORS:
        raise ValueError(f"{what} must be 'MIN', 'CENTER' or 'MAX', not {value!r}")
    return _ANCHORS[key]


def _bounded(obj, what):
    if obj.type in _NO_BOUNDS:
        raise ValueError(f'{what} "{obj.name}" is a {obj.type.lower()} and has no bounding box to measure')
    return obj


def _bounds_of(objects):
    """[(low, high)] evaluated world bounds, one depsgraph for all objects."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    result = []
    for obj in objects:
        evaluated = obj.evaluated_get(depsgraph)
        matrix = evaluated.matrix_world
        corners = [matrix @ Vector(corner) for corner in evaluated.bound_box]
        result.append((Vector([min(c[i] for c in corners) for i in range(3)]),
                       Vector([max(c[i] for c in corners) for i in range(3)])))
    return result


def _ancestors(obj):
    parent = obj.parent
    while parent is not None:
        yield parent
        parent = parent.parent


def _independent(moving, fixed=()):
    """Refuse moves that would drag another involved object through the hierarchy: no moving
    object may be an ancestor of another moving object or of a fixed reference."""
    moving_set = set(moving)
    for obj in list(moving) + list(fixed):
        for parent in _ancestors(obj):
            if parent in moving_set:
                role = 'also being moved' if obj in moving_set else 'the reference'
                raise ValueError(f'"{parent.name}" is a parent of "{obj.name}" ({role}): moving it would move that '
                                 'object too. Nothing was changed. Use objects that are not parented to each other.')


def _snapshot(objects):
    return [(obj, obj.location.copy(), obj.rotation_euler.copy(), obj.rotation_quaternion.copy(),
             tuple(obj.rotation_axis_angle), obj.scale.copy()) for obj in objects]


def _restore(snapshot):
    """Put back the exact local transforms taken by _snapshot, with one scene update."""
    for obj, location, euler, quaternion, axis_angle, scale in snapshot:
        obj.location, obj.rotation_euler, obj.rotation_quaternion = location, euler, quaternion
        obj.rotation_axis_angle, obj.scale = axis_angle, scale
    bpy.context.view_layer.update()


def _location_delta(obj, world_delta):
    """The change of obj.location that moves its world position by `world_delta` (parent space aware)."""
    if obj.parent is None:
        return world_delta.copy()
    if obj.parent_type == 'OBJECT':
        space = (obj.parent.matrix_world @ obj.matrix_parent_inverse).to_3x3()
    else:  # Bone or vertex parents: the parent space as it is evaluated now.
        space = (obj.matrix_world @ obj.matrix_basis.inverted_safe()).to_3x3()
    if abs(space.determinant()) < 1e-12:
        raise ValueError(f'the parent of "{obj.name}" has a singular transform (a zero scale); nothing was changed')
    return space.inverted() @ world_delta


def _apply(snapshot, change, verify):
    """Run `change` (all edits), update once, `verify` -> error text or None; roll back on failure."""
    try:
        change()
        bpy.context.view_layer.update()
        problem = verify()
    except Exception:
        _restore(snapshot)
        raise
    if problem:
        _restore(snapshot)
        raise ValueError(problem + '; the original transforms were restored (a constraint, driver or modifier may '
                         'override the change)')


def _tolerance(*values):
    return TOLERANCE * max([1.0] + [abs(v) for v in values])


def align(obj, target, axes='XYZ', anchor='CENTER', target_anchor='CENTER', offset=(0, 0, 0), units='bu'):
    """Move `obj` so its bounds `anchor` meets the `target_anchor` of `target`, on `axes` only.

    Anchors are 'MIN', 'CENTER' or 'MAX' of the evaluated world bounding box on each chosen
    axis; `target` is an object or a world point (x, y, z), for which the anchor is the point.
    `offset` (x, y, z) is added on the chosen axes (a clearance or overlap); it must be zero on
    the others. Examples: center on X and Y: axes='XY'; rest on top: axes='Z', anchor='MIN',
    target_anchor='MAX'; attach to the +X face: axes='X', anchor='MIN', target_anchor='MAX'.
    Only obj's location changes (its children follow). Returns `obj`.
    """
    obj = _bounded(_local(_object(obj, 'object'), 'object'), 'object')
    chosen = _axes(axes)
    fraction, target_fraction = _anchor(anchor, 'anchor'), _anchor(target_anchor, 'target_anchor')
    scale = _scale(units)
    offset = _point(offset, 'offset') * scale
    if any(offset[i] for i in range(3) if i not in chosen):
        raise ValueError(f"offset {tuple(round(v, 6) for v in offset)} is not zero on an axis outside axes={axes!r}")
    point = None
    if isinstance(target, (str, bpy.types.Object)):
        target = _bounded(_object(target, 'target'), 'target')
        if target == obj:
            raise ValueError('an object cannot be aligned to itself')
        _independent([obj], [target])
    else:
        point = _point(target, 'target') * scale
    bpy.context.view_layer.update()  # Transforms changed by the script so far.
    (low, high), *rest = _bounds_of([obj] if point is not None else [obj, target])
    t_low, t_high = (point, point) if point is not None else rest[0]
    goal = Vector([t_low[i] + target_fraction * (t_high[i] - t_low[i]) + offset[i] for i in range(3)])
    delta = Vector([goal[i] - (low[i] + fraction * (high[i] - low[i])) if i in chosen else 0.0 for i in range(3)])
    step = _location_delta(obj, delta)
    snapshot = _snapshot([obj])

    def change():
        obj.location += step

    def verify():
        found = _bounds_of([obj] if point is not None else [obj, target])
        n_low, n_high = found[0]
        if point is None and ((found[1][0] - t_low).length > _tolerance(*t_low)
                              or (found[1][1] - t_high).length > _tolerance(*t_high)):
            return f'target "{target.name}" moved with "{obj.name}"'
        for i in range(3):
            now = n_low[i] + fraction * (n_high[i] - n_low[i])
            expected = goal[i] if i in chosen else low[i] + fraction * (high[i] - low[i])
            if abs(now - expected) > _tolerance(expected):
                return f'"{obj.name}" ended {now - expected:+.6g} off its {"XYZ"[i]} anchor'
        return None

    _apply(snapshot, change, verify)
    _record(check='align', object=obj.name, target=target.name if point is None else 'point', axes=axes.upper(),
            moved=[round(v, 6) for v in delta], status='passed')
    return obj


def match_dimensions(obj, target, axes='XYZ', uniform=False):
    """Scale `obj` so its evaluated world extents on `axes` equal those of `target`.

    uniform=True scales all three axes by one factor (any rotation): the chosen axes must ask
    for the same factor (one axis always does). uniform=False scales each chosen axis on its
    own; obj must then be square to the world (rotations in 90 degree steps, no shear),
    otherwise a world extent cannot change alone and the call is refused. Only obj.scale
    changes, about the object's origin (follow with br.align to position it). Returns `obj`.
    """
    obj = _bounded(_local(_object(obj, 'object'), 'object'), 'object')
    target = _bounded(_object(target, 'target'), 'target')
    if target == obj:
        raise ValueError('an object cannot be matched to itself')
    chosen = _axes(axes)
    if not isinstance(uniform, bool):
        raise ValueError('uniform must be True or False')
    _independent([obj], [target])
    bpy.context.view_layer.update()  # Transforms changed by the script so far.
    (low, high), (t_low, t_high) = _bounds_of([obj, target])
    size, wanted = high - low, t_high - t_low
    factors = {}
    for i in chosen:
        if size[i] <= 1e-9 or wanted[i] <= 1e-9:
            flat = obj.name if size[i] <= 1e-9 else target.name
            raise ValueError(f'"{flat}" has no {"XYZ"[i]} extent to match; nothing was changed')
        factors[i] = wanted[i] / size[i]
    if uniform:
        factor = factors[chosen[0]]
        if any(abs(f - factor) > 1e-5 * max(1.0, factor) for f in factors.values()):
            listed = ', '.join(f'{"XYZ"[i]} x{f:.6g}' for i, f in factors.items())
            raise ValueError(f'one uniform scale cannot match these axes ({listed}); match a single axis or use '
                             'uniform=False. Nothing was changed.')
        new_scale = obj.scale * factor
    else:
        basis = obj.matrix_world.to_3x3()
        owner = {}  # world axis -> local scale index
        for j in range(3):
            column = basis.col[j]
            length = column.length
            k = max(range(3), key=lambda a: abs(column[a]))
            if length < 1e-12 or any(abs(column[a]) > 1e-6 * length for a in range(3) if a != k) or k in owner:
                raise ValueError(f'"{obj.name}" is rotated or sheared relative to the world, so its world {axes.upper()} '
                                 'extents cannot change independently. Use uniform=True or a single axis with '
                                 'uniform=True. Nothing was changed.')
            owner[k] = j
        new_scale = obj.scale.copy()
        for i, f in factors.items():
            new_scale[owner[i]] *= f
    snapshot = _snapshot([obj])
    unchanged = [i for i in range(3) if i not in chosen]

    def change():
        obj.scale = new_scale

    def verify():
        (n_low, n_high), (r_low, r_high) = _bounds_of([obj, target])
        if (r_low - t_low).length > _tolerance(*t_low) or (r_high - t_high).length > _tolerance(*t_high):
            return f'target "{target.name}" changed with "{obj.name}"'
        now = n_high - n_low
        for i in chosen:
            if abs(now[i] - wanted[i]) > _tolerance(wanted[i]):
                return f'"{obj.name}" measures {now[i]:.6g} on {"XYZ"[i]}, not {wanted[i]:.6g}'
        if not uniform:
            for i in unchanged:
                if abs(now[i] - size[i]) > _tolerance(size[i]):
                    return f'"{obj.name}" changed on {"XYZ"[i]}, which was not asked for'
        return None

    _apply(snapshot, change, verify)
    _record(check='match_dimensions', object=obj.name, target=target.name, axes=axes.upper(), uniform=uniform,
            size=[round(wanted[i], 6) for i in chosen], status='passed')
    return obj


def _local_batch(objects):
    """Check all movers together, visiting each foreign parent chain at most once."""
    if len(bpy.data.scenes) == 1:
        return
    moving = set(objects)
    checked = set()
    for scene in bpy.data.scenes:
        if scene == bpy.context.scene:
            continue
        for member in scene.objects:
            node = member
            while node is not None and node not in checked:
                if node in moving:
                    raise _shared_error('object or descendant', member.name, [scene.name])
                checked.add(node)
                node = node.parent


def distribute(objects, axis='X', gap=None, units='bu'):
    """Space `objects` along world `axis` with equal gaps between their evaluated bounds.

    Objects are sorted by bounds center on the axis (ties by name). gap=None keeps the first
    and last where they are and spaces the others evenly between them (at least three
    objects; refused if they do not fit without overlapping). A number (>= 0) keeps the
    first and places each next one that far after the previous. Only locations along the
    axis change. Returns the objects in their spatial order.
    """
    if isinstance(objects, (str, bpy.types.Object)) or not hasattr(objects, '__iter__'):
        raise ValueError('objects must be a list of objects or names')
    from itertools import islice
    objects = [_bounded(_object(o, 'object'), 'object') for o in islice(objects, MAX_DISTRIBUTE + 1)]
    if len(set(objects)) != len(objects):
        raise ValueError('objects lists the same object twice')
    if not 2 <= len(objects) <= MAX_DISTRIBUTE:
        raise ValueError(f'distribute needs from 2 to {MAX_DISTRIBUTE} objects')
    if gap is None and len(objects) < 3:
        raise ValueError('with fixed endpoints distribute needs at least three objects; pass gap= to space two')
    chosen = _axes(axis)
    if len(chosen) != 1:
        raise ValueError(f"axis must be one of 'X', 'Y', 'Z', not {axis!r}")
    a = chosen[0]
    if gap is not None:
        gap = _number(gap, 'gap') * _scale(units)
        if gap < 0:
            raise ValueError('gap must not be negative: the objects would overlap')
    else:
        _scale(units)  # Validates units even when unused.
    _independent(objects)
    _local_batch(objects)
    bpy.context.view_layer.update()  # Transforms changed by the script so far.
    measured = _bounds_of(objects)
    order = sorted(range(len(objects)), key=lambda k: ((measured[k][0][a] + measured[k][1][a]) / 2, objects[k].name))
    objects = [objects[k] for k in order]
    measured = [measured[k] for k in order]
    widths = [high[a] - low[a] for low, high in measured]
    if gap is None:
        span = measured[-1][1][a] - measured[0][0][a]
        gap = (span - sum(widths)) / (len(objects) - 1)
        if gap < -_tolerance(span):
            raise ValueError(f'the objects are {sum(widths):.6g} wide together but the endpoints span only {span:.6g} '
                             f'along {"XYZ"[a]}: they would overlap. Nothing was changed. Pass gap= to set the spacing.')
        gap = max(gap, 0.0)
        movers = range(1, len(objects) - 1)
    else:
        movers = range(1, len(objects))
    steps = {}
    cursor = measured[0][1][a] + gap
    for k in range(1, len(objects)):
        if k in movers:
            delta = Vector((0, 0, 0))
            delta[a] = cursor - measured[k][0][a]
            steps[k] = (delta, _location_delta(objects[k], delta))
        cursor += widths[k] + gap
    snapshot = _snapshot([objects[k] for k in steps])
    gaps = []

    def change():
        for k, (_delta, step) in steps.items():
            objects[k].location += step

    def verify():
        found = _bounds_of(objects)
        for k, ((low, high), (o_low, o_high)) in enumerate(zip(found, measured)):
            expected = steps[k][0] if k in steps else Vector((0, 0, 0))
            if (low - o_low - expected).length > _tolerance(*o_low) or \
                    (high - o_high - expected).length > _tolerance(*o_high):
                return f'"{objects[k].name}" did not land where it was placed'
        gaps[:] = [found[k + 1][0][a] - found[k][1][a] for k in range(len(found) - 1)]
        tolerance = _tolerance(found[0][0][a], found[-1][1][a])
        if any(abs(g - gap) > tolerance for g in gaps):
            return 'the measured gaps are not equal'
        return None

    _apply(snapshot, change, verify)
    _record(check='distribute', axis='XYZ'[a], objects=len(objects), gap=gap,
            spread=max(gaps) - min(gaps), status='passed')
    return objects


# ── Construction ──────────────────────────────────────────────────────────────

def connect_between(name, start, end, radius, vertices=16, material=None, target=None, caps=True, units='bu'):
    """An editable cylinder (strut, rod, leg, pipe stub) from world point `start` to `end`.

    The mesh is built along its local Z with its origin at the midpoint and the object
    rotated to point from start to end. `vertices` sides (3 to 256). Returns the object.
    """
    name = _name(name)
    scale = _scale(units)
    start, end = _point(start, 'start') * scale, _point(end, 'end') * scale
    radius = _number(radius, 'radius', positive=True) * scale
    if isinstance(vertices, bool) or not isinstance(vertices, int) or not 3 <= vertices <= MAX_SEGMENTS:
        raise ValueError(f'vertices must be an integer from 3 to {MAX_SEGMENTS}')
    span = end - start
    if span.length < 1e-9:
        raise ValueError('start and end are the same point; a strut needs a length')
    collection, mat = _collection(target), _material(material)
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    try:
        bmesh.ops.create_cone(bm, cap_ends=bool(caps), cap_tris=False, segments=vertices,
                              radius1=radius, radius2=radius, depth=span.length)
        bm.to_mesh(mesh)
    except Exception:
        bpy.data.meshes.remove(mesh)
        raise
    finally:
        bm.free()
    obj = _owned(name, mesh, collection, mat)
    obj.matrix_world = Matrix.Translation((start + end) / 2) @ span.to_track_quat('Z', 'Y').to_matrix().to_4x4()
    _record(check='connect_between', object=obj.name, length=span.length, radius=radius, status='passed')
    return obj


def pipe_along_curve(name, points, radius, resolution=12, bevel_resolution=4, smooth=True, material=None,
                     target=None, caps=True, units='bu'):
    """An editable 3D curve through world `points` with a round bevel of `radius` (a cable, rail or tube).

    The curve passes exactly through every point, so both ends stay where given:
    smooth=True uses Bezier points with automatic handles, smooth=False a straight-segment
    polyline. It stays a curve object (no mesh conversion). resolution (1 to 64) is the
    samples per segment, bevel_resolution (0 to 16) the roundness of the section.
    Consecutive duplicate points are refused. Returns the object.
    """
    name = _name(name)
    scale = _scale(units)
    radius = _number(radius, 'radius', positive=True) * scale
    if not isinstance(points, (list, tuple)) or not 2 <= len(points) <= MAX_POINTS:
        raise ValueError(f'points must be a list of 2 to {MAX_POINTS} points')
    world = [_point(p, f'point {i}') * scale for i, p in enumerate(points)]
    for i in range(1, len(world)):
        if (world[i] - world[i - 1]).length < 1e-9:
            raise ValueError(f'points {i - 1} and {i} are the same; remove the duplicate')
    for value, what, low, high in ((resolution, 'resolution', 1, 64), (bevel_resolution, 'bevel_resolution', 0, 16)):
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f'{what} must be an integer from {low} to {high}')
    collection, mat = _collection(target), _material(material)
    curve = bpy.data.curves.new(name, 'CURVE')
    try:
        curve.dimensions = '3D'
        curve.resolution_u = resolution
        curve.bevel_mode = 'ROUND'
        curve.bevel_depth = radius
        curve.bevel_resolution = bevel_resolution
        curve.use_fill_caps = bool(caps)
        origin = world[0]
        if smooth:
            spline = curve.splines.new('BEZIER')
            spline.bezier_points.add(len(world) - 1)
            for point, position in zip(spline.bezier_points, world):
                point.co = position - origin
                point.handle_left_type = point.handle_right_type = 'AUTO'
        else:
            spline = curve.splines.new('POLY')
            spline.points.add(len(world) - 1)
            for point, position in zip(spline.points, world):
                point.co = (*(position - origin), 1.0)
        spline.resolution_u = resolution
    except Exception:
        bpy.data.curves.remove(curve)
        raise
    obj = _owned(name, curve, collection, mat)
    obj.location = origin
    _record(check='pipe_along_curve', object=obj.name, points=len(world), radius=radius, status='passed')
    return obj


MIN_AREA = 1e-12  # Blender units squared: a face this small has no area to render or shade.


def _check_surface(rings, closed, caps):
    """Refuse rings that would give faces without area, before anything is made.

    Two neighbouring rings that touch at a point, coincide, or fold a quad onto a line make
    faces Blender accepts but that have no area; a cap needs a ring that encloses some area.
    """
    count = len(rings[0])
    last = count if closed else count - 1
    for r in range(len(rings) - 1):
        lower, upper = rings[r], rings[r + 1]
        for j in range(count):
            if (upper[j] - lower[j]).length < 1e-9:
                raise ValueError(f'rings {r} and {r + 1} meet at point {j} (identical or touching rings); the faces '
                                 'between them would have no area. Space the rings apart; nothing was made')
        for j in range(last):
            a, b, c, d = lower[j], lower[(j + 1) % count], upper[(j + 1) % count], upper[j]
            if min((b - a).cross(c - a).length, (c - a).cross(d - a).length) / 2 <= MIN_AREA:
                raise ValueError(f'the face between rings {r} and {r + 1} at point {j} folds onto a line and has no '
                                 'area; nothing was made')
    if caps:
        for r in (0, len(rings) - 1):
            ring = rings[r]
            normal = sum((ring[i].cross(ring[(i + 1) % count]) for i in range(count)), Vector())
            if normal.length / 2 <= MIN_AREA:
                raise ValueError(f'ring {r} encloses no area (its points lie on a line), so it cannot be capped; '
                                 'nothing was made')


def loft_profiles(name, rings, closed=True, caps=False, flip=False, smooth=False, material=None, target=None,
                  units='bu'):
    """An editable mesh skinned through ordered `rings` of world points with quads.

    Every ring has the same number of points (3 or more) and ring i point j connects to
    ring i+1 point j. closed=True treats each ring as a loop: the seam runs through point 0
    of every ring. Faces point outward when each ring runs counter-clockwise seen from the
    last ring looking back at the first (for rings stacked up the Z axis: counter-clockwise
    seen from above); flip=True reverses them. The ends stay open unless caps=True, which
    closes the first and last ring with one face each (closed rings only). Rings with
    nonfinite values, repeated neighbouring points or no extent are refused before anything
    is made. Returns the object.
    """
    name = _name(name)
    scale = _scale(units)
    if not isinstance(rings, (list, tuple)) or len(rings) < 2:
        raise ValueError('rings must be a list of at least two rings of points')
    count = None
    world_rings = []
    for r, ring in enumerate(rings):
        if not isinstance(ring, (list, tuple)) or len(ring) < 3:
            raise ValueError(f'ring {r} needs at least three points')
        if count is None:
            count = len(ring)
        elif len(ring) != count:
            raise ValueError(f'ring {r} has {len(ring)} points; every ring needs {count}')
        points = [_point(p, f'ring {r} point {i}') * scale for i, p in enumerate(ring)]
        pairs = range(len(points)) if closed else range(1, len(points))
        if any((points[i] - points[i - 1]).length < 1e-9 for i in pairs):
            raise ValueError(f'ring {r} repeats a point; neighbouring points must differ')
        world_rings.append(points)
    if count > MAX_SEGMENTS or count * len(rings) > MAX_LOFT:
        raise ValueError(f'too many points: at most {MAX_SEGMENTS} per ring and {MAX_LOFT} in all')
    if caps and not closed:
        raise ValueError('caps need closed rings')
    _check_surface(world_rings, closed, caps)
    collection, mat = _collection(target), _material(material)
    origin = sum(world_rings[0], Vector()) / count
    vertices = [tuple(p - origin) for ring in world_rings for p in ring]
    faces = []
    last = count if closed else count - 1
    for r in range(len(world_rings) - 1):
        for j in range(last):
            a, b = r * count + j, r * count + (j + 1) % count
            quad = (a, b, b + count, a + count)
            faces.append(tuple(reversed(quad)) if flip else quad)
    if caps:
        first = tuple(reversed(range(count)))
        end = tuple(range((len(world_rings) - 1) * count, len(world_rings) * count))
        faces.extend([tuple(reversed(first)), tuple(reversed(end))] if flip else [first, end])
    mesh = bpy.data.meshes.new(name)
    try:
        mesh.from_pydata(vertices, [], faces)
        if mesh.validate(clean_customdata=False):
            raise ValueError('the rings do not form a valid surface (crossing or collapsed rings)')
        mesh.update()
        flat = sum(1 for polygon in mesh.polygons if polygon.area <= MIN_AREA)
        if flat:
            raise ValueError(f'the rings make {flat} face(s) with no area; nothing was made')
        if smooth:
            for polygon in mesh.polygons:
                polygon.use_smooth = True
    except Exception:
        bpy.data.meshes.remove(mesh)
        raise
    obj = _owned(name, mesh, collection, mat)
    obj.location = origin
    _record(check='loft_profiles', object=obj.name, rings=len(world_rings), faces=len(faces),
            open_ends=not caps, status='passed')
    return obj


def array_radial(source, count, center=(0, 0, 0), include_source=True, offset=0.0, rotate=True, target=None,
                 units='bu'):
    """Linked copies of `source` evenly around the world Z axis through `center`.

    `count` is the number of members in the full circle, spaced 360/count degrees apart,
    so the last one never lands on the first. include_source=True makes the source the
    first member (it is not moved) and adds count-1 copies; include_source=False adds
    `count` copies and leaves the source as a template, with the first copy `offset`
    degrees around from it (offset needs include_source=False). rotate=True turns each
    copy to face the center as the source does; False only moves it. Copies share the
    source's mesh data, materials and parent; its children and animation are not copied. Returns the
    members in angular order, the source first when included.
    """
    source = _object(source, 'source')
    scale = _scale(units)
    if isinstance(count, bool) or not isinstance(count, int) or not 2 <= count <= MAX_COPIES:
        raise ValueError(f'count must be an integer from 2 to {MAX_COPIES}')
    center = _point(center, 'center') * scale
    offset = _number(offset, 'offset')
    if include_source and offset:
        raise ValueError('offset needs include_source=False: an included source defines angle 0')
    if target is not None:
        owners = [_collection(target)]
    else:  # The source's own collections in this scene; a copy in a shared one would show in other scenes.
        scene = bpy.context.scene
        owners = [c for c in source.users_collection
                  if c == scene.collection or c in scene.collection.children_recursive] or [scene.collection]
        for owner in owners:
            others = _scenes_sharing(owner)
            if others:
                raise _shared_error('collection', owner.name, others)
    bpy.context.view_layer.update()  # Transforms changed by the script so far.
    position = source.matrix_world.translation.copy()
    if not rotate and Vector((position.x - center.x, position.y - center.y)).length < 1e-9:
        raise ValueError('the source sits on the axis; with rotate=False every copy would land on it')
    step = 2 * math.pi / count
    first = 1 if include_source else 0
    pivot = Matrix.Translation(center)
    members = [source] if include_source else []
    made = []
    try:
        for k in range(first, count):
            angle = math.radians(offset) + k * step
            turn = pivot @ Matrix.Rotation(angle, 4, 'Z') @ pivot.inverted()
            copy = source.copy()  # Shares mesh data; a new object name is chosen by Blender.
            copy.animation_data_clear()
            for owner in owners:
                owner.objects.link(copy)
            made.append(copy)
            if rotate:
                copy.matrix_world = turn @ source.matrix_world
            else:
                moved = source.matrix_world.copy()
                moved.translation = turn @ position
                copy.matrix_world = moved
            members.append(copy)
    except Exception:
        for copy in made:
            bpy.data.objects.remove(copy, do_unlink=True)
        raise
    bpy.context.view_layer.update()
    _record(check='array_radial', source=source.name, members=len(members), spacing_degrees=360 / count,
            status='passed')
    return members
