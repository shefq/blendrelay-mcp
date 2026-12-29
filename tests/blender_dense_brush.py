"""Compare dense localized brush against the existing BMesh fallback."""
from pathlib import Path
import sys
import time
from unittest.mock import patch
import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from blendrelay_blender import organic

bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=7)
obj = bpy.context.object
obj.scale = (1.2, .8, 1.4)
obj.rotation_euler.z = .2
obj.location.x = .5
original = obj.data
for kind in ('smooth', 'push', 'pinch'):
    def run():
        obj.data = original.copy()
        t = time.perf_counter()
        count = organic.sculpt(obj, kind, (.82, .6, .42), .463, .32, (1, 2, -1), True)
        elapsed = time.perf_counter() - t
        coords = np.empty(len(original.vertices) * 3, dtype=np.float32)
        obj.data.vertices.foreach_get('co', coords)
        return count, elapsed, coords

    with patch.object(organic, '_local_stroke', return_value=None):
        n, slow, expected = run()
    k, fast, actual = run()
    error = np.max(np.abs(actual - expected))
    print(kind, n, k, slow, fast, error)
    assert n == k and n > 0 and error < 2e-6

# Directional tint must match Blender's normals, even with nonuniform transforms.
bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=4)
sphere = bpy.context.object
sphere.scale = (.6, 1.2, 1.7)
sphere.rotation_euler.y = .6
bpy.context.view_layer.update()
normal_matrix = sphere.matrix_world.to_3x3().inverted().transposed()
expected = [min(1., max(0., ((normal_matrix @ v.normal).normalized().z + .5))) * .7
            for v in sphere.data.vertices]
done = organic.tint(sphere, (.3, .1, .7), facing=(0, 0, 1), soft=.5, amount=.7)
assert done == sum(w > 0 for w in expected)
colors = sphere.data.attributes['Tint'].data
for i, w in enumerate(expected):
    assert abs(colors[i].color[3] - w) < 1e-6
    if w > 0:
        assert np.allclose(colors[i].color[:3], (.3, .1, .7), atol=1e-6)
print('DIRECTIONAL TINT PASS', done)
