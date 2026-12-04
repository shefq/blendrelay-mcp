"""Run: blender --background --factory-startup --python tests/blender_organic.py

Builds every recipe for natural shapes and checks what it makes.
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import bmesh
import bpy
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
assert br.surface_at(creature, (3, -5, 9), (0, 1, 0)) is None
creature.location.x -= 3
try:
    br.paint(creature, belly)
    raise AssertionError('painting without a region must be refused')
except ValueError:
    pass

# Rocks sit on the ground; the top can be painted by direction.
stone = br.rock('Stone', (2, 0, 0), (1.5, 1.2, .7), seed=3)
assert abs(span(stone, 2)[0]) < .01 and abs(span(stone, 2)[1] - .7) < .01, span(stone, 2)
assert br.paint(stone, br.material('Moss', (.2, .4, .1, 1)), facing=(0, 0, 1), sharpness=.6) > 0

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

# The recipes are in the namespace that agent Python runs in.
answer = general.execute_code("result = br.blob('FromAgent', [(0, 0, 5, .3)]).name")
assert answer.get('executed') and answer['result'] == 'FromAgent', answer
print('BLENDRELAY_ORGANIC_PASSED')
