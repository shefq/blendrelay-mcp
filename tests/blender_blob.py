"""Run: blender --background --factory-startup --python tests/blender_blob.py

br.blob builds its volumes in bulk from one sphere template; work limits refuse extreme calls up front.
"""
from pathlib import Path
import math
import sys
import time
from unittest.mock import patch

import bmesh
import bpy
from mathutils import Euler, Matrix, kdtree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from blendrelay_blender import organic, workflow


def refused(call, *words):
    try:
        call()
    except ValueError as error:
        text = str(error)
        assert all(word in text for word in words), text
        return text
    raise AssertionError('expected a ValueError')


def legs():
    """The 232 balls of the horse legs job (horse-edit-legs-03) that took 116 s."""
    front = [(-0.56, 1.08, 0.11, 0.15), (-0.55, 0.98, 0.1, 0.14), (-0.57, 0.82, 0.075, 0.1), (-0.59, 0.66, 0.055, 0.072),
             (-0.6, 0.57, 0.048, 0.062), (-0.6, 0.5, 0.056, 0.068), (-0.6, 0.43, 0.042, 0.058), (-0.6, 0.32, 0.034, 0.054),
             (-0.6, 0.23, 0.036, 0.056), (-0.61, 0.17, 0.046, 0.066), (-0.63, 0.12, 0.038, 0.05),
             (-0.655, 0.09, 0.036, 0.045), (-0.675, 0.07, 0.05, 0.056)]
    hind = [(0.56, 1.12, 0.13, 0.17), (0.54, 1.0, 0.12, 0.15), (0.62, 0.86, 0.085, 0.13), (0.7, 0.74, 0.065, 0.11),
            (0.77, 0.64, 0.048, 0.085), (0.81, 0.56, 0.052, 0.09), (0.81, 0.47, 0.042, 0.068), (0.8, 0.35, 0.036, 0.058),
            (0.8, 0.24, 0.036, 0.058), (0.79, 0.17, 0.046, 0.066), (0.775, 0.12, 0.038, 0.05),
            (0.755, 0.09, 0.036, 0.045), (0.74, 0.07, 0.05, 0.056)]
    balls = []

    def chain(x, secs):
        for (y0, z0, rx0, ry0), (y1, z1, rx1, ry1) in zip(secs, secs[1:]):
            n = max(2, int(((y1 - y0) ** 2 + (z1 - z0) ** 2) ** .5 / 0.018))
            for k in range(n):
                t = k / n
                balls.append((x, y0 + (y1 - y0) * t, z0 + (z1 - z0) * t, rx0 + (rx1 - rx0) * t, ry0 + (ry1 - ry0) * t,
                              max(0.035, min(rx0, ry0))))
    for s in (1, -1):
        chain(s * 0.17, front)
        chain(s * 0.18, hind)
        balls += [(s * 0.17, -0.47, 0.97, 0.06, 0.06, 0.07), (s * 0.18, 0.875, 0.6, 0.03, 0.04, 0.055),
                  (s * 0.17, -0.565, 0.3, 0.026, 0.03, 0.11), (s * 0.18, 0.835, 0.33, 0.026, 0.03, 0.12),
                  (s * 0.165, -0.625, 0.5, 0.045, 0.025, 0.05), (s * 0.18, 0.5, 1.0, 0.07, 0.07, 0.08)]
    return balls


def old_volumes(balls):
    """The earlier construction: one BMesh operator per ball on a growing mesh."""
    bm = bmesh.new()
    for ball in balls:
        rest = list(ball[3:])
        radii = rest[:3] if len(rest) >= 3 else [rest[0]] * 3
        turn = [math.radians(angle) for angle in rest[3:6]] if len(rest) >= 6 else (0, 0, 0)
        matrix = Matrix.Translation(ball[:3]) @ Euler(turn).to_matrix().to_4x4() @ Matrix.Diagonal((*radii, 1))
        bmesh.ops.create_uvsphere(bm, u_segments=24, v_segments=14, radius=1.0, matrix=matrix)
    bm.verts.index_update()
    result = [v.co.copy() for v in bm.verts], sorted(tuple(v.index for v in f.verts) for f in bm.faces)
    bm.free()
    return result


def new_volumes(balls):
    """The mesh blob hands to the remesh, before it is moved onto its origin."""
    seen = {}

    def capture(mesh, name, *rest):
        seen['points'] = [v.co.copy() for v in mesh.vertices]
        seen['faces'] = sorted(tuple(p.vertices) for p in mesh.polygons)
        seen['edges'] = len(mesh.edges)
        bpy.data.meshes.remove(mesh)
    with patch.object(organic, '_one_skin', capture):
        organic.blob('Capture', balls)
    return seen


# Same topology and placement as before: radii, stretch, rotation and mixed ball forms.
mixed = [(0, 0, 0, .5), (.4, .1, .2, .3, .2, .5), (-.3, .2, .1, .2, .4, .3, 30, 45, 60), (.1, -.4, .3, .25, .25, .25, 0, 90, 0)]
def oriented(face):
    return min(face[i:] + face[:i] for i in range(len(face)))


# Compare by location and winding, independent of BMesh allocation order.
# Keep the slow reference small. The full 232-volume build is tested below.
for balls in (mixed, legs()[:5]):
    points, faces = old_volumes(balls)
    seen = new_volumes(balls)
    assert len(seen['points']) == len(points) == 314 * len(balls), (len(seen['points']), len(points))
    tree = kdtree.KDTree(len(points))
    for index, point in enumerate(points):
        tree.insert(point, index)
    tree.balance()
    mapping = [tree.find(point)[1] for point in seen['points']]
    assert len(set(mapping)) == len(points)
    actual = sorted(oriented(tuple(mapping[i] for i in face)) for face in seen['faces'])
    assert actual == sorted(oriented(face) for face in faces)
    assert len(faces) == 336 * len(balls) and seen['edges'] == 648 * len(balls), seen['edges']
    error = max((a - b).length for a, b in zip(seen['points'], (points[i] for i in mapping)))
    assert error < 1e-5, error
print('TOPOLOGY PASS')

# The horse legs: well under the 5 s target, with resolution, smooth and material kept.
coat = organic.natural_material('Coat', (.4, .25, .15), 'fur')
balls = legs()
assert len(balls) == 232
start = time.perf_counter()
body = organic.blob('Legs', balls, resolution=150, smooth=6, material=coat)
elapsed = time.perf_counter() - start
print('LEGS', round(elapsed, 3), len(body.data.vertices), [round(v, 3) for v in body.dimensions])
assert elapsed < 5.0, elapsed
# Dimensions reported by the 116 s run of the same job.
assert all(abs(a - b) < .01 for a, b in zip(body.dimensions, (0.616, 1.622, 1.202))), tuple(body.dimensions)
assert list(body.data.materials) == [coat]
assert not body.modifiers and all(p.use_smooth for p in body.data.polygons)
assert abs(body.location.x) < 1e-3 and abs(body.location.z - min(b[2] - b[5] for b in balls)) < .001

# Rebuilding replaces the object, and a plain blob still works with defaults.
again = organic.blob('Legs', balls[:20], resolution=60, smooth=0)
assert bpy.data.objects.get('Legs') == again and 'Legs.001' not in bpy.data.objects
assert len(again.data.materials) == 0
round_one = organic.blob('Round', [(0, 0, 1, .5)])
assert abs(round_one.dimensions.x - 1.0) < .08 and abs(round_one.location.z - .5) < 1e-3
print('BLOB PASS')

# Extreme work is refused before anything changes, with what to do instead.
before = set(bpy.data.objects.keys()), len(bpy.data.meshes)
many = [(i * .01, 0, 0, .05) for i in range(organic.BLOB_BALLS[0] + 1)]
refused(lambda: organic.blob('Many', many), 'balls', 'skin_body', 'high_detail=True')
refused(lambda: organic.blob('Fine', [(0, 0, 0, 1)], resolution=400), 'resolution', 'high_detail=True')
refused(lambda: organic.blob('Fine', [(0, 0, 0, 1)], resolution=9000, high_detail=True), 'resolution', 'most')
refused(lambda: organic.blob('Soft', [(0, 0, 0, 1)], smooth=500), 'smooth')
refused(lambda: organic.blob('Bad', [(0, 0, 0, 1)], resolution=float('nan')), 'resolution must be a number')
refused(lambda: organic.fuse(['Round'], 'Fused', resolution=400), 'resolution', 'high_detail=True')
assert (set(bpy.data.objects.keys()), len(bpy.data.meshes)) == before
assert bpy.data.objects.get('Round') is not None
# Opting in allows what the user asked for.
fine = organic.blob('Fine', [(0, 0, 0, .3)], resolution=300, high_detail=True)
assert len(fine.data.polygons) > 0
print('BLOB LIMITS PASS')

# Quadriflow: limits are checked on the evaluated mesh before anything is baked or changed.
refused(lambda: organic.quads('Round', faces=organic.QUADS_FACES[0] + 1), 'faces', 'high_detail=True')
refused(lambda: organic.quads('Round', faces=0), 'faces must be a positive number')
bpy.ops.mesh.primitive_uv_sphere_add(segments=64, ring_count=32)
dense = bpy.context.object
dense.name = 'Dense'
level = dense.modifiers.new('More', 'SUBSURF')
level.levels = 4  # 2048 faces * 4 ** 4: over the safe source size, under the opt-in one
faces_before = len(dense.data.polygons)
refused(lambda: organic.quads(dense), "'Dense' face count", 'skip br.quads', 'high_detail=True')
assert len(dense.modifiers) == 1 and len(dense.data.polygons) == faces_before
print('QUADS LIMITS PASS')

# Guidance steers away from Quadriflow and from hundreds of balls, and names the opt-in.
text = ''.join(workflow.ORGANIC_SECTIONS.values())
assert 'skip it by default' in workflow.ORGANIC_SECTIONS['surface']
assert 'br.quads only if the body is to be rigged or exported' in workflow.ORGANIC_SECTIONS['staging']
assert 'high_detail=True only when the user asked for high detail' in text
assert 'br.skin_body chains' in workflow.ORGANIC_SECTIONS['bodies']
print('GUIDANCE PASS')
