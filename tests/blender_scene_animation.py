"""Run: blender --background --factory-startup --python tests/blender_scene_animation.py [-- <frames_dir>]

One small finished scene, built the way an agent builds it: through `general.execute` with
the `br` recipes, a picture returned with each step, then a rig and a short animation. It
checks that every step runs, that the pictures come back, that the scene has no problems,
and that the body, its eyes and its tail really move with the animation. With a folder
given, it also renders the animation into it as numbered frames.
"""
import json
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import bpy
from mathutils import Vector
from blendrelay_blender import general

bpy.ops.wm.read_factory_settings(use_empty=True)
ARGS = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
FRAMES = Path(ARGS[0]) if ARGS else None
root = Path(tempfile.mkdtemp(prefix='blendrelay-scene-'))


def step(label, code, **options):
    answer = general.execute(str(root), code, label=label, **options)
    assert not answer.get('failed'), answer.get('error')
    if options.get('look'):
        assert 'look_error' not in answer, answer['look_error']
        picture = Path(answer['image_path'])
        assert picture.is_file() and picture.stat().st_size > 5000 and picture.resolve().is_relative_to(root.resolve()), answer
        assert not answer.get('warning'), answer['warning']
    print(f'[scene] {label}: problems {answer["progress"].get("problems", [])} picture {answer.get("image_path")}', flush=True)
    return answer


# 1. Ground, water, plants and light, with a render through the camera in the same step.
step('Ground and plants', '''
land = br.terrain('Meadow', size=18, relief=.12, seed=3, lake=(4.5, 3.5, 2.2))
br.tree('Pine', (-4, 4, br.height_at(land, -4, 4)), height=6, kind='pine', seed=2)
br.tree('Oak', (5, -2, br.height_at(land, 5, -2)), height=4.5, detail='low', crown_width=1.2, seed=4)
for index, (x, y, size) in enumerate([(-2.5, -1.5, .5), (2, 1, .35), (-1, 3, .7)]):
    br.rock(f'Rock {index + 1}', (x, y, br.height_at(land, x, y)), size, seed=index)
br.bush('Bush', (-3, 1.5, br.height_at(land, -3, 1.5)), radius=.5)
br.grass('Grass', land, density=12, height=.2)
br.daylight(elevation=35, rotation=210, warmth=.4)
br.camera('Camera', (0, -9, 2.6), (0, 0, .8), 40)
result = sorted(obj.name for obj in bpy.data.objects)
''', look='camera', look_size=512)
assert {'Meadow', 'Meadow Water', 'Pine', 'Pine Leaves', 'Oak', 'Oak Leaves', 'Rock 3', 'Bush', 'Grass', 'Sun', 'Camera'} <= set(bpy.data.objects.keys())

# 2. A creature as one surface with details, shown alone from six sides.
answer = step('Creature', '''
body = br.fuse([
    br.blob('Fox Core', [(0, 0, .55, .34, .44, .3), (0, -.42, .92, .27), (0, -.66, .86, .11, .14, .09)]),
    br.skin_body('Fox Limbs', {
        'leg': [(.17, -.22, .5, .09), (.19, -.24, .06, .065)],
        'hind': [(.17, .24, .5, .1), (.19, .26, .06, .065)],
        'ear': [(.14, -.42, 1.12, .08), (.17, -.42, 1.36, .02)],
        'tail': [(0, .38, .58, .1), (0, .78, .8, .11), (0, 1.0, 1.1, .05)]}, mirror=True)],
    'Fox', material=br.natural_material('Fox Fur', (.85, .38, .1, 1), 'fur'))
br.quads(body, faces=5000)
br.sculpt(body, 'inflate', (0, -.62, .95), .12, -.25)
br.tint(body, (.97, .94, .88), center=(0, -.4, .55), radius=(.25, .3, .3), soft=.6)
br.tint(body, (.97, .94, .88), center=(0, 1.02, 1.1), radius=.14, soft=.5)
br.eyes('Fox Eyes', body, (.12, -.64, 1.0), radius=.05)
br.mouth('Fox Mouth', body, (-.06, -.76, .8), (.06, -.76, .8))
result = {'faces': len(body.data.polygons), 'details': sorted(child.name for child in body.children)}
''', look='around', look_only=['Fox'], look_size=768)
assert answer['result']['details'] == ['Fox Eyes', 'Fox Mouth'], answer['result']
assert answer.get('views') and len(answer['views']) == 6, answer.get('views')

# 3. A skeleton, then a hop and a wagging tail over 48 frames.
step('Rig and animate', '''
rig = br.rig('Fox Rig', 'Fox', {
    'spine': [(0, .3, .5), (0, -.1, .6), (0, -.42, .8), (0, -.5, 1.15)],
    'tail': [(0, .38, .58), (0, .78, .8), (0, 1.02, 1.12)],
    'leg': [(.17, -.22, .5), (.19, -.24, .06)],
    'hind': [(.17, .24, .5), (.19, .26, .06)]}, mirror=True)
scene = bpy.context.scene
scene.frame_start, scene.frame_end, scene.render.fps = 1, 48, 24
for frame, lift in ((1, 0), (7, .55), (13, 0), (25, 0), (31, .55), (37, 0), (48, 0)):
    rig.location.z = lift
    rig.keyframe_insert('location', index=2, frame=frame)
for name in ('tail 1', 'tail 2', 'spine 3'):
    rig.pose.bones[name].rotation_mode = 'XYZ'
for frame in range(1, 49, 6):
    swing = .5 if (frame // 6) % 2 else -.5
    for name in ('tail 1', 'tail 2'):
        rig.pose.bones[name].rotation_euler.z = swing
        rig.pose.bones[name].keyframe_insert('rotation_euler', index=2, frame=frame)
    rig.pose.bones['spine 3'].rotation_euler.x = swing * .4
    rig.pose.bones['spine 3'].keyframe_insert('rotation_euler', index=0, frame=frame)
scene.frame_set(1)
result = {'weighted': bool(rig['weighted']), 'bones': len(rig.data.bones), 'eyes_bone': bpy.data.objects['Fox Eyes'].parent_bone}
''', look='camera', look_size=512)

# 4. The scene check: nothing floats and the scene is light.
found = step('Check', 'result = br.check()')['result']
assert found['problems'] == [], found['problems']
assert found['faces'] < 400000, found['faces']

# The animation: the body rises with the hop, the eyes go with the head, the tail swings.
scene = bpy.context.scene
rig, fox, eyes = bpy.data.objects['Fox Rig'], bpy.data.objects['Fox'], bpy.data.objects['Fox Eyes']
assert rig['weighted'] and fox.parent == rig and eyes.parent == rig and eyes.parent_bone.startswith('spine'), (fox.parent, eyes.parent, eyes.parent_bone)
assert rig.animation_data and rig.animation_data.action


def sample(frame):
    scene.frame_set(frame)
    graph = bpy.context.evaluated_depsgraph_get()
    mesh = fox.evaluated_get(graph).data
    world = fox.matrix_world
    points = [world @ vert.co for vert in mesh.vertices]
    middle = sum(points, Vector()) / len(points)
    tip = max(points, key=lambda place: place.y)
    seen = eyes.evaluated_get(graph)
    look = sum((seen.matrix_world @ vert.co for vert in seen.data.vertices), Vector()) / len(seen.data.vertices)
    return middle, tip, look


rest, up, swung = sample(1), sample(7), sample(19)
assert .4 < up[0].z - rest[0].z < .7, (rest[0], up[0])                # The hop lifts the body.
assert .4 < up[2].z - rest[2].z < .8, (rest[2], up[2])                # The eyes go up with it.
assert ((swung[1] - swung[0]) - (rest[1] - rest[0])).length > .15, (rest[1], swung[1])   # The tail swings.
head_turn = (swung[2] - swung[0]) - (rest[2] - rest[0])
assert head_turn.length > .02, head_turn                              # The eyes follow the nodding head.
eyes_gap = min((up[2] - sample(7)[2]).length, 1)
assert eyes_gap < 1e-6                                                # Sampling is repeatable.
print('[scene] motion', json.dumps({'hop': round(up[0].z - rest[0].z, 3), 'tail': round(((swung[1] - swung[0]) - (rest[1] - rest[0])).length, 3),
                                    'head': round(head_turn.length, 3)}), flush=True)

if FRAMES:
    FRAMES.mkdir(parents=True, exist_ok=True)
    scene.render.engine = 'BLENDER_EEVEE'
    scene.render.resolution_x, scene.render.resolution_y = 640, 360
    scene.render.image_settings.file_format = 'PNG'
    scene.render.filepath = str(FRAMES / 'frame_')
    bpy.ops.render.render(animation=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(FRAMES / 'scene.blend'))
    print('[scene] frames', len(list(FRAMES.glob('frame_*.png'))), flush=True)

print('BLENDRELAY_SCENE_ANIMATION_PASSED')
