"""Run: blender --background --factory-startup --python-exit-code 1 --python tests/blender_spatial.py

Phase 1 spatial constraints (br.align, br.match_dimensions, br.distribute) in a real Blender
(4.5 and 5.2): rotations, parents, modifiers, shared mesh data, invalid input, other scenes,
atomic rollback against constraints, and a generated assembly through general.execute.
Every case starts from a factory scene; no user scene or runtime folder is touched.
"""
import math
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bpy  # noqa: E402
from mathutils import Vector  # noqa: E402
from blender_isolation import isolate  # noqa: E402
from blendrelay_blender import bridge_ui as ui, general, scene_helpers as br  # noqa: E402

ui.refresh_models_async = lambda: None
ui.sketch.register_overlay = lambda: None
ui.viewport_hud.register_hud = lambda: None
isolate()
ui.register()
output = Path(__file__).resolve().parents[1] / '.test-output'
output.mkdir(exist_ok=True)
root = Path(tempfile.mkdtemp(prefix='spatial-', dir=output)) / 'data'  # Disposable, never the user's runtime.
root.mkdir()
ui.STATE['root'] = str(root)
TOL = 1e-4
print(f'[spatial] Blender {bpy.app.version_string}', flush=True)


def fresh():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def bounds(obj):
    bpy.context.view_layer.update()
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    corners = [evaluated.matrix_world @ Vector(c) for c in evaluated.bound_box]
    return Vector([min(c[i] for c in corners) for i in range(3)]), Vector([max(c[i] for c in corners) for i in range(3)])


def size(obj):
    low, high = bounds(obj)
    return high - low


def close(a, b, tol=TOL):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def local(obj):
    return (tuple(obj.location), tuple(obj.rotation_euler), tuple(obj.rotation_quaternion),
            tuple(obj.rotation_axis_angle), tuple(obj.scale))


def refused(call, *words):
    try:
        call()
    except ValueError as error:
        assert all(word in str(error) for word in words), (str(error), words)
        return str(error)
    raise AssertionError(f'accepted invalid input: {words}')


def box(name, location=(0, 0, 0), dims=(1, 1, 1), rotation=(0, 0, 0)):
    bpy.ops.mesh.primitive_cube_add(size=1, location=location, rotation=rotation)
    obj = bpy.context.object
    obj.name, obj.scale = name, dims
    bpy.context.view_layer.update()
    return obj


# ── align ─────────────────────────────────────────────────────────────────────
fresh()
base = box('Base', (1, 2, 0), (2, 1, .5), rotation=(0, 0, math.radians(30)))
holder = bpy.data.objects.new('Holder', None)
bpy.context.scene.collection.objects.link(holder)
holder.location, holder.rotation_euler, holder.scale = (3, -1, 2), (0, math.radians(20), math.radians(45)), (1, 2, 1)
part = box('Part', (0, 0, 0), (.3, .4, .2), rotation=(math.radians(10), 0, math.radians(25)))
part.parent = holder
bpy.context.view_layer.update()
base_low, base_high = bounds(base)
rotation, scale = tuple(part.rotation_euler), tuple(part.scale)
# Rest on top, centered in X only: Y stays where it was.
y_before = sum(bounds(part)[i].y for i in (0, 1)) / 2
assert br.align(part, 'Base', axes='Z', anchor='MIN', target_anchor='MAX', offset=(0, 0, .01)) == part
br.align(part, base, axes='X')
low, high = bounds(part)
assert abs(low.z - (base_high.z + .01)) < TOL, low.z
assert abs((low.x + high.x) / 2 - (base_low.x + base_high.x) / 2) < TOL
assert abs((low.y + high.y) / 2 - y_before) < TOL, 'an unchosen axis moved'
assert tuple(part.rotation_euler) == rotation and tuple(part.scale) == scale and part.parent == holder
assert close(bounds(base)[0], base_low), 'the target moved'
# Attach to the +X face, then to a world point; units convert offsets.
br.align(part, base, axes='X', anchor='MIN', target_anchor='MAX')
assert abs(bounds(part)[0].x - base_high.x) < TOL
br.align(part, (0, 0, 0), axes='Z', anchor='MIN')
assert abs(bounds(part)[0].z) < TOL, 'grounding on a point'
bpy.context.scene.unit_settings.scale_length = .01
br.align(part, (0, 0, 0), axes='Z', anchor='MIN', offset=(0, 0, .05), units='m')
assert abs(bounds(part)[0].z - 5) < TOL, 'five centimetres are five Blender units here'
bpy.context.scene.unit_settings.scale_length = 1
# Invalid input changes nothing.
state = local(part)
refused(lambda: br.align(part, base, axes='XW'), 'axes')
refused(lambda: br.align(part, base, axes='XX'), 'axes')
refused(lambda: br.align(part, base, axes=''), 'axes')
refused(lambda: br.align(part, base, anchor='TOP'), 'anchor')
refused(lambda: br.align(part, base, target_anchor=None), 'target_anchor')
refused(lambda: br.align(part, base, offset=(0, float('nan'), 0)), 'finite')
refused(lambda: br.align(part, base, axes='X', offset=(0, 1, 0)), 'not zero')  # An offset on an unchosen axis.
refused(lambda: br.align(part, part), 'itself')
refused(lambda: br.align(part, holder), 'no bounding box')
refused(lambda: br.align(part, (1, 2)), 'three')
refused(lambda: br.align(part, base, units='ft'), 'units')
refused(lambda: br.align('Missing', base), 'not an object')
child = box('Child', (5, 5, 5), (.1, .1, .1))
child.parent = base
refused(lambda: br.align(base, child), 'parent of "Child"')
assert local(part) == state, 'a refused call changed the object'
# A constraint that fights the move: the exact local transform comes back.
limit = part.constraints.new('LIMIT_LOCATION')
limit.use_max_z, limit.max_z = True, 1.0
bpy.context.view_layer.update()
state = local(part)
refused(lambda: br.align(part, (0, 0, 50), axes='Z', anchor='MIN'), 'restored')
assert local(part) == state, 'rollback did not restore the local transform'
part.constraints.remove(limit)
print('[spatial] align: parented, rotated, anchors, faces, point, units, invalid input, hierarchy, rollback', flush=True)

# ── match_dimensions ──────────────────────────────────────────────────────────
fresh()
target = box('Target', (0, 0, 0), (2, 3, 4), rotation=(0, 0, math.radians(17)))
want = size(target)
crate = box('Crate', (5, 0, 0), (1, 1, 1))
twin = bpy.data.objects.new('Crate twin', crate.data)  # Shared mesh data.
bpy.context.scene.collection.objects.link(twin)
twin.location = (9, 0, 0)
vertices = [tuple(v.co) for v in crate.data.vertices]
twin_size = size(twin)
location = tuple(crate.location)
assert br.match_dimensions(crate, 'Target', axes='XZ') == crate
assert close(size(crate), (want.x, 1, want.z)), size(crate)
assert tuple(crate.location) == location, 'match_dimensions moved the origin'
assert [tuple(v.co) for v in crate.data.vertices] == vertices and close(size(twin), twin_size), 'shared data changed'
# Square rotations (90 degree steps) and negative scale map local to world axes.
turned = box('Turned', (0, 6, 0), (1, 2, 3), rotation=(0, 0, math.radians(90)))
turned.scale.x = -1
br.match_dimensions(turned, target, axes='XYZ')
assert close(size(turned), want), (size(turned), want)
assert turned.scale.x < 0, 'mirroring was lost'
# Free rotation: independent axes are refused, uniform works on one axis.
tilted = box('Tilted', (0, -6, 0), (1, 2, 3), rotation=(0, 0, math.radians(30)))
state = local(tilted)
refused(lambda: br.match_dimensions(tilted, target, axes='X'), 'rotated', 'uniform=True')
assert local(tilted) == state
ratio = tilted.scale.y / tilted.scale.x
br.match_dimensions(tilted, target, axes='Z', uniform=True)
assert abs(size(tilted).z - want.z) < TOL and abs(tilted.scale.y / tilted.scale.x - ratio) < 1e-6
refused(lambda: br.match_dimensions(tilted, target, axes='XZ', uniform=True), 'one uniform scale')
# A sheared object (rotated child of a non-uniformly scaled parent).
shear_parent = bpy.data.objects.new('Shear parent', None)
bpy.context.scene.collection.objects.link(shear_parent)
shear_parent.scale = (1, 3, 1)
sheared = box('Sheared', (0, 0, 9), (1, 1, 1), rotation=(0, 0, math.radians(40)))
sheared.parent = shear_parent
refused(lambda: br.match_dimensions(sheared, target, axes='Y'), 'sheared')
br.match_dimensions(sheared, target, axes='Y', uniform=True)
assert abs(size(sheared).y - want.y) < TOL
# Invalid input.
flat = bpy.data.objects.new('Flat', bpy.data.meshes.new('Flat'))
bpy.context.scene.collection.objects.link(flat)
refused(lambda: br.match_dimensions(flat, target), 'no X extent')
refused(lambda: br.match_dimensions(crate, crate), 'itself')
refused(lambda: br.match_dimensions(crate, target, axes='Q'), 'axes')
refused(lambda: br.match_dimensions(crate, target, uniform='yes'), 'uniform')
refused(lambda: br.match_dimensions(crate, shear_parent), 'no bounding box')
kid = box('Kid', (3, 3, 3), (.2, .2, .2))
kid.parent = crate
refused(lambda: br.match_dimensions(crate, kid), 'parent of "Kid"')
# Rollback against a scale constraint.
limit = crate.constraints.new('LIMIT_SCALE')
limit.use_max_x, limit.max_x = True, 1.0
bpy.context.view_layer.update()
state = local(crate)
refused(lambda: br.match_dimensions(crate, target, axes='X'), 'restored')
assert local(crate) == state
print('[spatial] match_dimensions: independent, square rotations, mirror, uniform, shear, shared data, rollback',
      flush=True)

# ── distribute ────────────────────────────────────────────────────────────────
fresh()
widths = (1.0, .4, 2.0, .7, 1.3)
spots = (0, 7, 2.5, 12, 4)  # Not in order: distribute sorts by position.
posts = [box(f'Post {i}', (x, i * .1, 0), (w, .5, .5)) for i, (w, x) in enumerate(zip(widths, spots))]
posts[2].modifiers.new('Twice', 'ARRAY').count = 2  # Evaluated bounds, not mesh data.
shared = bpy.data.objects.new('Shared post', posts[0].data)
bpy.context.scene.collection.objects.link(shared)
shared.location = (9.5, 0, 0)
frame = bpy.data.objects.new('Frame', None)  # A rotated, scaled parent outside the list.
bpy.context.scene.collection.objects.link(frame)
frame.rotation_euler, frame.scale = (0, 0, math.radians(90)), (2, 2, 2)
bpy.context.view_layer.update()
posts[3].parent = frame
posts[3].matrix_parent_inverse = frame.matrix_world.inverted()
members = posts + [shared]
bpy.context.view_layer.update()
before = {obj: bounds(obj) for obj in members}
others = {obj: (tuple(obj.rotation_euler), tuple(obj.scale)) for obj in members}
ordered = br.distribute(members, axis='X')
assert [o.name for o in ordered] == [o.name for o in sorted(members, key=lambda o: sum(before[o][i].x for i in (0, 1)))]
assert close(bounds(ordered[0])[0], before[ordered[0]][0]) and close(bounds(ordered[-1])[1], before[ordered[-1]][1])
gaps = [bounds(b)[0].x - bounds(a)[1].x for a, b in zip(ordered, ordered[1:])]
assert max(gaps) - min(gaps) < TOL and min(gaps) > 0, gaps
for obj in members:
    assert abs(bounds(obj)[0].y - before[obj][0].y) < TOL and abs(bounds(obj)[0].z - before[obj][0].z) < TOL
    assert (tuple(obj.rotation_euler), tuple(obj.scale)) == others[obj]
# An explicit gap anchored at the first.
first = bounds(ordered[0])[0].x
again = br.distribute(members, axis='X', gap=.25)
assert abs(bounds(again[0])[0].x - first) < TOL
gaps = [bounds(b)[0].x - bounds(a)[1].x for a, b in zip(again, again[1:])]
assert all(abs(g - .25) < TOL for g in gaps), gaps
# Too wide for fixed endpoints, and other invalid input: nothing moves.
states = {obj: local(obj) for obj in members}
squeeze = [box(f'Wide {i}', (i * .5, 4, 0), (2, .5, .5)) for i in range(3)]
squeeze_states = [local(obj) for obj in squeeze]
refused(lambda: br.distribute(squeeze), 'overlap')
assert [local(obj) for obj in squeeze] == squeeze_states
refused(lambda: br.distribute(members, gap=-.1), 'negative')
refused(lambda: br.distribute(members, gap=float('inf')), 'finite')
refused(lambda: br.distribute(members, axis='XY'), 'axis')
refused(lambda: br.distribute(members[:2]), 'at least three')
refused(lambda: br.distribute(members + [members[0]]), 'twice')
refused(lambda: br.distribute('Post 0'), 'list')
refused(lambda: br.distribute(members + [frame]), 'no bounding box')
nested = box('Nested', (20, 0, 0), (.3, .3, .3))
nested.parent = posts[1]
refused(lambda: br.distribute(members + [nested]), 'parent of "Nested"')
assert {obj: local(obj) for obj in members} == states
# Atomic rollback: one constrained member restores every member, including those already moved.
limit = posts[4].constraints.new('LIMIT_LOCATION')
limit.use_max_x, limit.max_x = True, bounds(posts[4])[0].x + .01
bpy.context.view_layer.update()
states = {obj: local(obj) for obj in members}
refused(lambda: br.distribute(members, axis='X', gap=1.0), 'restored')
assert {obj: local(obj) for obj in members} == states, 'a failed distribute left objects moved'
posts[4].constraints.remove(limit)
print('[spatial] distribute: sorting, modifiers, shared data, parented, fixed ends, gap, overlap, rollback', flush=True)

# ── Other scenes ──────────────────────────────────────────────────────────────
other = bpy.data.scenes.new('Other scene')
other.collection.objects.link(posts[1])
states = {obj: local(obj) for obj in members}
refused(lambda: br.distribute(members), 'also in scene')
refused(lambda: br.align(posts[1], posts[0]), 'also in scene')
refused(lambda: br.match_dimensions(posts[1], posts[0]), 'also in scene')
assert {obj: local(obj) for obj in members} == states
other.collection.objects.unlink(posts[1])
bpy.data.scenes.remove(other)
print('[spatial] other scenes: shared objects refused before any change', flush=True)

# ── A generated assembly through general.execute in a factory scene ──────────
fresh()
script = """
top = br.cube('Desk Top', location=(0, 0, 3), dimensions=(1.6, .8, .04))
gauge = br.cube('Height Gauge', location=(4, 0, 0), dimensions=(.1, .1, .72))
br.align(top, (0, 0, .72), axes='Z', anchor='MIN')
legs = []
for sx, ox in (('MIN', .03), ('MAX', -.03)):
    for sy, oy in (('MIN', .03), ('MAX', -.03)):
        leg = br.cube('Desk Leg', location=(-3, -3, 0), dimensions=(.05, .05, .2))
        br.match_dimensions(leg, gauge, axes='Z')
        br.align(leg, top, axes='X', anchor=sx, target_anchor=sx, offset=(ox, 0, 0))
        br.align(leg, top, axes='Y', anchor=sy, target_anchor=sy, offset=(0, oy, 0))
        br.align(leg, top, axes='Z', anchor='MAX', target_anchor='MIN')
        legs.append(leg)
drawers = [br.cube(f'Drawer {i}', location=(3 + i, 0, 0), dimensions=(.26 + .05 * i, .5, .15)) for i in range(4)]
for drawer in drawers:
    br.align(drawer, top, axes='Z', anchor='MAX', target_anchor='MIN')
    br.align(drawer, top, axes='Y', anchor='MAX', target_anchor='MAX', offset=(0, -.1, 0))
br.align(drawers[0], top, axes='X', anchor='MIN', target_anchor='MIN', offset=(.1, 0, 0))
drawers = br.distribute(drawers, axis='X', gap=.02)
result = dict(top=top.name, legs=[o.name for o in legs], drawers=[o.name for o in drawers])
"""
ran = general.execute(str(root), script, 'Spatial assembly')
assert not ran.get('failed'), ran.get('error', ran)
names = ran['result']
top = bpy.data.objects[names['top']]
t_low, t_high = bounds(top)
assert close(size(top), (1.6, .8, .04)) and abs(t_low.z - .72) < TOL, (size(top), t_low)
for name in names['legs']:
    leg = bpy.data.objects[name]
    low, high = bounds(leg)
    assert close(size(leg), (.05, .05, .72)), (name, size(leg))
    assert abs(low.z) < TOL and abs(high.z - t_low.z) < TOL, (name, low.z, high.z)
    assert t_low.x + .03 - TOL <= low.x and high.x <= t_high.x - .03 + TOL, name
    assert t_low.y + .03 - TOL <= low.y and high.y <= t_high.y - .03 + TOL, name
corners = {(round(bounds(bpy.data.objects[n])[0].x, 4), round(bounds(bpy.data.objects[n])[0].y, 4)) for n in names['legs']}
assert len(corners) == 4, corners
drawers = [bpy.data.objects[n] for n in names['drawers']]
assert abs(bounds(drawers[0])[0].x - (t_low.x + .1)) < TOL
gaps = [bounds(b)[0].x - bounds(a)[1].x for a, b in zip(drawers, drawers[1:])]
assert all(abs(g - .02) < TOL for g in gaps), gaps
for drawer in drawers:
    low, high = bounds(drawer)
    assert low.x >= t_low.x + .08 - TOL and high.x <= t_high.x - .08 + TOL
    assert abs(high.z - t_low.z) < TOL and abs(high.y - (t_high.y - .1)) < TOL, drawer.name
checks = ran['progress']['checks']
assert checks['status'] == 'passed', checks
kinds = {item['check'] for item in checks['items']}
assert kinds <= {'align', 'match_dimensions', 'distribute'} and checks['omitted'] > 0, checks
assert all(len(str(item)) < 300 for item in checks['items']), 'progress checks are not compact'
# A failing call inside a job leaves the job's objects where they were and reports the reason.
bad = general.execute(str(root), f"br.distribute({names['drawers']!r}, gap=-1)", 'Bad spacing')
assert bad.get('failed') and 'negative' in bad['error'], bad
assert [round(g, 6) for g in [bounds(b)[0].x - bounds(a)[1].x for a, b in zip(drawers, drawers[1:])]] == \
    [round(g, 6) for g in gaps]
print('[spatial] assembly: desk legs, height, corners, drawer gaps, compact checks, failed job', flush=True)
print('[spatial] all passed', flush=True)
