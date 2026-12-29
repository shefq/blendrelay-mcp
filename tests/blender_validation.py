"""Run: blender --background --factory-startup --python-exit-code 1 --python tests/blender_validation.py

Phase 2 assembly validation (br.validate_model) in a real Blender (4.5 and 5.2): read-only
reports, a generated assembly with intentional defects repaired through general.execute,
batch rollback, refused repairs (cycles, conflicts, parents, other scenes), invalid input,
evaluated geometry checks and prompt routing. Every case starts from a factory scene.
"""
import json
import math
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bpy  # noqa: E402
from mathutils import Vector  # noqa: E402
from blender_isolation import isolate  # noqa: E402
from blendrelay_blender import bridge_ui as ui, general, scene_helpers as br, validation, workflow as w  # noqa: E402

ui.refresh_models_async = lambda: None
ui.sketch.register_overlay = lambda: None
ui.viewport_hud.register_hud = lambda: None
isolate()
ui.register()
output = Path(__file__).resolve().parents[1] / '.test-output'
output.mkdir(exist_ok=True)
root = Path(tempfile.mkdtemp(prefix='validation-', dir=output)) / 'data'  # Disposable, never the user's runtime.
root.mkdir()
ui.STATE['root'] = str(root)
TOL = 1e-4
print(f'[validation] Blender {bpy.app.version_string}', flush=True)


def fresh():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def bounds(obj):
    bpy.context.view_layer.update()
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    corners = [evaluated.matrix_world @ Vector(c) for c in evaluated.bound_box]
    return Vector([min(c[i] for c in corners) for i in range(3)]), Vector([max(c[i] for c in corners) for i in range(3)])


def local(obj):
    return (tuple(obj.location), tuple(obj.rotation_euler), tuple(obj.scale))


def states():
    return {obj.name: tuple(tuple('NaN' if x != x else x for x in vec) for vec in local(obj))
            for obj in bpy.context.scene.objects}


def refused(call, *words):
    try:
        call()
    except ValueError as error:
        assert all(word in str(error) for word in words), (str(error), words)
        return str(error)
    raise AssertionError(f'accepted invalid input: {words}')


def box(name, location=(0, 0, 0), dims=(1, 1, 1)):
    bpy.ops.mesh.primitive_cube_add(size=1, location=location)
    obj = bpy.context.object
    obj.name, obj.scale = name, dims
    bpy.context.view_layer.update()
    return obj


def codes(result):
    return [issue['code'] for issue in result['issues']]


# ── Read-only report ──────────────────────────────────────────────────────────
fresh()
box('Base', (0, 0, .5), (2, 2, 1))                 # Top face at z=1.
box('Top', (0, 0, 1.3), (1, 1, .2))                # Floats .2 above.
box('Pen', (.5, .5, .95), (.4, .4, .2))            # Sinks .15 into Base.
box('Aside', (3, 0, 1.5), (1, 1, 1))               # Not over Base: disjoint on X.
stray = box('Unrelated', (9, 9, 9))
stray.location.x = float('nan')                    # Never scanned: not listed.
gaps = [('Base', 'Top', 'Z', 0), ('Base', 'Pen', 'Z', 0), ('Base', 'Aside', 'Z', 0)]
before = states()
result = br.validate_model(['Base', 'Top', 'Pen', 'Aside', 'Ghost'], dimensions={'Base': (2, None, 1.5)}, gaps=gaps)
assert result['status'] == 'failed' and codes(result) == ['missing', 'dimension', 'floating', 'penetration', 'disjoint'], result
issues = result['issues']
assert abs(issues[2]['move_upper'] + .2) < TOL and abs(issues[3]['move_upper'] - .15) < TOL, issues
assert issues[4]['projection'][0]['axis'] == 'X' and 'never repaired' in issues[4]['hint']
assert 'approximate' in result['method'] and 'Unrelated' not in json.dumps(result)
assert result['checked'] == {'objects': 5, 'missing': 1, 'dimensions': 1, 'gaps': 3, 'gaps_passed': 0}
assert states() == before, 'read-only validation changed the scene'
# A disjoint gap blocks repair: nothing moves.
fixed = br.validate_model(['Base', 'Top', 'Pen', 'Aside'], gaps=gaps, repair=True)
assert fixed['repair']['status'] == 'refused' and 'disjoint' in fixed['repair']['reason'], fixed
assert states() == before
# A listed non-finite object is reported, not raised; many failures stay bounded.
stray.name = 'Broken'
assert codes(br.validate_model(['Base', 'Broken'])) == ['unmeasurable']
floaters = [box(f'Floater {i}', (0, 0, 2 + i * .01), (.1, .1, .1)).name for i in range(40)]
many = br.validate_model(['Base'] + floaters, gaps=[('Base', n, 'Z', 0) for n in floaters])
assert len(many['issues']) == validation.MAX_ISSUES and many['omitted_issues'] == 20, many['omitted_issues']
assert len(json.dumps(many)) < 12000, len(json.dumps(many))
print('[validation] read-only: missing, dimension, floating, penetration, disjoint, unrelated, bounded', flush=True)

# ── Generated assembly with intentional defects, repaired through general.execute ──
fresh()
script = """
names = ['Floor', 'Desk Top', 'Lamp Base', 'Lamp Shade']
br.cube('Floor', location=(0, 0, -.05), dimensions=(4, 4, .1))
br.cube('Desk Top', location=(0, 0, .9), dimensions=(1.6, .8, .04))        # Floats above the legs.
legs = []
for x in (-.7, .7):
    for y in (-.3, .3):
        legs.append(br.cube('Leg', location=(x, y, .3), dimensions=(.05, .05, .72)).name)  # Sink .06 into the floor.
br.cube('Lamp Base', location=(.5, 0, .95), dimensions=(.2, .2, .05))
br.cylinder('Lamp Shade', location=(.5, 0, 1.3), radius=.1, depth=.2)
gaps = [('Floor', leg, 'Z', 0) for leg in legs] + [(leg, 'Desk Top', 'Z', 0) for leg in legs]
gaps += [('Desk Top', 'Lamp Base', 'Z', 0), ('Lamp Base', 'Lamp Shade', 'Z', .02)]
dims = {'Desk Top': (1.6, .8, .04), 'Lamp Shade': (.2, .2, .2)}
before = br.validate_model(names + legs, dimensions=dims, gaps=gaps)
after = br.validate_model(names + legs, dimensions=dims, gaps=gaps, repair=True, geometry=True)
result = dict(before=before, after=after, legs=legs)
"""
ran = general.execute(str(root), script, 'Validated assembly')
assert not ran.get('failed'), ran.get('error', ran)
before, after, legs = ran['result']['before'], ran['result']['after'], ran['result']['legs']
assert before['status'] == 'failed' and set(codes(before)) == {'penetration', 'floating'}, before
assert after['status'] == 'passed' and after['issues'] == [], after
assert after['repair']['status'] == 'applied' and after['repair']['moved_count'] == 7, after['repair']
assert after['checked']['gaps_passed'] == 10 and after['geometry']['complete'], after
objects = bpy.data.objects
for name in legs:
    low, high = bounds(objects[name])
    assert abs(low.z) < TOL and abs(high.z - .72) < TOL, (name, low.z, high.z)
top_low, top_high = bounds(objects['Desk Top'])
assert abs(top_low.z - .72) < TOL and abs((top_high - top_low).z - .04) < TOL
assert abs(bounds(objects['Lamp Base'])[0].z - top_high.z) < TOL
assert abs(bounds(objects['Lamp Shade'])[0].z - bounds(objects['Lamp Base'])[1].z - .02) < TOL
assert abs(bounds(objects['Lamp Shade'])[0].x - .4) < TOL, 'repair moved off its axis'
checks = ran['progress']['checks']
final = [item for item in checks['items'] if item['check'] == 'validate_model']
assert [item['status'] for item in final] == ['failed', 'passed'] and final[1]['repaired'] == 7, checks
assert checks['status'] == 'partial' and all(len(str(i)) < 300 for i in checks['items'])
print('[validation] assembly: legs, desk top, lamp chain repaired and measured; geometry; compact progress', flush=True)
# No implicit correction in other jobs: a later job that only moves something leaves it moved.
again = general.execute(str(root), "bpy.data.objects['Desk Top'].location.z += .5", 'Move top')
assert not again.get('failed') and abs(bounds(objects['Desk Top'])[0].z - 1.22) < TOL

# ── Batch rollback ────────────────────────────────────────────────────────────
fresh()
box('Shelf', (0, 0, .5), (2, 2, 1))
middle = box('Middle', (0, 0, 1.5), (1, 1, .5))       # Floats .25.
upper = box('Upper', (0, 0, 2.5), (.5, .5, .5))       # Floats on Middle.
limit = upper.constraints.new('LIMIT_LOCATION')
limit.use_min_z, limit.min_z = True, 2.4                # Fights the move down.
chain = [('Shelf', 'Middle', 'Z', 0), ('Middle', 'Upper', 'Z', 0)]
before = states()
result = br.validate_model(['Shelf', 'Middle', 'Upper'], gaps=chain, repair=True)
assert result['repair']['status'] == 'rolled_back' and 'restored' in result['repair']['reason'], result['repair']
assert result['status'] == 'failed' and states() == before, 'a failed repair left objects moved'
upper.constraints.remove(limit)
assert br.validate_model(['Shelf', 'Middle', 'Upper'], gaps=chain, repair=True)['status'] == 'passed'
print('[validation] rollback: whole batch restored, then repaired without the constraint', flush=True)

# ── Refused repairs: cycles, conflicts, parents, other scenes ─────────────────
fresh()
a, b = box('A', (0, 0, 0)), box('B', (0, 0, 2))
box('S1', (-1, 0, .5)), box('S2', (1, 0, 1)), box('C', (0, 0, 3), (3, 1, 1))
before = states()
cycle = br.validate_model(['A', 'B'], gaps=[('A', 'B', 'Z', 0), ('B', 'A', 'Z', 0)], repair=True)
assert cycle['repair']['status'] == 'refused' and 'cycle' in cycle['repair']['reason'], cycle['repair']
conflict = br.validate_model(['S1', 'S2', 'C'], gaps=[('S1', 'C', 'Z', 0), ('S2', 'C', 'Z', 0)], repair=True)
assert conflict['repair']['status'] == 'refused' and 'ambiguous' in conflict['repair']['reason'], conflict['repair']
knob = box('Knob', (0, 0, 2.6), (.1, .1, .1))
knob.parent = b
knob.matrix_parent_inverse = b.matrix_world.inverted()
parented = br.validate_model(['A', 'B', 'Knob'], gaps=[('A', 'B', 'Z', 0)], repair=True)
assert parented['repair']['status'] == 'refused' and 'parent of "Knob"' in parented['repair']['reason'], parented
other = bpy.data.scenes.new('Other scene')
other.collection.objects.link(b)
shared = br.validate_model(['A', 'B'], gaps=[('A', 'B', 'Z', 0)], repair=True)
assert shared['repair']['status'] == 'refused' and 'Other scene' in shared['repair']['reason'], shared['repair']
assert br.validate_model(['A', 'B'], gaps=[('A', 'B', 'Z', 0)])['status'] == 'failed'  # Reading shared objects is fine.
other.collection.objects.unlink(b)
other.collection.objects.link(knob)                     # Only a descendant is shared.
descendant = br.validate_model(['A', 'B'], gaps=[('A', 'B', 'Z', 0)], repair=True)
assert descendant['repair']['status'] == 'refused', descendant['repair']
bpy.data.scenes.remove(other)
assert states() == before | {'Knob': local(knob)}, 'a refused repair changed the scene'
print('[validation] refused: cycle, ambiguous conflict, parent of listed part, shared scene, shared descendant', flush=True)

# ── Invalid input ─────────────────────────────────────────────────────────────
nan, inf = float('nan'), float('inf')
G = [('A', 'B', 'Z', 0)]
for call, words in (
        (lambda: br.validate_model('A'), ('list',)),
        (lambda: br.validate_model([]), ('from 1',)),
        (lambda: br.validate_model(['A', 'A']), ('twice',)),
        (lambda: br.validate_model([3]), ('object name',)),
        (lambda: br.validate_model([' ']), ('non-empty',)),
        (lambda: br.validate_model(['A'], dimensions=[(1, 1, 1)]), ('dict',)),
        (lambda: br.validate_model(['A'], dimensions={'B': (1, 1, 1)}), ('not in objects',)),
        (lambda: br.validate_model(['A'], dimensions={'A': (1, 1)}), ('three sizes',)),
        (lambda: br.validate_model(['A'], dimensions={'A': (None, None, None)}), ('skips every axis',)),
        (lambda: br.validate_model(['A'], dimensions={'A': (nan, 1, 1)}), ('finite',)),
        (lambda: br.validate_model(['A'], dimensions={'A': (-1, 1, 1)}), ('negative',)),
        (lambda: br.validate_model(['A', 'B'], gaps=('A', 'B', 'Z', 0)), ('gaps[0]',)),
        (lambda: br.validate_model(['A', 'B'], gaps=[('A', 'B', 'Z')]), ('(lower_name',)),
        (lambda: br.validate_model(['A', 'B'], gaps=[('A', 'A', 'Z', 0)]), ('itself',)),
        (lambda: br.validate_model(['A', 'B'], gaps=[('A', 'B', 'W', 0)]), ('axis',)),
        (lambda: br.validate_model(['A', 'B'], gaps=[('A', 'B', 'Z', -.1)]), ('negative',)),
        (lambda: br.validate_model(['A', 'B'], gaps=[('A', 'B', 'Z', inf)]), ('finite',)),
        (lambda: br.validate_model(['A', 'B'], gaps=G + G), ('twice',)),
        (lambda: br.validate_model(['A'], gaps=G), ('not in objects',)),
        (lambda: br.validate_model(['A'], tolerance=0), ('greater than zero',)),
        (lambda: br.validate_model(['A'], tolerance=nan), ('finite',)),
        (lambda: br.validate_model(['A'], repair='yes'), ('repair',)),
        (lambda: br.validate_model(['A'], geometry=1), ('geometry',))):
    refused(call, *words)
gone = box('Gone')
bpy.data.objects.remove(gone)
refused(lambda: br.validate_model([gone]), 'deleted')
assert states() == before | {'Knob': local(knob)}
print('[validation] invalid input refused before anything is measured', flush=True)

# ── Evaluated geometry ────────────────────────────────────────────────────────
fresh()
solid = box('Solid')
solid.modifiers.new('Smooth', 'SUBSURF').levels = 1
empty = bpy.data.objects.new('Empty Mesh', bpy.data.meshes.new('Empty Mesh'))
flat_mesh = bpy.data.meshes.new('Flat')
flat_mesh.from_pydata([(0, 0, 0), (1, 0, 0), (2, 0, 0), (0, 1, 0)], [], [(0, 1, 2), (0, 1, 3)])
flat = bpy.data.objects.new('Flat', flat_mesh)
for obj in (empty, flat):
    bpy.context.scene.collection.objects.link(obj)
geo = br.validate_model(['Solid', 'Empty Mesh', 'Flat'], geometry=True)
assert codes(geo) == ['empty_mesh', 'zero_area_faces'] and geo['issues'][1]['count'] == 1, geo
assert geo['geometry']['checked'] == 3 and geo['geometry']['complete']
assert br.validate_model(['Solid'], geometry=False).get('geometry') is None
budget = validation.MAX_GEOMETRY
validation.MAX_GEOMETRY = 30                            # The subdivided cube is larger: skipped, not passed.
try:
    capped = br.validate_model(['Solid'], geometry=True)
finally:
    validation.MAX_GEOMETRY = budget
assert capped['status'] == 'incomplete' and capped['geometry']['skipped'] == ['Solid'], capped
assert len(solid.data.vertices) == 8, 'geometry checks changed the mesh'
print('[validation] geometry: empty mesh, zero-area face, modifiers, capped work reported incomplete', flush=True)

# ── Routing: short guidance only for explicit validation, repair or assembly intent ──
def hinted(prompt, selected=False, requested='AUTO'):
    return 'br.validate_model(' in w.guidance(w.task(prompt, requested, selected), prompt)


for prompt, selected in (('Build a desk assembly and validate the parts', False),
                         ('Fix the gaps in the selected shelf', True),
                         ('Create a bookshelf and check the contacts between parts', False)):
    assert hinted(prompt, selected), prompt
LAMP = ('Create a studio product shot of a sculptural desk lamp. Give it a deep teal enamel\nshade, brushed brass hinges, '
        'an ivory ceramic base and a warm diffuser. Stage it on a\ncharcoal plinth with soft lighting and a three-quarter '
        'camera. Keep the parts separately\neditable in Blender.')
# Ordinary made-object builds name it in the compact assembly line.
for prompt in ('Build a desk lamp', LAMP, 'Create a sports car with studio lighting', 'Make a wooden stool', 'Create a bike'):
    for selected in (False, True):
        assert hinted(prompt, selected), (prompt, selected)
        assert w.ASSEMBLY_LINE in w.guidance(w.task(prompt, 'AUTO', selected), prompt), (prompt, selected)
for prompt, requested in (('Make the selected chair 15% taller', 'AUTO'), ('Add a bevel to the selected edges', 'AUTO'),
                          ('Inspect the scene', 'AUTO'), ('Recolor the selected tree', 'AUTO'),
                          ('Animate the selected fox', 'AUTO'), ('Create a cute fox sitting on a mossy rock.', 'AUTO'),
                          ('Add three oak trees behind the house', 'AUTO'), ('Rig this selected character', 'AUTO'),
                          ('Add cloth simulation', 'AUTO'),
                          ('Create a forest with a lake', 'EDIT'), ('Recolor the selected tree', 'BUILD')):
    for selected in (False, True):
        assert not hinted(prompt, selected, requested), (prompt, selected)
assert not hinted('Inspect whether the assembly is valid', True), 'read-only requests get no helpers'
assert len(w.VALIDATION_HELPERS['validate_model']) < 300
server = (Path(__file__).resolve().parents[1] / 'src' / 'blendrelay_mcp' / 'server.py').read_text(encoding='utf-8')
assert 'validate_model' not in server, 'no new MCP tool'
print('[validation] routing: made-object builds and explicit intent only, no new tool', flush=True)
print('[validation] all passed', flush=True)
