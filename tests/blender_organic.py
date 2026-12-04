"""Run: blender --background --factory-startup --python tests/blender_organic.py

Builds every recipe for natural shapes and checks what it makes.
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import bmesh
import bpy
from mathutils import Vector
from blendrelay_blender import general, scene_helpers as br

bpy.ops.wm.read_factory_settings(use_empty=True)


def open_edges(obj):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    count = sum(1 for edge in bm.edges if not edge.is_manifold)
    bm.free()
    return count


def span(obj, axis):
    values = [(obj.matrix_world @ vert.co)[axis] for vert in obj.data.vertices]
    return min(values), max(values)


# Overlapping balls become one closed surface of about the asked size.
body = br.blob('Body', [(0, 0, 1, .5), (0, .6, 1.2, .3, .5, .3)])
assert body.type == 'MESH' and open_edges(body) == 0, open_edges(body)
assert abs(span(body, 2)[0] - .5) < .05 and abs(span(body, 2)[1] - 1.5) < .06, span(body, 2)
assert all(face.use_smooth for face in body.data.polygons)

# Tubes: a mirrored chain is the same on both sides, and a rebuild replaces the object.
legs = br.skin_body('Legs', {'leg': [(.3, 0, 1, .2), (.35, 0, .5, .12), (.35, -.1, 0, .1)]}, mirror=True)
low, high = span(legs, 0)
assert abs(low + high) < .02 and high > .4, (low, high)
assert not legs.modifiers and len(legs.data.polygons) > 100
br.skin_body('Legs', {'leg': [(.3, 0, 1, .2), (.35, 0, .4, .12)]}, mirror=True)
assert len([obj for obj in bpy.data.objects if obj.name.startswith('Legs')]) == 1

# Fusing removes the parts and leaves one closed surface with one material.
skin = br.material('Skin', (.3, .6, .25, 1))
creature = br.fuse(['Body', 'Legs'], 'Creature', material=skin)
assert bpy.data.objects.get('Body') is None and bpy.data.objects.get('Legs') is None
assert open_edges(creature) == 0 and [slot.material for slot in creature.material_slots] == [skin]

# Painting a region adds a second material to some faces, not to all.
belly = br.material('Belly', (.9, .85, .6, 1))
painted = br.paint(creature, belly, center=(0, 0, 1), radius=(.6, .3, .4))
used = {face.material_index for face in creature.data.polygons}
assert 0 < painted < len(creature.data.polygons) and used == {0, 1}, (painted, used)
assert open_edges(creature) == 0
# A ray finds the surface and the way it faces there, in world space, wherever the object stands.
creature.location.x += 3
point, normal = br.surface_at(creature, (3, -5, 1), (0, 1, 0))
assert abs(point.x - 3) < .01 and -.7 < point.y < 0 and normal.y < -.5, (point, normal)
# A ray that misses gives the nearest point of the surface, so there is always somewhere to put a part.
near, _ = br.surface_at(creature, (3, -5, 9), (0, 1, 0))
assert near.z < 2 and abs(near.x - 3) < .7, near
creature.location.x -= 3

# Details are seated on the surface and follow the body.
pair = br.eyes('Eyes', creature, (.15, -.6, 1.2), radius=.06)
assert pair.parent == creature and len(pair.material_slots) == 4
assert {face.material_index for face in pair.data.polygons} == {0, 1, 2, 3}
low_x, high_x = span(pair, 0)
assert abs(low_x + high_x) < .02 and high_x > .15, (low_x, high_x)
both = len(pair.data.polygons)
assert len(br.eyes('Eyes', creature, (.15, -.6, 1.2), radius=.06, mirror=False).data.polygons) * 2 == both
grin = br.mouth('Mouth', creature, (-.15, -.6, 1.0), (.15, -.6, 1.0), smile=.5)
assert grin.parent == creature and span(grin, 0)[1] - span(grin, 0)[0] > .2
band = br.line_on('Band', creature, [(-.3, -.5, .8), (0, -.6, .8), (.3, -.5, .8)], thickness=.01)
assert len(band.data.polygons) > 20
claws = br.spikes('Claws', creature, [(.3, -.2, .1), (-.3, -.2, .1, .5)], length=.1, radius=.03)
assert claws.parent == creature and len(claws.data.polygons) >= 28
try:
    br.spikes('None', creature, [])
    raise AssertionError('spikes without places must be refused')
except ValueError:
    pass
try:
    br.paint(creature, belly)
    raise AssertionError('painting without a region must be refused')
except ValueError:
    pass

# Rocks sit on the ground; the top can be painted by direction.
stone = br.rock('Stone', (2, 0, 0), (1.5, 1.2, .7), seed=3)
assert abs(span(stone, 2)[0]) < .01 and abs(span(stone, 2)[1] - .7) < .01, span(stone, 2)
assert br.paint(stone, br.material('Moss', (.2, .4, .1, 1)), facing=(0, 0, 1), sharpness=.6) > 0
bedded = br.rock('Bedded', (4, 0, 0), 1.0, seed=3, layers=4)
assert abs(span(bedded, 2)[1] - .7) < .01

# Ground with a hill, and the height under a point.
land = br.terrain('Land', size=20, relief=.1, hill=2.0, seed=1)
assert 1.6 < br.height_at(land, 0, 0) < 2.4 and abs(br.height_at(land, 9, 0)) < .5
# The patch is round unless a square is asked for.
assert max(vert.co.xy.length for vert in land.data.vertices) < 10.01
square = br.terrain('Square', size=20, round=False)
assert max(vert.co.xy.length for vert in square.data.vertices) > 14
bpy.data.objects.remove(square)

# A tree of the asked height, with its crown as a child; a bare one has none.
# Materials for natural surfaces: made from nodes, refused for a kind that does not exist.
fur = br.natural_material('Fur', (.8, .3, .1, 1), 'fur')
assert any(node.type == 'BUMP' for node in fur.node_tree.nodes) and fur.diffuse_color[0] > .7
mossy = br.natural_material('Mossy', (.3, .3, .3, 1), 'rock', top=(.2, .4, .1, 1))
assert any(node.type == 'MIX' for node in mossy.node_tree.nodes) and not any(node.type == 'MIX' for node in fur.node_tree.nodes)
assert mossy.node_tree.nodes['Principled BSDF'].inputs['Base Color'].is_linked
try:
    br.natural_material('Wrong', (1, 1, 1, 1), 'plastic')
    raise AssertionError('an unknown kind must be refused')
except ValueError:
    pass

oak = br.tree('Oak', (0, 0, 2), height=6, seed=2)
crown = bpy.data.objects.get('Oak Leaves')
assert crown is not None and crown.parent == oak and len(crown.data.polygons) > 500
assert 7.5 < max(span(oak, 2)[1], span(crown, 2)[1]) < 8.6, (span(oak, 2), span(crown, 2))
assert len(oak.data.polygons) > 2000 and not oak.modifiers
br.tree('Oak', (0, 0, 2), height=6, seed=2, leaves=None)
assert bpy.data.objects.get('Oak Leaves') is None
canopy = br.tree('Round', (5, 0, 0), height=4, leaves='canopy')
assert bpy.data.objects['Round Leaves'].parent == canopy
# The crown is as wide as asked, and the dark inside of the leaves follows a leaf material made of nodes.
leafy = br.natural_material('Oak green', (.1, .4, .1, 1), 'leaf')
broad = br.tree('Broad', (0, 12, 0), height=6, crown_width=1.4, levels=3, foliage=leafy)
narrow = br.tree('Narrow', (12, 12, 0), height=6, crown_width=.5, levels=3)
width = lambda name: span(bpy.data.objects[name + ' Leaves'], 0)[1] - span(bpy.data.objects[name + ' Leaves'], 0)[0]
assert width('Broad') > width('Narrow') * 1.8, (width('Broad'), width('Narrow'))
shade = bpy.data.materials['Oak green Shade']
assert [slot.material for slot in bpy.data.objects['Broad Leaves'].material_slots] == [leafy, shade]
assert any(node.type == 'HUE_SAT' and node.inputs['Value'].default_value < .5 for node in shade.node_tree.nodes)
assert shade.diffuse_color[1] < leafy.diffuse_color[1] * .5

# Detail sets the weight of a tree; a hollow is a dark patch that belongs to the trunk.
weight = lambda wood: len(wood.data.polygons) + len(bpy.data.objects[wood.name + ' Leaves'].data.polygons)
light, full = br.tree('Light', (20, 0, 0), height=6, detail='low', seed=5), br.tree('Full', (26, 0, 0), height=6, detail='high', seed=5)
assert weight(light) < 60000 and weight(full) > weight(light) * 2.5, (weight(light), weight(full))
holed = br.tree('Holed', (32, 0, 0), height=6, hollow=True, leaves=None)
assert bpy.data.objects['Holed Hollow'].parent == holed
try:
    br.tree('Wrong', height=5, detail='huge')
    raise AssertionError('an unknown detail must be refused')
except ValueError:
    pass
# New things go into the active collection.
group = bpy.data.collections.new('Group')
bpy.context.scene.collection.children.link(group)
bpy.context.view_layer.active_layer_collection = bpy.context.view_layer.layer_collection.children['Group']
assert br.rock('Grouped', (0, 30, 0)).users_collection == (group,)
bpy.context.view_layer.active_layer_collection = bpy.context.view_layer.layer_collection

shrub = br.bush('Shrub', (3, 3, 0), radius=.5)
assert len(shrub.material_slots) == 2 and span(shrub, 2)[1] < 1.2

# Scattering makes instances, about as many as asked, and hides the originals.
meadow = br.grass('Meadow', land, count=800, height=.2, seed=1)
graph = bpy.context.evaluated_depsgraph_get()
copies = sum(1 for item in graph.object_instances if item.is_instance and item.parent and item.parent.original == meadow)
assert 500 < copies < 1100 and meadow['copies'] == 800, copies
# Without a number, grass is as dense as asked over the area of the ground.
lawn = br.grass('Lawn', land, density=2.0)
assert 500 < lawn['copies'] < 750, lawn['copies']
assert bpy.data.collections['Meadow Sources'].hide_render
assert len(bpy.data.collections['Meadow Sources'].objects) == 3

# A pine is a straight trunk under tiers of needles that narrow to the top, light enough for a forest.
pine = br.tree('Pine', (80, -80, 0), height=8, kind='pine', seed=1)
needles = bpy.data.objects['Pine Leaves']
bpy.context.view_layer.update()
assert needles.parent == pine and 7.5 < pine.dimensions.z < 8.8, pine.dimensions.z
low_half = [v.co for v in needles.data.vertices if v.co.z < 4.5]
top_half = [v.co for v in needles.data.vertices if v.co.z > 6.5]
assert max(c.xy.length for c in low_half) > 2 * max(c.xy.length for c in top_half)
assert len(needles.data.polygons) < 15000 and len(br.tree('Pine', (80, -80, 0), height=8, kind='pine', detail='low').data.polygons) < 600
try:
    br.tree('Wrong', height=5, kind='palm')
    raise AssertionError('an unknown kind was accepted')
except ValueError:
    pass

# Mountains rise where asked with rock and snow, a lake is a basin with water, and plants keep off both.
alps = br.terrain('Alps', size=100, relief=.5, round=False, seed=2, peaks=[(0, 30, 25, 25)], lake=(0, -15, 10), location=(200, 0, 0))
top = max(v.co.z for v in alps.data.vertices)
assert 18 < top < 34, top
used = {face.material_index for face in alps.data.polygons}
assert used == {0, 1, 2} and len(alps.data.materials) == 3, used
water = bpy.data.objects['Alps Water']
level = water.data.vertices[0].co.z
assert water.parent == alps and br.height_at(alps, 200, -15) < level - 1 and br.height_at(alps, 200 + 13, -15) > level
assert len(br.terrain('NoSnow', size=60, peaks=[(0, 0, 10, 15)], snow=None, location=(200, 200, 0)).data.materials) == 3
assert not any(face.material_index == 2 for face in bpy.data.objects['NoSnow'].data.polygons)
firs = br.forest('Firs', alps, count=60, height=(4, 6), kind='pine', variants=2, seed=1)
spots = [item.matrix_world.translation.copy() for item in bpy.context.evaluated_depsgraph_get().object_instances
         if item.is_instance and item.parent and item.parent.name == 'Firs']
assert len(spots) > 20, len(spots)
assert not any(((s.x - 200) ** 2 + (s.y + 15) ** 2) ** .5 < 10 for s in spots), 'trees stand in the lake'
assert not any(((s.x - 200) ** 2 + (s.y - 30) ** 2) ** .5 < 14 for s in spots), 'trees stand on the peak'
assert 'keep_clear' not in land

# A forest is a few grown trees copied over the ground, and it leaves the asked circles empty.
woods = br.forest('Woods', land, count=30, height=(3, 5), variants=3, clear=[(0, 0, 4)], seed=2)
graph = bpy.context.evaluated_depsgraph_get()
trunks = [item.matrix_world.translation.copy() for item in graph.object_instances
          if item.is_instance and item.parent and item.parent.original == woods]
assert 8 <= len(trunks) <= 45, len(trunks)
assert all(place.xy.length > 3.9 for place in trunks), min(place.xy.length for place in trunks)
assert len(bpy.data.collections['Woods Sources'].objects) == 3 and bpy.data.objects.get('Woods Tree 1 Leaves') is None
assert len(bpy.data.objects['Woods Tree 1'].material_slots) == 3
# Copies keep their distance when asked.
apart = br.scatter('Apart', land, [br.rock('Pebble', size=.2)], count=60, spacing=2.0, align=False)
graph = bpy.context.evaluated_depsgraph_get()
spots = [item.matrix_world.translation.copy() for item in graph.object_instances
         if item.is_instance and item.parent and item.parent.original == apart]
assert len(spots) > 10 and min((a - b).length for index, a in enumerate(spots) for b in spots[:index]) > 1.9

# Daylight makes a sun and a sky, and mist as a box and never on the world.
sun = br.daylight(elevation=30, rotation=120, haze=.4)
assert sun.data.type == 'SUN' and bpy.context.scene.world.node_tree.nodes
assert not any(node.type == 'OUTPUT_WORLD' and node.inputs['Volume'].is_linked for node in bpy.context.scene.world.node_tree.nodes)
assert bpy.data.objects['Sun Haze'].display_type == 'WIRE'
br.daylight(elevation=60)
assert bpy.data.objects.get('Sun Haze') is None and len([obj for obj in bpy.data.objects if obj.type == 'LIGHT']) == 1

# The check finds what floats and what is too heavy, and says nothing about what stands.
br.rock('Adrift', (40, 40, 6), .5)
found = br.check(budget=1000)
assert any('Adrift' in line and 'floats' in line for line in found['problems']), found['problems']
assert any('over the 1,000' in line for line in found['problems']) and found['drawn'] > found['faces'] > 1000
assert not any('floats' in line and ("'Stone'" in line or "'Creature'" in line or "'Shrub'" in line) for line in found['problems']), found['problems']
only = br.check(['Stone'])
assert only['problems'] == [] and only['objects'][0]['closed'] and only['objects'][0]['pieces'] == 1, only

# The quick check a build step runs for itself finds the floater and skips the slow counts.
quick = br.check(quick=True)
assert any('Adrift' in line and 'floats' in line for line in quick['problems']), quick['problems']
progress = {'created_object_count': 1}
assert any('Adrift' in line for line in general._problems_after(progress)), general._problems_after(progress)
assert general._problems_after({'created_object_count': 0}) == []

# A brush on a surface: swelling moves points outwards, hollowing inwards, on both sides when mirrored.
dough = br.blob('Dough', [(0, 0, 20, .5)])
wide = dough.dimensions.y
assert br.sculpt(dough, 'inflate', (0, -.5, 20), .3, .5) > 10 and dough.dimensions.y > wide + .05
left = br.sculpt(dough, 'inflate', (.3, -.35, 20.2), .12, -.5, mirror=True)
assert left > 4
reach = max(v.co.x for v in dough.data.vertices) + min(v.co.x for v in dough.data.vertices)
assert abs(reach) < .03, reach
assert br.sculpt(dough, 'smooth', (0, 0, 20.5), .3, .8) > 0 and br.sculpt(dough, 'pinch', (0, 0, 20.5), .2, .5) > 0
assert br.sculpt(dough, 'flatten', (0, 0, 19.5), .3, 1.0, direction=(0, 0, 1)) > 0 and br.sculpt(dough, 'push', (.5, 0, 20), .2, .5, direction=(1, 0, 0)) > 0
for wrong in (dict(kind='melt'), dict(kind='push', center=(0, 0, 20), radius=.2), dict(center=(0, 0, 20))):
    try:
        br.sculpt(dough, **wrong)
        raise AssertionError(wrong)
    except ValueError:
        pass

# Colour with a soft edge lives in an attribute the material reads, and blends over what is there.
dough.data.materials.append(br.material('Dough skin', (.8, .5, .2, 1)))
some = br.tint(dough, (1, 1, 1), center=(0, -.5, 20), radius=.4)
tints = dough.data.attributes['Tint'].data
shades = {round(item.color[3], 1) for item in tints}
assert 0 < some < len(dough.data.vertices) and len(shades) > 3, shades
assert br.tint(dough, (0, 0, 0), facing=(0, 0, 1), soft=.3) > some
assert dough.data.materials[0].node_tree.nodes['Tint blend'].inputs[0].is_linked
assert len([node for node in dough.data.materials[0].node_tree.nodes if node.name.startswith('Tint blend')]) == 1

# Even quads make a dense body light and keep its size and material; UVs follow.
heavy, tall = len(dough.data.polygons), dough.dimensions.z
if br.quads(dough, faces=1500):
    assert len(dough.data.polygons) < heavy / 3 and abs(dough.dimensions.z - tall) < .1 and dough.data.materials[0].name == 'Dough skin'
    assert sum(len(face.vertices) == 4 for face in dough.data.polygons) > len(dough.data.polygons) * .9
else:
    assert len(dough.data.polygons) == heavy
assert br.unwrap(dough) and len(dough.data.uv_layers) == 1

# A skeleton from chains of joints: a chain grows from the joint it starts on, sides are mirrored, the body follows.
worm = br.skin_body('Worm', {'spine': [(0, 0, 30, .15), (0, 0, 30.6, .15), (0, 0, 31.2, .12)], 'arm': [(0, 0, 30.6, .1), (.5, 0, 30.6, .08), (.9, 0, 30.6, .06)]}, mirror=True)
frame = br.rig('Worm Rig', worm, {'spine': [(0, 0, 30), (0, 0, 30.6), (0, 0, 31.2)], 'arm': [(0, 0, 30.6), (.5, 0, 30.6), (.9, 0, 30.6)]}, mirror=True)
names = {bone.name for bone in frame.data.bones}
assert names == {'spine 1', 'spine 2', 'arm 1.L', 'arm 2.L', 'arm 1.R', 'arm 2.R'}, names
assert frame.data.bones['arm 1.L'].parent.name == 'spine 1' and frame.data.bones['arm 2.R'].parent.name == 'arm 1.R'
assert frame['weighted'] and worm.parent == frame and any(mod.type == 'ARMATURE' for mod in worm.modifiers)
hand = lambda: max((bpy.context.evaluated_depsgraph_get() and worm.evaluated_get(bpy.context.evaluated_depsgraph_get())).data.vertices, key=lambda v: v.co.x).co.copy()
rest = hand()
frame.pose.bones['arm 1.L'].rotation_mode = 'XYZ'
frame.pose.bones['arm 1.L'].rotation_euler.z = 1.2
bpy.context.view_layer.update()
assert (hand() - rest).length > .1, (hand(), rest)

# A chain that starts on no joint still hangs from the skeleton, details follow their bone, and the check takes any object.
dot = br.eyes('Worm Eyes', br.skin_body('Worm2', {'spine': [(5, 0, 30, .15), (5, 0, 30.6, .15), (5, 0, 31.2, .15)]}), (5.05, -.15, 31.1), radius=.04, mirror=False)
frame2 = br.rig('Worm2 Rig', 'Worm2', {'spine': [(5, 0, 30), (5, 0, 30.6), (5, 0, 31.2)], 'feeler': [(5.3, 0, 31.3), (5.6, 0, 31.5)]})
assert frame2.data.bones['feeler 1'].parent.name == 'spine 2' and len([bone for bone in frame2.data.bones if bone.parent is None]) == 1
assert dot.parent == frame2 and dot.parent_bone == 'spine 2', (dot.parent, dot.parent_bone)
where = lambda: dot.matrix_world @ Vector(dot.bound_box[0])
before = where()
assert (before - Vector((5, 0, 31.1))).length < .3, before
frame2.pose.bones['spine 2'].rotation_mode = 'XYZ'
frame2.pose.bones['spine 2'].rotation_euler.x = 1.0
bpy.context.view_layer.update()
assert (where() - before).length > .1
assert isinstance(br.check([frame2, 'Worm2'])['problems'], list)

# The recipes are in the namespace that agent Python runs in.
answer = general.execute_code("result = br.blob('FromAgent', [(0, 0, 5, .3)]).name")
assert answer.get('executed') and answer['result'] == 'FromAgent', answer
print('BLENDRELAY_ORGANIC_PASSED')
