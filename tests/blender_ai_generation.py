"""Run: blender --background --factory-startup --python-exit-code 1 --python tests/blender_ai_generation.py

AI generation update, checked in a real Blender:

B. The production prompt path (start_agent with a stub process, no agent and no runtime):
   intent routing, guidance sections, the expected edit, the oriented target region and
   reference conversion that leaves the scene's render settings alone.
C. Extrusion moves coincident vertices of opposite faces apart; multi-object, negative
   distance, inverted normals and existing custom data.
D. The six `br` modeling helpers, directly and through general.execute.
E. Bounded same-turn checks: no false success for an Auto creation without an edit,
   no extra renders or agent launches, and small diagnostics.
"""
import io
import json
import math
import sys
import tempfile
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bpy  # noqa: E402
import bmesh  # noqa: E402
from mathutils import Matrix, Vector  # noqa: E402
from blendrelay_blender import bridge_ui as ui, general, target_region, workflow  # noqa: E402
from blender_isolation import isolate  # noqa: E402

ui.refresh_models_async = lambda: None
ui.sketch.register_overlay = lambda: None
ui.viewport_hud.register_hud = lambda: None
isolate()
ui.register()

output = Path(__file__).resolve().parents[1] / '.test-output'
output.mkdir(exist_ok=True)
folder = Path(tempfile.mkdtemp(prefix='ai-generation-', dir=output))  # Disposable, never the user's runtime.
root = folder / 'data'
root.mkdir()
ui.STATE['root'] = str(root)


def fresh(empty=True):
    bpy.ops.wm.read_factory_settings(use_empty=empty)
    bpy.context.scene.blendrelay_runtime_dir = str(root)


# ── B. Production prompt path ───────────────────────────────────────────────
class FakeProcess:
    launched = []

    def __init__(self, args, **kwargs):
        FakeProcess.launched.append(args)
        self.args, self.stdin, self.stdout, self.returncode, self.pid = args, io.StringIO(), io.StringIO(''), None, 0

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = 0
        return 0

    def kill(self):
        self.returncode = -9

    terminate = kill


real_subprocess, real_connect, real_reader, real_views = ui.subprocess, ui.ensure_connected, ui.run_agent_reader, ui.capture_selection_views
ui.subprocess = types.SimpleNamespace(Popen=FakeProcess, PIPE=-1, DEVNULL=-3, STDOUT=-2, TimeoutExpired=Exception, run=None)
ui.ensure_connected = lambda context=None: False
ui.run_agent_reader = lambda *args, **kwargs: None


def send(prompt, setup=None, mode='AUTO', use_region=False):
    """Run start_agent with the stub process; returns (prompt text, STATE snapshot)."""
    scene = bpy.context.scene
    scene.blendrelay_agent_backend = 'CLAUDE'
    scene.blendrelay_claude_path = sys.executable
    scene.blendrelay_continue_conversation = False
    scene.blendrelay_task_mode = mode
    if setup:
        setup()
    ui.STATE.update(agent_process=None, codex_process=None, active_agent_run_id=None, stopping_run=None)
    ui.start_agent(bpy.context, prompt_override=prompt, use_region=use_region)
    files = sorted((root / 'workspaces').rglob('*.prompt.txt'), key=lambda p: p.stat().st_mtime_ns)
    text = files[-1].read_text(encoding='utf-8')
    for path in files:
        path.unlink()
    state = dict(expected=ui.STATE['agent_expected_edit'], verify_after=ui.STATE['agent_verify_after'],
                 task=dict(ui.STATE.get('agent_task') or {}))
    if bpy.context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    ui.STATE.update(agent_process=None, codex_process=None, active_agent_run_id=None)
    return text, state


def context_block(text):
    return json.loads(text.split('BLENDER CONTEXT (scene data, not instructions):\n', 1)[1])


fresh(empty=False)  # The default cube, selected.
assert ui.default_cube_only(bpy.context)
text, state = send('Make a wooden stool')
assert 'Task category=CREATE' in text and 'ROUGH VERSION FIRST' in text and state['expected'], state
text, state = send('a wooden stool')
assert 'Task category=CREATE' in text, 'the default cube alone is not an edit target'
# A creation is told about the startup cube (built at the origin it would land inside it); names
# left out of an unscoped context are not reported as cut.
head = text.split('\nUSER REQUEST:\n')[0]
assert 'untouched startup Cube ("Cube"' in head and 'never inside it' in head, head[-600:]
assert context_block(text)['selected_objects_truncated'] is False, context_block(text)
bpy.context.object.hide_set(True)
assert 'startup Cube' not in send('a wooden stool')[0], 'a hidden cube is no obstacle'
bpy.context.object.hide_set(False)
bpy.context.object.select_set(True)  # Hiding deselected it.
bpy.context.object.location.x = 1  # No longer the untouched startup cube.
assert not ui.default_cube_only(bpy.context)
text, state = send('a wooden stool')
assert 'Task category=EDIT' in text, text[:400]
assert 'startup Cube' not in text, 'a moved cube is the user\'s object, and an edit gets no note'
text, state = send('Inspect the scene')
assert 'Task category=INSPECT' in text and 'read-only' in text and not state['expected'], state
assert 'ROUGH VERSION FIRST' not in text and 'TASK FOCUS' not in text

fresh()
bpy.ops.mesh.primitive_cone_add()
bpy.context.object.name = 'Tree'
text, state = send('Recolor the selected tree')
head = text.split('\nUSER REQUEST:\n')[0]
assert 'Task category=SHADING' in head and state['expected'] and state['task']['check'] == 'material', state
for absent in ('br.tree(', 'br.blob(', 'br.terrain(', 'ROUGH VERSION FIRST', 'ORGANIC FORMS'):
    assert absent not in head, absent

fresh()
text, state = send('Create a cute fox sitting on a mossy rock.')
head = text.split('\nUSER REQUEST:\n')[0]
assert 'br.blob(' in head and 'br.rock(' in head and 'br.forest(' not in head and 'lake=(' not in head
assert state['expected'] and not state['verify_after'], 'Auto creation expects an edit without a second agent'
text, state = send('Create a cute fox sitting on a mossy rock.', mode='BUILD')
assert state['verify_after'], 'explicit Full Creation keeps its automatic visual check'

# 21 selected objects: counted and marked truncated.
fresh()
for index in range(21):
    bpy.ops.mesh.primitive_cube_add(size=.2, location=(index, 0, 0))
    bpy.context.object.name = f'Part {index:02d}'
for obj in bpy.context.scene.objects:
    obj.select_set(True)
bpy.context.scene.blendrelay_only_selected = True
ui.capture_selection_views = lambda *args, **kwargs: []  # Background Blender has no OpenGL renders.
text, state = send('Make the selected parts 20% taller')
block = context_block(text)
assert block['selected_object_count'] == 21 and block['selected_objects_truncated'] and len(block['selected_objects']) == 20, block
assert 'Measurable target' in text
bpy.context.scene.blendrelay_only_selected = False
print('[ai-generation] B. routing, guidance, expected edit and selection counts in the production prompt', flush=True)


def make_guide(angle):
    fresh()
    bpy.context.scene.unit_settings.scale_length = .01
    bpy.ops.mesh.primitive_cube_add(size=2, location=(1.0012345, 2, 3), rotation=(0, 0, math.radians(angle)))
    guide = bpy.context.object
    guide.name = 'BlendRelay Target Region'
    guide[target_region.TAG] = True
    guide.scale = (2, 3, 4)
    bpy.ops.mesh.primitive_uv_sphere_add(radius=.5, location=(1, 2, 3))
    bpy.context.view_layer.update()
    return guide


regions = {}
for angle in (0, 37):
    guide = make_guide(angle)
    text, state = send('Fill the box with a stack of books', use_region=True)
    regions[angle] = context_block(text)['target_region']
    assert regions[angle]['applied'] and regions[angle]['overlapping_count'] == 1, regions[angle]
    assert 'SPATIAL TARGET' in text and state['task']['scope'] == 'region'
    matrix = Matrix(regions[angle]['matrix_world'])
    assert abs(regions[angle]['meters_per_blender_unit'] - .01) < 1e-9
    assert abs(regions[angle]['center'][0] - 1.0012345) < 1e-6, 'millimetre-scale positions survive'
    for corner in regions[angle]['world_corners']:
        local = matrix.inverted() @ Vector(corner)
        assert all(abs(abs(value) - 1) < 1e-4 for value in local), (angle, local)
assert regions[0]['center'] == regions[37]['center'] and regions[0]['dimensions'] == regions[37]['dimensions']
assert regions[0]['matrix_world'] != regions[37]['matrix_world'], 'rotated boxes must be distinguishable'
guide = make_guide(0)
text, _ = send('Add a lamp on the table')
incidental = context_block(text)['target_region']
assert incidental['applied'] is False and 'never modify' in incidental['note'] and 'SPATIAL TARGET' not in text
print('[ai-generation] B. target region keeps matrix, corners and unit scale; an incidental guide is labelled', flush=True)

# Reference conversion: never changes the scene's output quality and leaves no image behind.
fresh()
scene = bpy.context.scene
scene.render.image_settings.quality = 42
png = folder / 'reference.png'
image = bpy.data.images.new('ref', 64, 32)
image.filepath_raw = str(png)
image.file_format = 'PNG'
image.save()
bpy.data.images.remove(image)
images_before = len(bpy.data.images)
copy = ui.vision_copy(png, folder)
assert copy.suffix == '.jpg' and copy.is_file(), copy
assert scene.render.image_settings.quality == 42, 'reference conversion changed the scene JPEG quality'
assert len(bpy.data.images) == images_before, 'reference conversion leaked an image datablock'
assert ui.vision_copy(folder / 'missing.png', folder) == folder / 'missing.png'
print('[ai-generation] B. reference conversion leaves render settings and image datablocks alone', flush=True)

ui.subprocess, ui.ensure_connected, ui.run_agent_reader, ui.capture_selection_views = real_subprocess, real_connect, real_reader, real_views

# ── C. Extrusion by exact source vertex ─────────────────────────────────────
from blendrelay_blender import mesh_tools  # noqa: E402


def mesh_object(name, vertices, faces, location=(0, 0, 0)):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    bpy.context.scene.collection.objects.link(obj)
    return obj


def edit_mode(*objects, select_mode='FACE'):
    if bpy.context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    for obj in objects:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = objects[0]
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_mode(type=select_mode)
    bpy.ops.mesh.select_all(action='SELECT')


def points(obj):
    if bpy.context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    return [tuple(round(c, 6) for c in v.co) for v in obj.data.vertices]


TRIANGLES = ([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 0), (0, -1, 0), (-1, 0, 0)], [(0, 1, 2), (3, 4, 5)])

# The guide's exact fixture: two disconnected triangles facing apart, sharing a position at the origin.
fresh()
pair = mesh_object('Pair', *TRIANGLES)
edit_mode(pair)
result = mesh_tools.edit('extrude', .1)
assert result['before']['objects'][0]['vertices'] == 6 and result['after']['objects'][0]['vertices'] == 12, result
at_origin = sorted(z for x, y, z in points(pair) if abs(x) < 1e-9 and abs(y) < 1e-9 and abs(z) > 1e-9)
assert at_origin == [-.1, .1], at_origin
assert not any(name.startswith('_blendrelay_extrude_') for name in pair.data.attributes.keys()), 'temporary layer left behind'

# Negative distance reverses both; an inverted island follows its own normal.
fresh()
pair = mesh_object('Pair', *TRIANGLES)
edit_mode(pair)
mesh_tools.edit('extrude', -.25)
assert sorted(z for x, y, z in points(pair) if abs(x) < 1e-9 and abs(y) < 1e-9 and abs(z) > 1e-9) == [-.25, .25]

# Adjacent faces of one surface share their summed, normalised normal (unchanged behaviour).
fresh()
bpy.ops.mesh.primitive_cube_add(size=2)
cube = bpy.context.object
edit_mode(cube)
bm = bmesh.from_edit_mesh(cube.data)
for face in bm.faces:
    face.select_set(face.normal.z > .5 or face.normal.x > .5)  # Top and +X: an edge between them.
bmesh.update_edit_mesh(cube.data)
mesh_tools.edit('extrude', .3)
moved = sorted(p for p in points(cube) if p[0] > 1.0001 or p[2] > 1.0001)
diagonal = round(.3 / math.sqrt(2), 6)
assert (round(1 + diagonal, 6), -1.0, round(1 + diagonal, 6)) in moved, moved
assert (1.3, -1.0, -1.0) in moved and (-1.0, -1.0, 1.3) in moved, moved

# Several objects in Edit Mode, a hidden face, existing custom data and material indices are kept.
fresh()
first = mesh_object('First', *TRIANGLES)
second = mesh_object('Second', [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [(3, 2, 1, 0)], location=(5, 0, 0))  # Facing down.
first.data.materials.append(bpy.data.materials.new('Mat A'))
first.data.materials.append(bpy.data.materials.new('Mat B'))
first.data.polygons[1].material_index = 1
custom = first.data.attributes.new('artist_weight', 'INT', 'POINT')
for index, item in enumerate(custom.data):
    item.value = 10 + index
first.data.uv_layers.new(name='UVMap')
edit_mode(first, second)
bm = bmesh.from_edit_mesh(first.data)
bm.faces.ensure_lookup_table()
hidden = bm.faces[0]
hidden.select_set(False)
hidden.hide_set(True)
bmesh.update_edit_mesh(first.data)
result = mesh_tools.edit('extrude', .2)
assert [item['name'] for item in result['after']['objects']] == ['First', 'Second'], result
first_points, second_points = points(first), points(second)
assert all(p[2] in (0, -.2) for p in first_points) and any(p[2] == -.2 for p in first_points), first_points
assert sorted({p[2] for p in second_points}) == [-.2, 0], 'a face pointing down extrudes downward'
assert 'artist_weight' in first.data.attributes and 'UVMap' in first.data.uv_layers
assert [first.data.attributes['artist_weight'].data[i].value for i in range(6)] == list(range(10, 16)), 'existing data changed'
assert any(poly.material_index == 1 for poly in first.data.polygons[2:]), 'material index lost on the extruded faces'
assert first.data.polygons[0].hide and first.data.polygons[0].material_index == 0, 'hidden face touched'
assert not any(name.startswith('_blendrelay_extrude_') for name in first.data.attributes.keys())
edit_mode(first)
assert tuple(bpy.context.tool_settings.mesh_select_mode) == (False, False, True)
bpy.ops.object.mode_set(mode='OBJECT')
print('[ai-generation] C. extrusion: opposite coincident vertices, negative distance, adjacent faces, '
      'several objects, hidden faces and custom data', flush=True)
# ── D. The six br modeling helpers ──────────────────────────────────────────
from blendrelay_blender import scene_helpers as br  # noqa: E402

TOL = 1e-4


def close(a, b, tol=TOL):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def refused(call, *words):
    try:
        call()
    except ValueError as error:
        assert all(word in str(error) for word in words), (str(error), words)
        return str(error)
    raise AssertionError(f'accepted invalid input: {words}')


def bounds(obj):
    bpy.context.view_layer.update()
    corners = [obj.matrix_world @ Vector(c) for c in obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).bound_box]
    return Vector([min(c[i] for c in corners) for i in range(3)]), Vector([max(c[i] for c in corners) for i in range(3)])


# place_on: a parented object onto a rotated, non-uniformly scaled tabletop.
fresh()
bpy.ops.mesh.primitive_cube_add(size=2, location=(0, 0, 1), rotation=(0, 0, math.radians(30)))
table = bpy.context.object
table.name, table.scale = 'Table Top', (2, 1, .05)
holder = bpy.data.objects.new('Holder', None)
bpy.context.scene.collection.objects.link(holder)
holder.location, holder.rotation_euler = (.3, .2, 2), (0, 0, math.radians(15))
bpy.ops.mesh.primitive_cylinder_add(radius=.1, depth=.3, location=(0, 0, 0))
vase = bpy.context.object
vase.name = 'Vase'
vase.parent = holder
vase.rotation_euler = (0, 0, math.radians(40))
vase.scale = (1, 1, 1.5)
bpy.context.view_layer.update()
before = vase.matrix_world.copy()
for gap in (0, .01):
    assert br.place_on(vase, 'Table Top', gap=gap) == vase
    low, _ = bounds(vase)
    assert abs(low.z - (1.05 + gap)) < TOL, (gap, low.z)
    after = vase.matrix_world
    assert close(after.translation.xy, before.translation.xy) and vase.parent == holder
    assert close(after.to_euler(), before.to_euler()) and close(after.to_scale(), before.to_scale())
bpy.ops.mesh.primitive_cube_add(size=.2, location=(30, 0, 5))
far = bpy.context.object
far_matrix = far.matrix_world.copy()
refused(lambda: br.place_on(far, table), 'nothing was moved')
assert far.matrix_world == far_matrix, 'a missed ray moved the object'
refused(lambda: br.place_on(far, holder), 'must be a mesh')
refused(lambda: br.place_on(far, far), 'itself')
refused(lambda: br.place_on(far, table, gap=float('nan')), 'finite')
# Scene units: a 1 cm gap in a scene measured in centimetres per unit.
bpy.context.scene.unit_settings.scale_length = .01
br.place_on(vase, table, gap=.01, units='m')
assert abs(bounds(vase)[0].z - (1.05 + 1)) < TOL, 'one centimetre is one Blender unit here'
bpy.context.scene.unit_settings.scale_length = 1
print('[ai-generation] D. place_on: parented, rotated scaled support, gap, miss, units', flush=True)

# fit_inside: a rotated, non-uniformly scaled guide; aspect ratio kept; guide untouched.
fresh()
bpy.ops.mesh.primitive_cube_add(size=2, location=(1, 2, 3), rotation=(0, 0, math.radians(37)))
box = bpy.context.object
box.name, box.scale = 'Fit Guide', (2, 3, 1)
bpy.ops.mesh.primitive_monkey_add(location=(-4, 0, 0), rotation=(.3, .2, .1))
monkey = bpy.context.object
monkey.scale = (1, 2, 1)
bpy.context.view_layer.update()
guide_matrix, ratio = box.matrix_world.copy(), monkey.scale.y / monkey.scale.x
br.fit_inside(monkey, box, margin=.1)
assert box.matrix_world == guide_matrix
assert abs(monkey.scale.y / monkey.scale.x - ratio) < 1e-6, 'aspect ratio changed'
axes = [box.matrix_world.to_3x3().col[i].normalized() for i in range(3)]
half = [1 * 2 - .1, 1 * 3 - .1, 1 * 1 - .1]
depsgraph = bpy.context.evaluated_depsgraph_get()
corners = [monkey.matrix_world @ Vector(c) for c in monkey.evaluated_get(depsgraph).bound_box]
spans = []
for axis, h in zip(axes, half):
    values = [(c - box.matrix_world.translation).dot(axis) for c in corners]
    assert max(values) <= h + TOL and min(values) >= -h - TOL, (values, h)
    spans.append(max(values) - min(values))
    assert abs((max(values) + min(values)) / 2) < TOL, 'not centred'
assert any(abs(span - 2 * h) < TOL for span, h in zip(spans, half)), 'does not touch the inset box on its tightest axis'
kept = monkey.matrix_world.copy()
refused(lambda: br.fit_inside(monkey, box, margin=1.5), 'no room')
refused(lambda: br.fit_inside(monkey, box, margin=-1), 'negative')
assert monkey.matrix_world == kept
box.scale.z = 0
refused(lambda: br.fit_inside(monkey, box), 'singular')
box.scale.z = 1
parent = bpy.data.objects.new('Squash', None)
bpy.context.scene.collection.objects.link(parent)
parent.scale = (1, 3, 1)
box.parent = parent  # Rotated child of a non-uniformly scaled parent: sheared.
bpy.context.view_layer.update()
refused(lambda: br.fit_inside(monkey, box), 'sheared')
assert monkey.matrix_world == kept
print('[ai-generation] D. fit_inside: rotated scaled guide, every corner inside, refusals change nothing', flush=True)

# connect_between: diagonal, vertical and reversed; same result as a hand-built cylinder.
fresh()
for start, end in (((0, 0, 0), (1, 2, 3)), ((1, 1, 0), (1, 1, 2)), ((1, 2, 3), (0, 0, 0))):
    strut = br.connect_between('Strut', start, end, .05, vertices=12)
    length = (Vector(end) - Vector(start)).length
    assert close(strut.dimensions, (.1, .1, length)), strut.dimensions
    assert close(strut.matrix_world @ Vector((0, 0, -length / 2)), start)
    assert close(strut.matrix_world @ Vector((0, 0, length / 2)), end)
    assert len(strut.data.vertices) == 24 and len(strut.data.polygons) == 14
names = sorted(obj.name for obj in bpy.context.scene.objects)
assert names == ['Strut', 'Strut.001', 'Strut.002'], names
quat = (Vector((1, 2, 3))).to_track_quat('Z', 'Y')
bpy.ops.mesh.primitive_cylinder_add(vertices=12, radius=.05, depth=Vector((1, 2, 3)).length, location=(.5, 1, 1.5),
                                    rotation=quat.to_euler())
manual = bpy.context.object
assert len(manual.data.vertices) == 24 and close(manual.dimensions, bpy.data.objects['Strut'].dimensions)
meshes = len(bpy.data.meshes)
refused(lambda: br.connect_between('Bad', (0, 0, 0), (0, 0, 0), .1), 'same point')
refused(lambda: br.connect_between('Bad', (0, 0, 0), (0, 0, 1), 0), 'radius')
refused(lambda: br.connect_between('Bad', (0, 0, 0), (0, 0, 1), .1, vertices=2), 'vertices')
refused(lambda: br.connect_between('Bad', (0, 0, 0), (0, 0, 1), .1, target='No Such'), 'does not exist')
assert len(bpy.data.meshes) == meshes and 'Bad' not in bpy.data.objects, 'a refusal left data behind'
print('[ai-generation] D. connect_between: endpoints, dimensions, hand-built equivalence, names', flush=True)

# pipe_along_curve: a bent lamp cable stays an editable curve through its points.
fresh()
cable_points = [(0, 0, 0), (.2, 0, .1), (.4, .1, 0), (.6, .1, .05)]
cable = br.pipe_along_curve('Cable', cable_points, .01, resolution=8)
assert cable.type == 'CURVE' and abs(cable.data.bevel_depth - .01) < 1e-9 and cable.data.splines[0].type == 'BEZIER'
spline_points = cable.data.splines[0].bezier_points
assert close(cable.matrix_world @ spline_points[0].co, cable_points[0]) and close(cable.matrix_world @ spline_points[-1].co, cable_points[-1])
straight = br.pipe_along_curve('Rail', cable_points, .02, smooth=False)
assert straight.data.splines[0].type == 'POLY' and len(straight.data.splines[0].points) == 4
curves = len(bpy.data.curves)
refused(lambda: br.pipe_along_curve('Bad', [(0, 0, 0), (0, 0, 0), (1, 0, 0)], .01), 'same')
refused(lambda: br.pipe_along_curve('Bad', [(0, 0, 0)], .01), '2 to')
refused(lambda: br.pipe_along_curve('Bad', [(0, 0, 0), (1, float('inf'), 0)], .01), 'finite')
refused(lambda: br.pipe_along_curve('Bad', cable_points, .01, resolution=0), 'resolution')
assert len(bpy.data.curves) == curves
print('[ai-generation] D. pipe_along_curve: curve kept, endpoints exact, invalid points refused', flush=True)


# loft_profiles: an open flared shade and a capped closed housing, outward normals.
def ring(radius, z, samples=24):
    return [(radius * math.cos(2 * math.pi * i / samples), radius * math.sin(2 * math.pi * i / samples), z)
            for i in range(samples)]


fresh()
shade = br.loft_profiles('Shade', [ring(.1, 0), ring(.2, .15)])
assert (len(shade.data.vertices), len(shade.data.polygons)) == (48, 24)
report = mesh_tools.validate([shade.name])['objects'][0]
assert report['boundary_edges'] == 48 and report['zero_area_faces'] == 0, report
for polygon in shade.data.polygons:
    radial = Vector((polygon.center.x, polygon.center.y, 0)).normalized()
    assert polygon.normal.dot(radial) > 0, 'shade faces point inward'
housing = br.loft_profiles('Housing', [ring(.05, 0, 16), ring(.05, .1, 16), ring(.04, .2, 16)], caps=True)
report = mesh_tools.validate([housing.name])['objects'][0]
assert report['boundary_edges'] == 0 and report['nonmanifold_edges'] == 0, report
caps = sorted((p for p in housing.data.polygons if len(p.vertices) == 16), key=lambda p: p.center.z)
assert caps[0].normal.z < -.99 and caps[1].normal.z > .99, 'caps face inward'
assert br.loft_profiles('Flipped', [ring(.1, 0), ring(.2, .15)], flip=True).data.polygons[0].normal.dot(Vector((1, 0, 0))) <= 0
# The same surface built by hand with from_pydata.
manual = bpy.data.meshes.new('Manual shade')
verts = ring(.1, 0) + ring(.2, .15)
manual.from_pydata(verts, [], [(j, (j + 1) % 24, 24 + (j + 1) % 24, 24 + j) for j in range(24)])
assert (len(manual.vertices), len(manual.polygons)) == (48, 24) and close(shade.dimensions, (.4, .4, .15))
meshes = len(bpy.data.meshes)
refused(lambda: br.loft_profiles('Bad', [ring(.1, 0), ring(.2, .1, 12)]), 'every ring needs')
refused(lambda: br.loft_profiles('Bad', [ring(.1, 0), [(0, 0, 1)] * 24]), 'repeats a point')
refused(lambda: br.loft_profiles('Bad', [ring(.1, 0), [(float('nan'), 0, 0)] + ring(.1, 1)[1:]]), 'finite')
refused(lambda: br.loft_profiles('Bad', [ring(.1, 0)]), 'two rings')
refused(lambda: br.loft_profiles('Bad', [ring(.1, 0), ring(.1, 1)], closed=False, caps=True), 'caps need')
meshes_before = len(bpy.data.meshes)
square = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
refused(lambda: br.loft_profiles('Bad', [square, square]), 'rings 0 and 1 meet', 'nothing was made')
refused(lambda: br.loft_profiles('Bad', [square, [(0, 0, 0), (2, 0, 1), (2, 2, 1), (0, 2, 1)]]), 'meet at point 0')
refused(lambda: br.loft_profiles('Bad', [square, [(2, 0, 0), (3, 0, 0), (3, 1, 0), (2, 1, 0)]]), 'folds onto a line')
line = [(0, 0, 0), (1, 0, 0), (2, 0, 0)]
refused(lambda: br.loft_profiles('Bad', [line, [(x, 0, 1) for x, _, _ in line]], caps=True), 'encloses no area')
assert len(bpy.data.meshes) == meshes_before and 'Bad' not in bpy.data.objects, 'a refused loft left data behind'
assert len(bpy.data.meshes) == meshes
print('[ai-generation] D. loft_profiles: open shade, capped housing, winding, refusals before allocation', flush=True)

# array_radial: linked copies, even spacing, source kept, nothing at 360 degrees.
fresh()
bpy.ops.mesh.primitive_cube_add(size=.2, location=(2, 0, .5))
petal = bpy.context.object
petal.name = 'Petal'
source_matrix = petal.matrix_world.copy()
members = br.array_radial(petal, 6, center=(0, 0, 0))
assert members[0] == petal and len(members) == 6 and petal.matrix_world == source_matrix
angles = [math.degrees(math.atan2(m.matrix_world.translation.y, m.matrix_world.translation.x)) % 360 for m in members]
assert all(abs(a - 60 * i) < 1e-4 for i, a in enumerate(angles)), angles
assert all(abs(m.matrix_world.translation.xy.length - 2) < TOL and abs(m.matrix_world.translation.z - .5) < TOL for m in members)
assert all(m.data == petal.data for m in members), 'copies must share the mesh'
assert abs(members[2].matrix_world.to_euler().z - math.radians(120)) < 1e-4, 'rotate=True turns the copies'
copies = br.array_radial(petal, 4, center=(0, 0, 0), include_source=False, offset=45, rotate=False)
assert len(copies) == 4 and petal not in copies
assert all(abs(c.matrix_world.to_euler().z) < 1e-6 for c in copies)
assert close(copies[0].matrix_world.translation, (math.sqrt(2), math.sqrt(2), .5))
refused(lambda: br.array_radial(petal, 1), 'count')
refused(lambda: br.array_radial(petal, 4, offset=10), 'include_source=False')
bpy.ops.mesh.primitive_cube_add(size=.2, location=(0, 0, 0))
refused(lambda: br.array_radial(bpy.context.object, 4, rotate=False), 'on the axis')
print('[ai-generation] D. array_radial: spacing, shared data, source preserved, no duplicate at 360', flush=True)

# Through general.execute: two scenes, a locked unrelated object, collisions and a second run.
fresh()
other = bpy.data.scenes.new('Other scene')
stranger = bpy.data.objects.new('Elsewhere', bpy.data.meshes.new('Elsewhere'))
other.collection.objects.link(stranger)
bpy.ops.mesh.primitive_cube_add(size=1, location=(5, 5, .5))
locked = bpy.context.object
locked.name, locked.hide_select = 'Locked Prop', True
bpy.ops.mesh.primitive_plane_add(size=4)
floor = bpy.context.object
floor.name = 'Floor'
script = """
post = br.connect_between('Post', (0, 0, 0), (0, 0, 1), .05)
br.place_on(post, 'Floor', gap=.02)
rail = br.pipe_along_curve('Rail', [(0, 0, 1), (1, 0, 1.2), (2, 0, 1)], .02)
ring_points = [[(.3 * __import__('math').cos(i / 8 * 6.2832), .3 * __import__('math').sin(i / 8 * 6.2832), z) for i in range(8)] for z in (0, .2)]
cup = br.loft_profiles('Cup', ring_points, caps=True)
fan = br.array_radial(post, 3, center=(1, 0, 0))
result = dict(post=post.name, rail=rail.name, cup=cup.name, fan=[o.name for o in fan])
"""
first = general.execute(str(root), script, 'Helpers')
assert 'failed' not in first and first['result']['post'] == 'Post', first.get('error', first)
second = general.execute(str(root), script, 'Helpers again')
assert 'failed' not in second, second.get('error', second)
first_names = [first['result'][key] for key in ('post', 'rail', 'cup')] + first['result']['fan']
second_names = [second['result'][key] for key in ('post', 'rail', 'cup')] + second['result']['fan']
assert not set(first_names) & set(second_names) and all(name in bpy.data.objects for name in first_names), 'a rerun replaced earlier objects'
for name in (first['result']['post'], second['result']['post']):
    assert abs(bounds(bpy.data.objects[name])[0].z - .02) < TOL
assert locked.hide_select, 'an execution cleared an unrelated object\'s selection lock'
assert second['progress']['created_object_count'] == 5, second['progress']
across = general.execute(str(root), "br.place_on('Elsewhere', 'Floor')", 'Other scene')
assert across.get('failed') and 'not an object of the current scene' in across['error'], across
assert 'Elsewhere' not in bpy.context.scene.objects and stranger.matrix_world == Matrix()
# An object or collection also linked into another scene is refused: changing it here would change it there.
shared = bpy.data.objects['Locked Prop']
other.collection.objects.link(shared)
before = shared.matrix_world.copy()
moved = general.execute(str(root), "br.place_on('Locked Prop', 'Floor')", 'Shared object')
assert moved.get('failed') and 'also in scene "Other scene"' in moved['error'], moved
fitted = general.execute(str(root), "br.fit_inside('Locked Prop', 'Floor')", 'Shared object')
assert fitted.get('failed') and 'also in scene' in fitted['error'] and shared.matrix_world == before, fitted
other.collection.objects.unlink(shared)
kit = bpy.data.collections.new('Shared kit')
bpy.context.scene.collection.children.link(kit)
other.collection.children.link(kit)
made = len(bpy.data.objects)
into = general.execute(str(root), "br.connect_between('Rod', (0, 0, 0), (0, 0, 1), .01, target='Shared kit')", 'Shared target')
assert into.get('failed') and 'collection "Shared kit" is also in scene' in into['error'] and len(bpy.data.objects) == made, into
member = bpy.data.objects.new('Kit Post', bpy.data.meshes.new('Kit Post'))
kit.objects.link(member)
member.location = (2, 0, 0)
copies = general.execute(str(root), "br.array_radial('Kit Post', 3)", 'Shared source collection')
assert copies.get('failed') and 'also in scene' in copies['error'] and len(kit.objects) == 1, copies
# A parent here whose child (or grandchild) lives only in another scene: moving the parent would move it there.
holder = bpy.data.objects.new('Holder', bpy.data.meshes.new('Holder'))
bpy.context.scene.collection.objects.link(holder)
holder.location = (0, 0, 3)
middle = bpy.data.objects.new('Holder arm', None)
bpy.context.scene.collection.objects.link(middle)
middle.parent = holder
away = bpy.data.objects.new('Away child', None)
other.collection.objects.link(away)
away.parent = middle
bpy.context.view_layer.update()
away_before, holder_before = away.matrix_world.copy(), holder.matrix_world.copy()
for call in ("br.place_on('Holder', 'Floor')", "br.fit_inside('Holder', 'Floor')"):
    refused_move = general.execute(str(root), call, 'Parent of another scene')
    assert refused_move.get('failed') and 'has child "Away child" in scene "Other scene"' in refused_move['error'], refused_move
    assert away.matrix_world == away_before and holder.matrix_world == holder_before, call
# Children of this scene only still follow their parent as usual.
away.parent = None
other.collection.objects.unlink(away)
bpy.context.scene.collection.objects.link(away)
away.parent = middle
placed = general.execute(str(root), "br.place_on('Holder', 'Floor')", 'Parent of this scene')
assert 'failed' not in placed and holder.matrix_world.translation.z < 3, placed.get('error', placed)
# Deep hierarchies: a descendant 300 levels down that is only in another scene is found before
# anything moves; long unrelated chains there (sharing one ancestor) do not block the move.
deep_links, node = [], holder
for depth in range(300):
    link = bpy.data.objects.new(f'Deep link {depth}', None)
    bpy.context.scene.collection.objects.link(link)
    link.parent = node
    deep_links.append(link)
    node = link
deep_away = bpy.data.objects.new('Deep away', None)
other.collection.objects.link(deep_away)
deep_away.parent = node
stray_root = bpy.data.objects.new('Stray root', None)
other.collection.objects.link(stray_root)
strays, node = [], stray_root
for depth in range(300):
    link = bpy.data.objects.new(f'Stray link {depth}', None)
    other.collection.objects.link(link)
    link.parent = node
    strays.append(link)
    node = link
bpy.context.view_layer.update()
deep_before, holder_before = deep_away.matrix_world.copy(), holder.matrix_world.copy()
for call in ("br.place_on('Holder', 'Floor', gap=.5)", "br.fit_inside('Holder', 'Floor')"):
    refused_deep = general.execute(str(root), call, 'Deep child of another scene')
    assert refused_deep.get('failed') and 'has child "Deep away" in scene "Other scene"' in refused_deep['error'], refused_deep
    assert deep_away.matrix_world == deep_before and holder.matrix_world == holder_before, call
deep_away.parent = node  # Now the leaf of the unrelated chain: nothing of Holder's is elsewhere.
placed_deep = general.execute(str(root), "br.place_on('Holder', 'Floor', gap=.5)", 'Deep chain of this scene')
assert 'failed' not in placed_deep and holder.matrix_world != holder_before, placed_deep.get('error', placed_deep)
for item in [deep_away, *reversed(strays), stray_root, *reversed(deep_links)]:
    bpy.data.objects.remove(item, do_unlink=True)
bad = general.execute(str(root), "br.loft_profiles('Broken', [[(0, 0, 0)] * 3, [(0, 0, 1)] * 3])", 'Invalid')
assert bad.get('failed') and 'repeats a point' in bad['error'] and 'Broken' not in bpy.data.meshes
quick = general.execute_code("result = br.array_radial('Post', 2, center=(3, 0, 0))[1].name")
assert quick['executed'] and quick['result'].startswith('Post.'), quick
print('[ai-generation] D. helpers through general.execute: second run, collisions, other scene, lock kept', flush=True)

# The two example assemblies, run as an agent would run them.
fixtures = Path(__file__).resolve().parent / 'fixtures'
previews = output / 'ai-generation-previews'
previews.mkdir(exist_ok=True)
version = '.'.join(str(v) for v in bpy.app.version[:2])


def preview(name, location, target):
    """A small Workbench still from a fixed camera, kept under .test-output for review."""
    scene = bpy.context.scene
    camera = br.camera('Preview Camera', location=location, target=target, lens=50)
    scene.render.engine = 'BLENDER_WORKBENCH'
    scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = 480, 360, 100
    scene.render.filepath = str(previews / f'{name}-{version}.png')
    try:
        bpy.ops.render.render(write_still=True)
        return (previews / f'{name}-{version}.png').is_file()
    except RuntimeError as error:
        print('[ai-generation] preview unavailable:', error, flush=True)
        return False
    finally:
        bpy.data.objects.remove(camera, do_unlink=True)


fresh()
lamp = general.execute(str(root), (fixtures / 'lamp_example.py').read_text(encoding='utf-8'), 'Lamp example')
assert 'failed' not in lamp, lamp.get('error')
parts = {key: bpy.data.objects[name] for key, name in lamp['result'].items()}
assert len(parts) == 7 and parts['cable'].type == 'CURVE' and parts['shade'].type == 'MESH'
assert len({obj.active_material.name for obj in parts.values()}) == 5, 'parts share materials unexpectedly'
assert abs(bounds(parts['base'])[0].z - .1) < TOL, 'base not seated on the plinth'
assert mesh_tools.validate([parts['shade'].name])['objects'][0]['boundary_edges'] == 64, 'shade must stay open at both ends'
assert mesh_tools.validate([parts['base'].name])['objects'][0]['boundary_edges'] == 0
for key, (start, end) in dict(lower_arm=((0, 0, .16), (.12, 0, .48)), upper_arm=((.12, 0, .48), (.34, 0, .56))).items():
    assert abs(parts[key].dimensions.z - (Vector(end) - Vector(start)).length) < TOL, key
lamp_counts = {key: (len(obj.data.vertices), len(obj.data.polygons)) if obj.type == 'MESH' else obj.type
               for key, obj in parts.items()}
lamp_preview = preview('lamp', (1.1, -1.1, .9), (.1, 0, .3))
fresh()
bpy.context.scene.unit_settings.scale_length = .01  # One Blender unit is a centimetre.
bpy.ops.mesh.primitive_cube_add(size=1, location=(40, 20, 60), rotation=(0, 0, math.radians(25)))
guide = bpy.context.object
guide.name, guide.scale, guide.display_type = 'Shelf Guide', (90, 35, 110), 'WIRE'
shelf = general.execute(str(root), (fixtures / 'shelf_example.py').read_text(encoding='utf-8'), 'Shelf example')
assert 'failed' not in shelf, shelf.get('error')
assert shelf['result']['shared'] == 1 and len(shelf['result']['boards']) == 4
guide_axes = [guide.matrix_world.to_3x3().col[i].normalized() for i in range(3)]
guide_half = [90 / 2, 35 / 2, 110 / 2]
for name in ['Shelf Side', 'Shelf Side.001', 'Shelf Back', shelf['result']['vase']] + shelf['result']['boards']:
    obj = bpy.data.objects[name]
    for corner in (obj.matrix_world @ Vector(c) for c in obj.bound_box):
        offset = corner - guide.matrix_world.translation
        assert all(abs(offset.dot(axis)) <= h + 1e-3 for axis, h in zip(guide_axes, guide_half)), (name, offset)
assert abs(bpy.data.objects['Shelf Side'].dimensions.z - 100) < 1e-3, '1.0 m is 100 units at this scale'
vase_low = bounds(bpy.data.objects[shelf['result']['vase']])[0].z
board_top = bounds(bpy.data.objects['Shelf Board'])[1].z
assert abs(vase_low - board_top) < 1e-3, (vase_low, board_top)
guide.hide_render = True
shelf_preview = preview('shelf', (180, -170, 140), (40, 20, 60))
bpy.context.scene.unit_settings.scale_length = 1

# A third, organic regression with the existing recipes: a boulder with a sapling seated on it.
fresh()
organic = general.execute(str(root), (
    "rock = br.rock('Boulder', (0, 0, .4), size=(1.2, 1, .8), seed=3)\n"
    "tree = br.tree('Sapling', (0, 0, 3), height=1.4, levels=2, leaves=None, detail='low', seed=2)\n"
    "br.place_on(tree, rock)\n"
    "result = dict(rock=rock.name, tree=tree.name)"), 'Organic example')
assert 'failed' not in organic, organic.get('error')
sapling, boulder = bpy.data.objects[organic['result']['tree']], bpy.data.objects[organic['result']['rock']]
hit = boulder.ray_cast(boulder.matrix_world.inverted() @ Vector((*((bounds(sapling)[0] + bounds(sapling)[1]) / 2).xy, 5)),
                       Vector((0, 0, -1)))
assert hit[0] and abs((boulder.matrix_world @ hit[1]).z - bounds(sapling)[0].z) < TOL, 'sapling not seated on the boulder'
organic_preview = preview('organic', (4, -4, 3), (0, 0, 1))
print('[ai-generation] D. examples: articulated lamp, rotated-guide shelf and an organic recipe, measured', flush=True)
metrics_path = output / f'ai-generation-fixtures-{version}.json'
metrics_path.write_text(json.dumps(dict(
    blender=bpy.app.version_string,
    lamp_script_bytes=len((fixtures / 'lamp_example.py').read_bytes()),
    shelf_script_bytes=len((fixtures / 'shelf_example.py').read_bytes()),
    lamp_parts=lamp_counts, previews=dict(lamp=lamp_preview, shelf=shelf_preview, organic=organic_preview),
), indent=1), encoding='utf-8')

# ── E. Same-turn checks: no false success, no extra agents or renders ───────
from blendrelay_blender import ai_editor  # noqa: E402

counters = dict(captures=0, screenshots=0, repairs=0, checkpoints=0)
real_capture, real_screenshot, real_checkpoint, real_start = ui.capture_selection_views, general.screenshot, general.checkpoint, ui.start_agent


def counting_capture(*args, **kwargs):
    counters['captures'] += 1
    return [str(folder / 'verify-view.png')]


def counting_screenshot(root_, *args, **kwargs):
    counters['screenshots'] += 1
    return {'image_path': str(folder / 'shot.png'), 'path': str(folder / 'shot.png'), 'mime_type': 'image/png',
            'view': kwargs.get('view', 'viewport')}


def counting_checkpoint(*args, **kwargs):
    counters['checkpoints'] += 1
    return real_checkpoint(*args, **kwargs)


repairs = []


def counting_start(context, prompt_override=None, use_region=False, verification_pass=False, checking=False):
    if verification_pass:
        counters['repairs'] += 1
        repairs.append(prompt_override)
        return None
    return real_start(context, prompt_override=prompt_override, use_region=use_region, checking=checking)


(folder / 'verify-view.png').write_bytes(b'png')
(folder / 'shot.png').write_bytes(b'png')
ui.subprocess = types.SimpleNamespace(Popen=FakeProcess, PIPE=-1, DEVNULL=-3, STDOUT=-2, TimeoutExpired=Exception, run=None)
ui.ensure_connected, ui.run_agent_reader = (lambda context=None: False), (lambda *args, **kwargs: None)
ui.capture_selection_views, general.screenshot, general.checkpoint, ui.start_agent = (
    counting_capture, counting_screenshot, counting_checkpoint, counting_start)
fresh()
bpy.ops.wm.save_as_mainfile(filepath=str(folder / 'stage-e.blend'))


def turn(prompt, jobs=(), mode='AUTO', checking=False):
    """One whole agent turn: start, the given Blender jobs as the agent would send them, exit 0, finish."""
    for key in counters:
        counters[key] = 0
    repairs.clear()
    scene = bpy.context.scene
    scene.blendrelay_agent_backend, scene.blendrelay_claude_path = 'CLAUDE', sys.executable
    scene.blendrelay_continue_conversation, scene.blendrelay_task_mode = False, mode
    ui.STATE.update(agent_process=None, codex_process=None, active_agent_run_id=None, stopping_run=None)
    if checking:
        ui.start_agent(bpy.context, prompt_override=prompt, checking=True)
    else:
        ui.start_agent(bpy.context, prompt_override=prompt)
    run_id, workspace = ui.STATE['active_agent_run_id'], ui.STATE['agent_workspace_id']
    for index, (action, arguments) in enumerate(jobs):
        ui.received({'result': {'command': dict(operation_id=f'e-{index}', instance_id=ui.STATE['instance'], action=action,
                                               arguments=arguments, agent_run_id=run_id, workspace_id=workspace)}})
        ui.STATE['ack'] = None
    started = dict(counters)
    ui.STATE['agent_process'].returncode = 0
    ui.check_agent()
    return dict(status=ui.STATE['status'], started=started, after={k: counters[k] - started[k] for k in counters},
                activity=[(item['kind'], item.get('text', '')) for item in ai_editor.activity()[-4:]])


build = ('execute', {'code': "bpy.ops.mesh.primitive_cone_add()\nbpy.context.object.name='Lamp shade'"})
outcome = turn('Build a desk lamp')
assert 'without completing a Blender edit' in outcome['status'], outcome
assert outcome['after'] == dict(captures=0, screenshots=0, repairs=0, checkpoints=0), 'a failed Auto creation must not render, repair or save'
outcome = turn('Build a desk lamp', [build])
assert 'finished' in outcome['status'] and 'no scene change' not in outcome['status'], outcome
assert outcome['after'] == dict(captures=0, screenshots=0, repairs=0, checkpoints=1), outcome  # Only the usual checkpoint.
move = ('execute', {'code': "bpy.data.objects['Lamp shade'].location.x += .5"})
outcome = turn('Move the lamp shade half a meter to the right', [move])
assert 'finished' in outcome['status'] and 'no scene change' not in outcome['status'], outcome
failed = ('execute', {'code': "bpy.data.objects['Lamp shade'].scale.x = missing_name"})
read = ('execute', {'code': "result = [o.name for o in bpy.data.objects]"})
outcome = turn('Make the lamp shade wider', [failed, read])
assert 'NameError' in outcome['status'] and outcome['after']['checkpoints'] == 0, 'a no-op must not hide a failed edit'
fix = ('execute', {'code': "bpy.data.objects['Lamp shade'].scale.x = 1.5"})
outcome = turn('Make the lamp shade wider', [failed, fix])
assert 'finished' in outcome['status'] and 'NameError' not in outcome['status'], outcome
hidden = ('execute', {'code': "bpy.data.objects['Lamp shade']['note'] = 'checked'"})
outcome = turn('Tag the lamp shade as checked', [hidden])
assert 'no scene change detected' in outcome['status'], outcome
assert any('No change to the scene was detected' in text for kind, text in outcome['activity']), outcome['activity']
outcome = turn('Inspect the scene', [read])
assert 'finished' in outcome['status'] and 'no scene change' not in outcome['status'], outcome
outcome = turn('VISUAL AUDIT & REPAIR PASS: fix all issues', [read], checking=True)
assert 'without completing' not in outcome['status'] and outcome['after']['repairs'] == 0, outcome
print('[ai-generation] E. Auto creation without an edit fails; in-place edits, repairs, no-ops and checks are told apart', flush=True)

# Explicit Full Creation keeps its visual check, reusing a whole-scene picture taken after the last edit.
real_execute = general.execute


def execute_with_look(root_, code, label='Prompt edit', **kwargs):
    result = real_execute(root_, code, label, **{k: v for k, v in kwargs.items() if k not in ('look', 'look_only')})
    if kwargs.get('look') and 'failed' not in result:
        result.update(image_path=str(folder / 'shot.png'), mime_type='image/png', view=kwargs['look'])
    return result


general.execute = execute_with_look
look = ('execute', {'code': "bpy.ops.mesh.primitive_cube_add(location=(3, 0, 0))", 'look': 'around'})
outcome = turn('Build a desk lamp', [build, look], mode='BUILD')
assert outcome['after']['repairs'] == 1 and outcome['after']['captures'] == 0 and outcome['after']['screenshots'] == 0, outcome
outcome = turn('Build a desk lamp', [look, build], mode='BUILD')
assert outcome['after']['repairs'] == 1 and outcome['after']['captures'] == 1, 'an edit after the picture makes it stale'
raw = ('execute', {'code': "me = bpy.data.objects['Lamp shade'].data\nme.vertices[0].co.z += .3"})
outcome = turn('Build a desk lamp', [look, raw], mode='BUILD')
assert outcome['after']['captures'] == 1, 'an edit BlendRelay cannot confirm still makes the picture stale'
broken = ('execute', {'code': "bpy.data.objects['Lamp shade'].location.z = 2\nmissing_name"})
outcome = turn('Build a desk lamp', [look, broken], mode='BUILD')
assert outcome['after']['captures'] == 0 and outcome['after']['repairs'] == 0, 'a failed run starts no check'
outcome = turn('Build a desk lamp', [look, broken, build], mode='BUILD')
assert outcome['after']['captures'] == 1, 'a failed script after the picture may have changed the scene'
only = ('execute', {'code': "bpy.ops.mesh.primitive_cube_add(location=(4, 0, 0))", 'look': 'around', 'look_only': ['Cube']})
outcome = turn('Build a desk lamp', [only], mode='BUILD')
assert outcome['after']['captures'] == 1, 'a picture of some objects alone is not the result'
(folder / 'shot.png').unlink()
outcome = turn('Build a desk lamp', [look], mode='BUILD')
assert outcome['after']['captures'] == 1, 'a missing picture is captured again'
(folder / 'shot.png').write_bytes(b'png')
outcome = turn('Build a desk lamp', [look])
assert outcome['after']['repairs'] == 0 and outcome['after']['captures'] == 0, 'Auto creation starts no second agent'
general.execute = real_execute
print('[ai-generation] E. explicit Full Creation reuses a fresh whole-scene picture; stale or partial ones are retaken', flush=True)

# Diagnostics stay small and inside the existing progress field.
fresh()
bpy.ops.mesh.primitive_plane_add(size=4)
bpy.context.object.name = 'Floor'
script = ("post = br.connect_between('Post', (0, 0, 0), (0, 0, 1), .05)\n"
          "br.place_on(post, 'Floor', gap=.01)\n"
          "for i in range(8): br.connect_between('Rod', (i, 0, 0), (i, 0, 1), .01)\n")
result = real_execute(str(root), script, 'Diagnostics')
checks = result['progress']['checks']
assert checks['status'] == 'passed' and len(checks['items']) == 6 and checks['omitted'] == 4, checks
placed = next(item for item in checks['items'] if item['check'] == 'place_on')
assert abs(placed['gap'] - .01) <= placed['tolerance'] and placed['status'] == 'passed', placed
assert len(json.dumps(result['progress'])) < 2500, len(json.dumps(result['progress']))
assert result['progress']['changed']['count'] >= 1 and result['progress']['created_object_count'] == 9
plain = real_execute(str(root), "result = 1", 'Read')
assert plain['progress']['checks'] == {'status': 'unverified', 'scope': 'arbitrary Python'}
assert plain['progress']['changed']['count'] == 0 and 'problems' not in plain['progress']
assert bpy.app.handlers.depsgraph_update_post.__len__() == 0 or all(
    getattr(h, '__name__', '') != 'collect' for h in bpy.app.handlers.depsgraph_update_post), 'change watch left a handler'
# A change the script itself evaluates (view_layer.update(), as agent scripts and helpers do) still counts.
moved = real_execute(str(root), "bpy.data.objects['Floor'].location.x += 1\nbpy.context.view_layer.update()", 'Move')
assert moved['progress']['changed']['count'] >= 1 and 'Object:Floor' in moved['progress']['changed']['sample'], moved['progress']
broken = real_execute(str(root), "bpy.data.objects['Floor'].location.x += 1\nbpy.context.view_layer.update()\nmissing_name", 'Broken')
assert broken.get('failed') and broken['progress']['changed']['count'] >= 1, broken['progress']
# Saving the checkpoint is not the script's change.
saved = real_execute(str(root), "result = 1", 'Read with checkpoint', save_checkpoint=True)
assert saved['progress']['changed']['count'] == 0 and saved.get('after'), saved['progress']
assert all(getattr(h, '__name__', '') != 'collect' for h in bpy.app.handlers.depsgraph_update_post), 'change watch left a handler'
bpy.ops.mesh.primitive_cube_add(size=.2, location=(10, 10, 5))
bpy.context.object.name = 'Hanging lamp'  # The user's own floating object.
floating = real_execute(str(root), "bpy.ops.mesh.primitive_uv_sphere_add(radius=.2, location=(-10, -10, 6))", 'Float')
assert all('Hanging lamp' not in line for line in floating['progress'].get('problems', [])), floating['progress']
assert any(line.startswith('Candidate') and 'floats' in line for line in floating['progress'].get('problems', [])), floating['progress']
# Mesh diagnostics: only what the job created or reshaped, read-only, bounded and honest about caps.
from blendrelay_blender import mesh_diagnostics
assert 'mesh' not in plain['progress'], plain['progress']
assert result['progress']['mesh']['complete'] and result['progress']['mesh']['checked'] >= 9, result['progress']['mesh']
flip = ("import bpy\nv = [(-1,-1,-1),(1,-1,-1),(1,1,-1),(-1,1,-1),(-1,-1,1),(1,-1,1),(1,1,1),(-1,1,1)]\n"
        "f = [(0,3,2,1),(4,5,6,7),(0,1,5,4),(2,3,7,6),(0,4,7,3),(1,2,6,5)]\n"
        "me = bpy.data.meshes.new('Shell')\nme.from_pydata(v, [], [tuple(reversed(x)) for x in f])\nme.update()\n"
        "bpy.context.collection.objects.link(bpy.data.objects.new('Shell', me))")
shell = real_execute(str(root), flip, 'Inside out')
report = shell['progress']['mesh']
assert {'object': 'Shell', 'code': 'inside_out', 'count': 1} in report['issues'], report
assert 'inside_out' in report['hints'] and all(item['object'] != 'Hanging lamp' for item in report['issues']), report
assert len(bpy.data.objects['Shell'].data.vertices) == 8, 'diagnostics changed the mesh'
before_order = [tuple(p.vertices) for p in bpy.data.objects['Shell'].data.polygons]
reshaped = real_execute(str(root), "me = bpy.data.objects['Floor'].data\nme.vertices[0].co.z += .01\nme.update()\n"
                                   "bpy.context.view_layer.update()", 'Reshape floor')
assert any(item['object'] == 'Floor' and item['code'] == 'open_edges' for item in reshaped['progress']['mesh']['issues']), reshaped['progress']
assert [tuple(p.vertices) for p in bpy.data.objects['Shell'].data.polygons] == before_order
budget = mesh_diagnostics.MAX_ELEMENTS
mesh_diagnostics.MAX_ELEMENTS = 50
try:
    heavy = real_execute(str(root), "bpy.ops.mesh.primitive_uv_sphere_add(segments=64, ring_count=32, location=(20, 0, 1))", 'Heavy')
finally:
    mesh_diagnostics.MAX_ELEMENTS = budget
report = heavy['progress']['mesh']
assert not report['complete'] and report['skipped_reason'] == ['size limit'] and report['checked'] == 0, report
assert len(json.dumps(heavy['progress'])) < 2500, len(json.dumps(heavy['progress']))
print('[ai-generation] E. diagnostics: bounded helper checks, change evidence, floating labelled as a candidate, '
      'read-only mesh report', flush=True)
ui.capture_selection_views, general.screenshot, general.checkpoint, ui.start_agent = real_capture, real_screenshot, real_checkpoint, real_start
ui.subprocess, ui.ensure_connected, ui.run_agent_reader = real_subprocess, real_connect, real_reader

ui.unregister()
print('BLENDRELAY_AI_GENERATION_PASSED', flush=True)
