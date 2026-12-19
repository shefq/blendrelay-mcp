"""Blender factory-startup integration tests for validation safety."""
from pathlib import Path
import sys
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from blendrelay_blender import scene_helpers as br

bpy.ops.wm.read_factory_settings(use_empty=True)


def block(name, x, z):
    return br.cube(name, location=(x, 0, z), dimensions=(1, 1, 1))


a = block('Base', 0, 10000)
b = block('Top', 0, 10001.25)
rule = ('Base', 'Top', 'Z', 0)
r = br.validate_model([a, b], gaps=[rule])
assert r['issues'][0]['code'] == 'floating', r
child = block('Outside', 3, 2)
child.parent = b
bpy.context.view_layer.update()
initial = child.matrix_world.copy()
r = br.validate_model([a, b], gaps=[rule], repair=True)
assert r['repair']['status'] == 'refused' and child.matrix_world == initial, r
child.parent = None

# Empty or missing items must block the entire batch before any changes.
empty = bpy.data.objects.new('Empty mesh', bpy.data.meshes.new('Empty mesh'))
bpy.context.scene.collection.objects.link(empty)
for item in (empty, 'Missing'):
    r = br.validate_model([a, b, item], gaps=[rule], geometry=True, repair=True)
    assert r['status'] == 'failed' and b.location.z == 10001.25, r

# Moving Top along X must not silently break its valid overlap with Base on Z.
b.location.z = 10001
left = block('Left', -.5, 10001)
r = br.validate_model([a, b, left], gaps=[rule, ('Left', 'Top', 'X', 1)], repair=True)
assert r['repair']['status'] == 'rolled_back' and b.location.x == 0, r
print('VALIDATION SAFETY PASS')
