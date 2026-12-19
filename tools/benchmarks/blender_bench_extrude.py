"""Grid-extrusion timing and the coincident-vertex fixture for mesh_tools.edit('extrude').

    blender --background --factory-startup --python-exit-code 1 \
        --python tools/benchmarks/blender_bench_extrude.py -- OUT.json

A fresh primitive grid per sample (X and Y subdivisions 10, 20, 32), everything
selected in Edit Mode, timing only mesh_tools.edit("extrude", .05) including its
validation. One warm-up is discarded, then five samples per size. Also records the
topology after extrusion and a few sorted vertex samples, and the two-triangle
fixture from the implementation guide (expected Z of the origin copies: [-0.1, 0.1]).
"""
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
import bpy  # noqa: E402
import bmesh  # noqa: E402
from blendrelay_blender import mesh_tools  # noqa: E402

argv = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
OUT = Path(argv[0]) if argv else ROOT / '.test-output' / 'bench' / 'extrude.json'
SAMPLES = 5


def fresh_grid(subdivisions):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=subdivisions, y_subdivisions=subdivisions, size=2)
    obj = bpy.context.object
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_mode(type='FACE')
    bpy.ops.mesh.select_all(action='SELECT')
    return obj


def topology(obj):
    bpy.ops.object.mode_set(mode='OBJECT')
    mesh = obj.data
    points = sorted(tuple(round(c, 6) for c in v.co) for v in mesh.vertices)
    result = dict(vertices=len(mesh.vertices), edges=len(mesh.edges), faces=len(mesh.polygons),
                  z_values=sorted({p[2] for p in points}),
                  samples=[points[i] for i in (0, len(points) // 3, len(points) // 2, -1)])
    return result


def time_grid(subdivisions):
    times, topo, vertices = [], None, None
    for index in range(SAMPLES + 1):
        obj = fresh_grid(subdivisions)
        vertices = len(obj.data.vertices)
        started = time.perf_counter()
        result = mesh_tools.edit('extrude', .05)
        elapsed = (time.perf_counter() - started) * 1000
        assert result['after']['objects'][0]['zero_area_faces'] == 0, result
        if index:
            times.append(elapsed)
        topo = topology(obj)
    return dict(selected_vertices=vertices, samples_ms=[round(t, 3) for t in times],
                median_ms=round(statistics.median(times), 3), min_ms=round(min(times), 3), topology=topo)


def two_triangles():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    mesh = bpy.data.meshes.new('Two triangles')
    mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 0), (0, -1, 0), (-1, 0, 0)], [], [(0, 1, 2), (3, 4, 5)])
    obj = bpy.data.objects.new('Two triangles', mesh)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_mode(type='FACE')
    bpy.ops.mesh.select_all(action='SELECT')
    bm = bmesh.from_edit_mesh(mesh)
    normals = [tuple(round(c, 6) for c in f.normal) for f in bm.faces]
    error = None
    try:
        mesh_tools.edit('extrude', .1)
    except Exception as exc:  # Recorded, not hidden.
        error = f'{type(exc).__name__}: {exc}'
    bpy.ops.object.mode_set(mode='OBJECT')
    origin = sorted(round(v.co.z, 6) for v in mesh.vertices if abs(v.co.x) < 1e-9 and abs(v.co.y) < 1e-9 and abs(v.co.z) > 1e-9)
    return dict(source_normals=normals, origin_copies_z=origin, expected=[-0.1, 0.1],
                correct=origin == [-0.1, 0.1], error=error, vertices=len(mesh.vertices))


report = dict(blender=bpy.app.version_string, grids=[time_grid(n) for n in (10, 20, 32)], fixture=two_triangles())
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(report, indent=2), encoding='utf-8')
for grid in report['grids']:
    print(f"[bench-extrude] {grid['selected_vertices']:>5} vertices median {grid['median_ms']:>9.3f} ms  "
          f"topology {grid['topology']['vertices']}/{grid['topology']['edges']}/{grid['topology']['faces']}", flush=True)
print('[bench-extrude] two-triangle fixture origin Z:', report['fixture']['origin_copies_z'],
      'correct' if report['fixture']['correct'] else 'WRONG', flush=True)
print('BENCH_EXTRUDE_PASSED', flush=True)
