"""One real AI Editor run in a disposable GUI Blender, for generation_eval.py.

Started by generation_eval.py with these environment variables:
    BLENDRELAY_EVAL_SRC      the src folder of the version under test (baseline or current)
    BLENDRELAY_EVAL_PYTHON   the Python that runs that version's MCP gateway
    BLENDRELAY_EVAL_ROOT     private runtime data folder for this run (never the user's)
    BLENDRELAY_EVAL_OUT      folder for result.json, the .blend and the preview images
    BLENDRELAY_EVAL_PROMPT   the request, as a user would type it
    BLENDRELAY_EVAL_SETUP    'default' (factory startup scene) or 'chair' (a selected chair)
    BLENDRELAY_EVAL_CLAUDE   the Claude Code executable
    BLENDRELAY_EVAL_TIMEOUT  seconds before the run is stopped

The AI Editor runs exactly as for a user (same prompt assembly, agent command line,
verification pass), except that its MCP server is the version under test with this
run's data folder, and its saved preferences go to a temporary folder.
"""
import json
import math
import os
from pathlib import Path
import sys
import time
import traceback

SRC = os.environ['BLENDRELAY_EVAL_SRC']
sys.path.insert(0, SRC)
import bmesh  # noqa: E402
import bpy  # noqa: E402
from mathutils import Vector  # noqa: E402
from blendrelay_blender import agent_permissions, agent_preferences, hud_preferences, register  # noqa: E402
from blendrelay_blender import bridge_ui as ui  # noqa: E402

ROOT = os.environ['BLENDRELAY_EVAL_ROOT']
OUT = Path(os.environ['BLENDRELAY_EVAL_OUT'])
PROMPT = os.environ['BLENDRELAY_EVAL_PROMPT']
SETUP = os.environ.get('BLENDRELAY_EVAL_SETUP', 'default')
TIMEOUT = float(os.environ.get('BLENDRELAY_EVAL_TIMEOUT', '1200'))
IDLE_SECONDS = 25  # No agent for this long after a run: the run, and any verification pass, is over.
GEOMETRY = {'MESH', 'CURVE', 'SURFACE', 'META', 'FONT'}
OUT.mkdir(parents=True, exist_ok=True)

# Saved agent and HUD preferences go to a temporary folder (as tests/blender_isolation.py does).
prefs = OUT / 'prefs'
prefs.mkdir(exist_ok=True)
for module in (agent_preferences, hud_preferences):
    name = module.settings_path().name
    module.settings_path = lambda path=prefs / name: path
# The agent's MCP server: this version's gateway, on this run's data folder.
server = {'command': os.environ['BLENDRELAY_EVAL_PYTHON'], 'args': ['-m', 'blendrelay_mcp.cli', 'mcp'],
          'env': {'PYTHONPATH': SRC, 'BLENDRELAY_DATA_DIR': ROOT}}
agent_permissions.default_blendrelay_server = lambda: dict(server)
register()

record = {'prompt': PROMPT, 'setup': SETUP, 'blender': bpy.app.version_string, 'events': []}


def note(text):
    record['events'].append([round(time.monotonic() - record.get('t0', time.monotonic()), 1), text])
    print('[generation-eval]', text, flush=True)


def view3d():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                region = next(r for r in area.regions if r.type == 'WINDOW')
                return window, area, region
    raise RuntimeError('no 3D viewport')


def make_chair():
    """A simple selected chair: seat, four legs and a back, joined into one mesh 'Chair' (0.95 tall)."""
    for obj in list(bpy.context.scene.objects):
        if obj.type == 'MESH':
            bpy.data.objects.remove(obj, do_unlink=True)
    parts = []
    for size, location in [((.5, .5, .05), (0, 0, .475)),
                           *[((.04, .04, .45), (x * .21, y * .21, .225)) for x in (-1, 1) for y in (-1, 1)],
                           ((.5, .04, .45), (0, -.23, .725))]:
        bpy.ops.mesh.primitive_cube_add(size=1, location=location)
        bpy.context.object.scale = size
        parts.append(bpy.context.object)
    bpy.ops.object.select_all(action='DESELECT')
    for part in parts:
        part.select_set(True)
    bpy.context.view_layer.objects.active = parts[0]
    bpy.ops.object.join()
    chair = bpy.context.object
    chair.name = chair.data.name = 'Chair'
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    material = bpy.data.materials.new('Oak')
    material.diffuse_color = (.55, .36, .2, 1)
    chair.data.materials.append(material)
    chair.select_set(True)
    return chair


def world_bounds(objects):
    corners = [obj.matrix_world @ Vector(c) for obj in objects for c in obj.bound_box]
    if not corners:
        return None
    return ([min(c[i] for c in corners) for i in range(3)], [max(c[i] for c in corners) for i in range(3)])


def scene_report():
    depsgraph = bpy.context.evaluated_depsgraph_get()
    objects = []
    for obj in bpy.context.scene.objects:
        entry = {'name': obj.name, 'type': obj.type, 'parent': obj.parent.name if obj.parent else None,
                 'dimensions': [round(v, 4) for v in obj.dimensions],
                 'location': [round(v, 4) for v in obj.matrix_world.translation],
                 'materials': [slot.material.name for slot in obj.material_slots if slot.material],
                 'modifiers': [m.type for m in obj.modifiers]}
        if obj.type in GEOMETRY:
            try:
                evaluated = obj.evaluated_get(depsgraph)
                mesh = evaluated.to_mesh()
                bm = bmesh.new()
                bm.from_mesh(mesh)
                entry.update(vertices=len(bm.verts), faces=len(bm.faces),
                             non_manifold_edges=sum(1 for e in bm.edges if not e.is_manifold),
                             loose_vertices=sum(1 for v in bm.verts if not v.link_edges),
                             zero_area_faces=sum(1 for f in bm.faces if f.calc_area() < 1e-10))
                bm.free()
                evaluated.to_mesh_clear()
            except Exception as error:  # A curve without geometry, a font...
                entry['mesh_error'] = str(error)
        objects.append(entry)
    geometry = [o for o in bpy.context.scene.objects if o.type in GEOMETRY]
    totals = {key: sum(o.get(key, 0) for o in objects) for key in
              ('vertices', 'faces', 'non_manifold_edges', 'loose_vertices', 'zero_area_faces')}
    totals.update(objects=len(objects), geometry_objects=len(geometry),
                  lights=sum(o['type'] == 'LIGHT' for o in objects), cameras=sum(o['type'] == 'CAMERA' for o in objects),
                  materials=len({m for o in objects for m in o['materials']}),
                  bounds=world_bounds(geometry))
    return {'objects': objects, 'totals': totals}


def render_views(prefix):
    """Three solid-shaded views (material colors) around everything visible, from a temporary camera."""
    scene = bpy.context.scene
    geometry = [o for o in scene.objects if o.type in GEOMETRY and o.visible_get()]
    bounds = world_bounds(geometry)
    if not bounds:
        return []
    low, high = Vector(bounds[0]), Vector(bounds[1])
    center, radius = (low + high) / 2, max((high - low).length / 2, .1)
    window, area, region = view3d()
    space = area.spaces.active
    previous_shading = space.shading.type, space.shading.color_type, space.overlay.show_overlays
    space.shading.type = 'SOLID'
    space.shading.color_type = 'MATERIAL'
    space.overlay.show_overlays = False
    data = bpy.data.cameras.new('eval camera')
    data.lens = 50
    data.sensor_fit = 'HORIZONTAL'
    data.clip_start = min(.1, radius * .01)
    data.clip_end = max(1000., radius * 10)
    camera = bpy.data.objects.new('eval camera', data)
    scene.collection.objects.link(camera)
    previous = scene.camera
    render = scene.render
    previous_settings = (render.resolution_x, render.resolution_y, render.resolution_percentage,
                         render.filepath, render.image_settings.file_format)
    previous_view = space.region_3d.view_perspective
    scene.camera = camera
    scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = 960, 720, 100
    scene.render.image_settings.file_format = 'PNG'
    paths = []
    try:
        for angle in (35, 155, 275):
            a = math.radians(angle)
            direction = Vector((math.cos(a), math.sin(a), .55)).normalized()
            # Fit the bounding sphere inside the narrower half-angle, including portrait pixels.
            aspect = render.resolution_x * render.pixel_aspect_x / (render.resolution_y * render.pixel_aspect_y)
            half = math.atan(data.sensor_width / (2 * data.lens * max(aspect, 1.0)))
            camera.location = center + direction * (1.08 * radius / math.sin(half))
            camera.rotation_euler = (-direction).to_track_quat('-Z', 'Y').to_euler()
            path = OUT / f'{prefix}-{angle}.png'
            scene.render.filepath = str(path)
            with bpy.context.temp_override(window=window, area=area, region=region):
                space.region_3d.view_perspective = 'CAMERA'
                bpy.ops.render.opengl(write_still=True, view_context=True)
            paths.append(str(path))
    finally:
        scene.camera = previous
        (render.resolution_x, render.resolution_y, render.resolution_percentage,
         render.filepath, render.image_settings.file_format) = previous_settings
        space.region_3d.view_perspective = previous_view
        space.shading.type, space.shading.color_type, space.overlay.show_overlays = previous_shading
        bpy.data.objects.remove(camera, do_unlink=True)
        bpy.data.cameras.remove(data)
    return paths


def finish(reason):
    note(f'finished: {reason}')
    try:
        if bpy.context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        record['seconds'] = round(record.get('last_busy', time.monotonic()) - record['t0'], 1)  # To the agent's last activity.
        record['after'] = scene_report()
        if SETUP == 'chair':
            chair = bpy.context.scene.objects.get('Chair')
            record['chair_after'] = {'height': round(chair.dimensions.z, 4), 'footprint': [round(v, 4) for v in chair.dimensions[:2]],
                                     'bottom': round(world_bounds([chair])[0][2], 4)} if chair else None
        bpy.ops.wm.save_as_mainfile(filepath=str(OUT / 'result.blend'), copy=True)
        record['previews'] = render_views('view')
    except Exception:
        record['finish_error'] = traceback.format_exc()
    record['reason'] = reason
    (OUT / 'result.json').write_text(json.dumps(record, indent=1), encoding='utf-8')
    bpy.app.timers.register(lambda: bpy.ops.wm.quit_blender() and None, first_interval=1)


def watch():
    busy = bool(ui.STATE.get('active_agent_run_id') or ui.STATE.get('agent_process'))
    now = time.monotonic()
    if busy:
        record['last_busy'] = now
        record['busy_seen'] = True
    if now - record['t0'] > TIMEOUT:
        try:
            ui.stop_agent_run('cancelled', 'evaluation time limit')
        except Exception:
            record['stop_error'] = traceback.format_exc()
        finish('timeout')
        return None
    if record.get('busy_seen') and now - record['last_busy'] > IDLE_SECONDS:
        finish('done')
        return None
    if not record.get('busy_seen') and now - record['t0'] > 60:
        finish('agent never started')
        return None
    return 2.0


def start():
    try:
        scene = bpy.context.scene
        scene.blendrelay_runtime_dir = ROOT
        if not ui.ensure_connected(bpy.context):
            note('waiting for the runtime')
            return 2.0
        scene.blendrelay_agent_backend = 'CLAUDE'
        scene.blendrelay_claude_path = os.environ['BLENDRELAY_EVAL_CLAUDE']
        scene.blendrelay_continue_conversation = False
        if SETUP == 'chair':
            chair = make_chair()
            record['chair_before'] = {'height': round(chair.dimensions.z, 4), 'footprint': [round(v, 4) for v in chair.dimensions[:2]],
                                      'bottom': round(world_bounds([chair])[0][2], 4)}
        record['before'] = scene_report()
        window, area, region = view3d()
        record['t0'] = time.monotonic()
        with bpy.context.temp_override(window=window, area=area, region=region):
            ui.start_agent(bpy.context, prompt_override=PROMPT)
        note('agent started')
        bpy.app.timers.register(watch, first_interval=2)
    except Exception:
        record['t0'] = record.get('t0', time.monotonic())
        record['start_error'] = traceback.format_exc()
        finish('start failed')
    return None


bpy.app.timers.register(start, first_interval=3)
