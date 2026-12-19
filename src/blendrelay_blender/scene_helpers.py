"""Small general-purpose helpers exposed to generated Blender Python as ``br``."""
import math
import bpy
from mathutils import Vector


def collection(name, parent=None):
    result=bpy.data.collections.get(name) or bpy.data.collections.new(name)
    target=parent or bpy.context.scene.collection
    if result.name not in target.children:target.children.link(result)
    return result


def material(name, color=(.8,.8,.8,1), metallic=0.0, roughness=.5):
    result=bpy.data.materials.get(name) or bpy.data.materials.new(name)
    result.diffuse_color=(*color[:3],color[3] if len(color)>3 else 1)
    result.use_nodes=True
    shader=result.node_tree.nodes.get('Principled BSDF')
    if shader:
        shader.inputs['Base Color'].default_value=result.diffuse_color
        shader.inputs['Metallic'].default_value=metallic
        shader.inputs['Roughness'].default_value=roughness
    return result


def assign(obj, mat):
    if obj.data and hasattr(obj.data,'materials'):
        if obj.data.materials:obj.data.materials[0]=mat
        else:obj.data.materials.append(mat)
    return obj


def _move_to(obj, target):
    for owner in list(obj.users_collection):owner.objects.unlink(obj)
    target.objects.link(obj)
    return obj


def cube(name, location=(0,0,0), dimensions=(1,1,1), material=None, target=None, bevel=0.0):
    bpy.ops.mesh.primitive_cube_add(location=location)
    obj=bpy.context.object;obj.name=name;obj.dimensions=dimensions
    bpy.ops.object.transform_apply(location=False,rotation=False,scale=True)
    if target:_move_to(obj,target)
    if material:assign(obj,material)
    if bevel:
        modifier=obj.modifiers.new('Edge softness','BEVEL');modifier.width=bevel;modifier.segments=3
    return obj


def cylinder(name, location=(0,0,0), radius=1, depth=2, vertices=32, material=None, target=None):
    bpy.ops.mesh.primitive_cylinder_add(vertices=vertices,radius=radius,depth=depth,location=location)
    obj=bpy.context.object;obj.name=name
    if target:_move_to(obj,target)
    if material:assign(obj,material)
    return obj


def area_light(name, location, energy=1000, size=5, color=(1,1,1), rotation=(0,0,0)):
    data=bpy.data.lights.get(name) or bpy.data.lights.new(name,'AREA')
    data.energy=energy;data.shape='DISK';data.size=size;data.color=color
    obj=bpy.data.objects.get(name) or bpy.data.objects.new(name,data)
    if not obj.users_collection:bpy.context.scene.collection.objects.link(obj)
    obj.location=location;obj.rotation_euler=rotation
    return obj


def camera(name='Camera', location=(10,-10,8), target=(0,0,0), lens=45):
    data=bpy.data.cameras.get(name) or bpy.data.cameras.new(name)
    obj=bpy.data.objects.get(name) or bpy.data.objects.new(name,data)
    if not obj.users_collection:bpy.context.scene.collection.objects.link(obj)
    obj.location=location;data.lens=lens;look_at(obj,target);bpy.context.scene.camera=obj
    return obj


def look_at(obj, target):
    direction=Vector(target)-obj.location
    if direction.length:obj.rotation_euler=direction.to_track_quat('-Z','Y').to_euler()
    return obj


def world(color=(.05,.05,.05,1), strength=.5):
    scene=bpy.context.scene
    scene.world=scene.world or bpy.data.worlds.new('BlendRelay World')
    scene.world.use_nodes=True
    background=scene.world.node_tree.nodes.get('Background')
    if background:
        background.inputs['Color'].default_value=color
        background.inputs['Strength'].default_value=strength
    return scene.world


def smooth(obj, angle_degrees=30):
    if obj.type=='MESH':
        for polygon in obj.data.polygons:polygon.use_smooth=True
        if hasattr(obj.data,'set_sharp_from_angle'):
            obj.data.set_sharp_from_angle(angle=math.radians(angle_degrees))
    return obj


# Postconditions the helpers measured during one job; general.execute returns them in
# progress.checks. None outside a job, so direct calls record nothing.
_CHECKS = None
CHECK_LIMIT = 6


def begin_checks():
    global _CHECKS
    _CHECKS = []


def record_check(entry):
    if _CHECKS is not None:
        _CHECKS.append(entry)


def end_checks():
    """{'status', 'scope', 'items', 'omitted'} for the helper checks of the job, or None."""
    global _CHECKS
    items, _CHECKS = _CHECKS or [], None
    if not items:
        return None
    states = {item.get('status') for item in items}
    status = 'passed' if states == {'passed'} else 'failed' if states == {'failed'} else 'partial'
    return {'status': status, 'scope': 'br helper postconditions', 'items': items[:CHECK_LIMIT],
            'omitted': max(0, len(items) - CHECK_LIMIT)}


# Placement and construction helpers live in .modeling, imported on first use so that a
# script which never calls them pays nothing. See modeling.py for each contract.
def place_on(obj, support, gap=0.0, units='bu'):
    from . import modeling
    return modeling.place_on(obj, support, gap, units)


def fit_inside(obj, guide, margin=0.0, units='bu'):
    from . import modeling
    return modeling.fit_inside(obj, guide, margin, units)


def align(obj, target, axes='XYZ', anchor='CENTER', target_anchor='CENTER', offset=(0, 0, 0), units='bu'):
    from . import modeling
    return modeling.align(obj, target, axes, anchor, target_anchor, offset, units)


def match_dimensions(obj, target, axes='XYZ', uniform=False):
    from . import modeling
    return modeling.match_dimensions(obj, target, axes, uniform)


def distribute(objects, axis='X', gap=None, units='bu'):
    from . import modeling
    return modeling.distribute(objects, axis, gap, units)


def connect_between(name, start, end, radius, vertices=16, material=None, target=None, caps=True, units='bu'):
    from . import modeling
    return modeling.connect_between(name, start, end, radius, vertices, material, target, caps, units)


def pipe_along_curve(name, points, radius, resolution=12, bevel_resolution=4, smooth=True, material=None,
                     target=None, caps=True, units='bu'):
    from . import modeling
    return modeling.pipe_along_curve(name, points, radius, resolution, bevel_resolution, smooth, material,
                                     target, caps, units)


def loft_profiles(name, rings, closed=True, caps=False, flip=False, smooth=False, material=None, target=None,
                  units='bu'):
    from . import modeling
    return modeling.loft_profiles(name, rings, closed, caps, flip, smooth, material, target, units)


def array_radial(source, count, center=(0, 0, 0), include_source=True, offset=0.0, rotate=True, target=None,
                 units='bu'):
    from . import modeling
    return modeling.array_radial(source, count, center, include_source, offset, rotate, target, units)


def validate_model(objects, *, dimensions=None, gaps=None, tolerance=1e-4, repair=False, geometry=False):
    """Bounding-box validation of listed assembly parts; repair=True only moves failed gaps' upper parts."""
    from . import validation
    return validation.validate_model(objects, dimensions=dimensions, gaps=gaps, tolerance=tolerance, repair=repair,
                                     geometry=geometry)


# Recipes for living and natural shapes are part of the same `br` namespace.
from .organic import (natural_material, blob, skin_body, fuse, paint, surface_at, rock, terrain, height_at, tree, bush,  # noqa: E402,F401
                      grass, scatter, forest, eyes, mouth, line_on, spikes, daylight, check, sculpt, tint, quads, unwrap, rig)
