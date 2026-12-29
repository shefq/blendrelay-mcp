# SPDX-License-Identifier: GPL-3.0-or-later
"""Recipes for living and natural shapes, exposed to generated Blender Python through ``br``.

An agent that only stacks spheres and cylinders gets a toy made of parts. These helpers
give it Blender's own ways to a continuous surface: volumes that are fused and smoothed
into one skin, tubes whose thickness changes along their length, and plants, rocks and
ground grown from a few numbers. Every helper makes ordinary, editable Blender data and
replaces an object of the same name, so a shape is corrected by calling it again with
other numbers.
"""
import math
import random

import bmesh
import bpy
from mathutils import Euler, Matrix, Vector, noise


# ---------------------------------------------------------------- shared parts

def _object(value):
    obj = bpy.data.objects.get(value) if isinstance(value, str) else value
    if obj is None:
        raise ValueError(f'object {value!r} does not exist')
    return obj


def _material(value, name, color, roughness=.6, kind=None):
    """A material given as itself or by name, or one made for the purpose."""
    from . import scene_helpers
    if value is None:
        if bpy.data.materials.get(name):
            return bpy.data.materials[name]
        return natural_material(name, color, kind) if kind else scene_helpers.material(name, color, 0.0, roughness)
    if isinstance(value, str):
        found = bpy.data.materials.get(value)
        if found is None:
            raise ValueError(f'material {value!r} does not exist')
        return found
    return value


def _remove(name):
    """Take away an earlier object of this name, with what hangs on it, so that a rebuild replaces it."""
    old = bpy.data.objects.get(name)
    if old is None:
        return
    for child in list(old.children):
        if child.name.startswith(name + ' '):
            _remove(child.name)
    data = old.data
    bpy.data.objects.remove(old, do_unlink=True)
    if data is not None and data.users == 0:
        bpy.data.batch_remove(ids=[data])


def _home():
    """The collection new things go into: the active one, as for anything added by hand."""
    try:
        return bpy.context.view_layer.active_layer_collection.collection
    except AttributeError:
        return bpy.context.scene.collection


def _new(name, mesh, target=None, location=(0, 0, 0)):
    obj = bpy.data.objects.new(name, mesh)
    (target or _home()).objects.link(obj)
    obj.location = location
    return obj


def _bake(obj):
    """Turn the object's modifiers into real geometry."""
    bpy.context.view_layer.update()
    graph = bpy.context.evaluated_depsgraph_get()
    mesh = bpy.data.meshes.new_from_object(obj.evaluated_get(graph), preserve_all_data_layers=True, depsgraph=graph)
    old = obj.data
    obj.modifiers.clear()
    obj.data = mesh
    if old.users == 0:
        bpy.data.batch_remove(ids=[old])
    mesh.name = obj.name
    return obj


def _smooth_faces(mesh):
    mesh.polygons.foreach_set('use_smooth', [True] * len(mesh.polygons))
    mesh.update()


def _rough(point, scale, seed, octaves=4):
    """Fractal noise around zero at a point."""
    return noise.fractal(Vector(point) * scale + Vector((seed * 13.7, seed * 7.3, seed * 3.1)), 1.0, 2.0, octaves)


# Work limits. Past these a single call can hold Blender's UI for minutes, so the call is
# refused up front with what to change; high_detail=True, for a user who asked for high
# detail, raises them to the second number.
BLOB_BALLS = (1000, 4000)
REMESH_RESOLUTION = (256, 512)
SMOOTH_ITERATIONS = (50, 200)
QUADS_FACES = (4000, 100000)
QUADS_SOURCE_FACES = (80000, 1500000)


def _limit(value, limits, high_detail, what, advice):
    if not isinstance(high_detail, bool):
        raise ValueError('high_detail must be True or False')
    allowed = limits[1] if high_detail else limits[0]
    if value <= allowed:
        return
    if high_detail or value > limits[1]:
        raise ValueError(f'{what} is {value:,}, over the most of {limits[1]:,}; {advice}')
    raise ValueError(f'{what} is {value:,}, over the safe {limits[0]:,} for one call, which would keep Blender busy for '
                     f'a long time; {advice}, or pass high_detail=True only if the user asked for high detail')


def _check_skin(resolution, smooth, high_detail):
    smooth = 0 if smooth is None or isinstance(smooth, bool) else smooth
    for label, value in (('resolution', resolution), ('smooth', smooth)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f'{label} must be a number')
    if resolution <= 0 or smooth < 0:
        raise ValueError('resolution must be positive and smooth must not be negative')
    _limit(resolution, REMESH_RESOLUTION, high_detail, 'resolution', 'lower resolution and add detail with br.sculpt')
    _limit(int(smooth), SMOOTH_ITERATIONS, high_detail, 'smooth', 'lower smooth')


_SPHERE = []


def _sphere():
    """The ball every blob volume is a copy of, made once: (points, faces) of a unit UV sphere."""
    if not _SPHERE:
        bm = bmesh.new()
        try:
            bmesh.ops.create_uvsphere(bm, u_segments=24, v_segments=14, radius=1.0)
            bm.verts.index_update()
            _SPHERE.append(([v.co.copy() for v in bm.verts], [tuple(v.index for v in f.verts) for f in bm.faces]))
        finally:
            bm.free()
    return _SPHERE[0]


def _one_skin(mesh, name, resolution, smooth, material, target):
    """Finish loose, overlapping volumes in `mesh` as one smooth closed surface with its origin under its middle."""
    from array import array
    points = array('f', [0.0]) * (3 * len(mesh.vertices))
    mesh.vertices.foreach_get('co', points)
    low = Vector(tuple(min(points[i::3]) for i in range(3)))
    high = Vector(tuple(max(points[i::3]) for i in range(3)))
    origin = Vector(((low.x + high.x) / 2, (low.y + high.y) / 2, low.z))
    mesh.transform(Matrix.Translation(-origin))
    _remove(name)
    obj = _new(name, mesh, target, origin)
    remesh = obj.modifiers.new('One surface', 'REMESH')
    remesh.mode = 'VOXEL'
    remesh.voxel_size = max(max(high - low) / max(24, resolution), 1e-4)
    remesh.adaptivity = 0.0
    remesh.use_smooth_shade = True
    if smooth:
        soften = obj.modifiers.new('Soften', 'SMOOTH')
        soften.factor = .5
        soften.iterations = int(smooth)
    _bake(obj)
    _smooth_faces(obj.data)
    if material is not None:
        obj.data.materials.clear()
        obj.data.materials.append(material)
    return obj


# ---------------------------------------------------------------- surfaces

# kind: (roughness, size of the colour patches, stretch along Z, relief, size of the relief, sheen)
_SURFACES = {
    'fur': (.75, 5.0, 1.0, .25, 55.0, .6), 'skin': (.5, 4.0, 1.0, .12, 40.0, 0.0), 'scales': (.4, 9.0, 1.0, .5, 22.0, 0.0),
    'bark': (.9, 5.0, .22, 1.0, 14.0, 0.0), 'leaf': (.5, 2.5, 1.0, .15, 30.0, .2), 'moss': (.95, 7.0, 1.0, .6, 45.0, .4),
    'grass': (.7, 3.0, 1.0, .1, 30.0, .2), 'rock': (.85, 3.0, 1.0, .8, 16.0, 0.0), 'soil': (.95, 4.0, 1.0, .6, 30.0, 0.0),
    'sand': (.9, 2.0, 1.0, .25, 80.0, 0.0), 'snow': (.6, 2.0, 1.0, .15, 30.0, .3), 'wood': (.6, 4.0, .15, .3, 20.0, 0.0),
}


def natural_material(name, color, kind='skin', variation=.3, relief=None, top=None, top_amount=.5):
    """A material for a living or natural surface, in place of one flat colour.

    The colour drifts between darker and lighter patches and the surface has fine relief, both
    tuned by `kind`: 'fur', 'skin', 'scales', 'bark', 'leaf', 'moss', 'grass', 'rock', 'soil',
    'sand', 'snow' or 'wood'. `variation` is how far the colour drifts (0 none, .6 strong).
    `top` is a second colour that lies on whatever faces upward, with a ragged edge: moss on a
    rock, snow on a branch, grass on a bank. `top_amount` is how far down the sides it reaches (0 to 1).
    """
    if kind not in _SURFACES:
        raise ValueError(f'kind must be one of {sorted(_SURFACES)}')
    rough, patch, stretch, bump_strength, grain, sheen = _SURFACES[kind]
    bump_strength = bump_strength if relief is None else relief
    color = (*color[:3], 1)
    result = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    result.diffuse_color = color
    result.use_nodes = True
    tree = result.node_tree
    tree.nodes.clear()

    def node(kind_name, x, y=0):
        made = tree.nodes.new(kind_name)
        made.location = (x, y)
        return made

    out = node('ShaderNodeOutputMaterial', 400)
    shader = node('ShaderNodeBsdfPrincipled', 100)
    shader.inputs['Roughness'].default_value = rough
    if sheen and 'Sheen Weight' in shader.inputs:
        shader.inputs['Sheen Weight'].default_value = sheen
    place = node('ShaderNodeTexCoord', -1100)
    shape = node('ShaderNodeMapping', -900)
    shape.inputs['Scale'].default_value = (1, 1, stretch)
    patches = node('ShaderNodeTexNoise', -650, 150)
    patches.inputs['Scale'].default_value = patch
    patches.inputs['Detail'].default_value = 5.0
    blend = node('ShaderNodeValToRGB', -400, 150)
    dark, light = max(0.0, 1 - variation), 1 + variation * .45
    blend.color_ramp.elements[0].position, blend.color_ramp.elements[1].position = .3, .72
    blend.color_ramp.elements[0].color = (color[0] * dark, color[1] * dark, color[2] * dark, 1)
    blend.color_ramp.elements[1].color = (min(1, color[0] * light), min(1, color[1] * light), min(1, color[2] * light), 1)
    fine = node('ShaderNodeTexNoise', -650, -250)
    fine.inputs['Scale'].default_value = grain
    fine.inputs['Detail'].default_value = 8.0
    bump = node('ShaderNodeBump', -200, -250)
    bump.inputs['Strength'].default_value = min(1.0, bump_strength)
    bump.inputs['Distance'].default_value = .02
    links = tree.links
    links.new(place.outputs['Object'], shape.inputs['Vector'])
    links.new(shape.outputs['Vector'], patches.inputs['Vector'])
    links.new(shape.outputs['Vector'], fine.inputs['Vector'])
    links.new(patches.outputs[0], blend.inputs['Fac'])
    if top is None:
        links.new(blend.outputs['Color'], shader.inputs['Base Color'])
    else:
        # What faces upward takes the second colour; noise breaks up the line between the two.
        facing = node('ShaderNodeNewGeometry', -900, 500)
        upward = node('ShaderNodeSeparateXYZ', -700, 500)
        ragged = node('ShaderNodeTexNoise', -700, 350)
        ragged.inputs['Scale'].default_value = patch * 2.5
        ragged.inputs['Detail'].default_value = 6.0
        sum_up = node('ShaderNodeMath', -500, 450)
        sum_up.operation = 'MULTIPLY_ADD'
        sum_up.inputs[1].default_value = .7
        edge = node('ShaderNodeValToRGB', -330, 450)
        limit = 1.35 - max(0.0, min(1.0, top_amount)) * 1.3
        edge.color_ramp.elements[0].position, edge.color_ramp.elements[1].position = max(0, limit - .05), min(1, limit + .05)
        cover = node('ShaderNodeValToRGB', -400, -60)
        cover.color_ramp.elements[0].position, cover.color_ramp.elements[1].position = .3, .72
        cover.color_ramp.elements[0].color = (top[0] * dark, top[1] * dark, top[2] * dark, 1)
        cover.color_ramp.elements[1].color = (min(1, top[0] * light), min(1, top[1] * light), min(1, top[2] * light), 1)
        both = node('ShaderNodeMix', -100, 250)
        both.data_type = 'RGBA'
        socket = lambda sockets, identifier: next(item for item in sockets if item.identifier == identifier)
        links.new(facing.outputs['Normal'], upward.inputs['Vector'])
        links.new(shape.outputs['Vector'], ragged.inputs['Vector'])
        links.new(ragged.outputs[0], sum_up.inputs[0])
        links.new(upward.outputs['Z'], sum_up.inputs[2])
        links.new(sum_up.outputs[0], edge.inputs['Fac'])
        links.new(patches.outputs[0], cover.inputs['Fac'])
        links.new(edge.outputs['Color'], socket(both.inputs, 'Factor_Float'))
        links.new(blend.outputs['Color'], socket(both.inputs, 'A_Color'))
        links.new(cover.outputs['Color'], socket(both.inputs, 'B_Color'))
        links.new(socket(both.outputs, 'Result_Color'), shader.inputs['Base Color'])
    links.new(fine.outputs[0], bump.inputs['Height'])
    links.new(bump.outputs['Normal'], shader.inputs['Normal'])
    links.new(shader.outputs['BSDF'], out.inputs['Surface'])
    return result


# ---------------------------------------------------------------- bodies

def blob(name, balls, resolution=110, smooth=10, material=None, target=None, high_detail=False):
    """One smooth body from overlapping round volumes: heads, torsos, muzzles, paws, clouds.

    balls: [(x, y, z, radius)] or [(x, y, z, rx, ry, rz)] for a stretched ball, with three
    more numbers for its rotation in degrees. Where balls overlap they merge without a seam.
    `resolution` is the detail across the longest side; `smooth` rounds the joins (0 keeps creases).
    Very many balls or a very high resolution are refused unless `high_detail=True`.
    """
    from itertools import islice
    balls = list(islice(balls, BLOB_BALLS[1 if high_detail else 0] + 1))
    if not balls:
        raise ValueError('balls must not be empty')
    _limit(len(balls), BLOB_BALLS, high_detail, 'the number of balls',
           'use fewer, larger balls, and br.skin_body for limbs, tails and necks instead of rows of balls')
    _check_skin(resolution, smooth, high_detail)
    chosen = _material(material, f'{name} Material', (.8, .8, .8, 1)) if material else None
    template, faces = _sphere()
    # Every ball is a transformed copy of one sphere, built in one go: making each with a BMesh
    # operator grows slower with every ball already in the mesh.
    points, polygons = [], []
    for number, ball in enumerate(balls):
        if len(ball) not in (4, 6, 9) or not all(math.isfinite(v) for v in ball):
            raise ValueError(f'ball {number} needs 4, 6 or 9 finite numbers')
        rest = list(ball[3:])
        radii = rest[:3] if len(rest) >= 3 else [rest[0]] * 3
        turn = [math.radians(angle) for angle in rest[3:6]] if len(rest) >= 6 else (0, 0, 0)
        matrix = Matrix.Translation(ball[:3]) @ Euler(turn).to_matrix().to_4x4() @ Matrix.Diagonal((*radii, 1))
        points.extend(matrix @ point for point in template)
        start = number * len(template)
        polygons.extend(tuple(start + index for index in face) for face in faces)
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(points, [], polygons)
    return _one_skin(mesh, name, resolution, smooth, chosen, target)


def skin_body(name, chains, mirror=False, subdivision=2, material=None, target=None):
    """Tubes whose thickness changes along their length and that join smoothly: limbs, tails, necks, horns, stems.

    chains: {'spine': [(x, y, z, radius), ...], 'leg': [...]} (or a list of such lists). A point
    may give two radii (x, y, z, rx, ry) for a flattened tube. Chains that share a point are
    joined there, so a leg that starts on a spine point grows out of the body. `mirror=True`
    copies everything to the other side of X, so only one side needs describing.
    """
    points, radii, edges, index = [], [], [], {}
    for chain in (chains.values() if isinstance(chains, dict) else chains):
        previous = None
        for point in chain:
            key = tuple(round(value, 4) for value in point[:3])
            if key not in index:
                index[key] = len(points)
                points.append(tuple(point[:3]))
                radii.append((point[3], point[4] if len(point) > 4 else point[3]))
            if previous is not None and previous != index[key]:
                edges.append((previous, index[key]))
            previous = index[key]
    if not edges:
        raise ValueError('chains need at least two points')
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(points, edges, [])
    _remove(name)
    obj = _new(name, mesh, target)
    if mirror:
        both = obj.modifiers.new('Both sides', 'MIRROR')
        both.use_axis = (True, False, False)
        both.use_clip = True
    skin = obj.modifiers.new('Skin', 'SKIN')
    skin.use_smooth_shade = True
    # One root for each connected group of points.
    group = list(range(len(points)))
    def top(item):
        while group[item] != item:
            item = group[item]
        return item
    for a, b in edges:
        group[top(a)] = top(b)
    roots = {top(item) for item in range(len(points))}
    for item, node in enumerate(mesh.skin_vertices[0].data):
        node.radius = radii[item]
        node.use_root = item in roots
    if subdivision:
        fine = obj.modifiers.new('Subdivision', 'SUBSURF')
        fine.levels = fine.render_levels = int(subdivision)
    _bake(obj)
    _smooth_faces(obj.data)
    if material is not None:
        obj.data.materials.append(_material(material, '', (.8, .8, .8, 1)))
    return obj


def fuse(objects, name, resolution=120, smooth=8, material=None, keep=False, target=None, high_detail=False):
    """Join any overlapping objects into one continuous smooth surface, as if modelled from one piece of clay.

    Use it on a body blocked out from blobs, skin bodies and ordinary primitives. The parts
    are removed unless `keep=True`. The result has one material; colour regions with `paint`.
    A very high resolution is refused unless `high_detail=True`.
    """
    sources = [_object(item) for item in objects]
    if not sources:
        raise ValueError('objects must not be empty')
    _check_skin(resolution, smooth, high_detail)
    bpy.context.view_layer.update()
    graph = bpy.context.evaluated_depsgraph_get()
    bm = bmesh.new()
    first = None
    for source in sources:
        piece = bpy.data.meshes.new_from_object(source.evaluated_get(graph), depsgraph=graph)
        piece.transform(source.matrix_world)
        first = first or next((item for item in piece.materials if item), None)
        bm.from_mesh(piece)
        bpy.data.meshes.remove(piece)
    if not bm.verts:
        bm.free()
        raise ValueError('the objects have no geometry')
    chosen = _material(material, '', (.8, .8, .8, 1)) if material else first
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    if not keep:
        for source in sources:
            if source.name != name:
                _remove(source.name)
    return _one_skin(mesh, name, resolution, smooth, chosen, target)


def paint(obj, material, center=None, radius=None, facing=None, sharpness=.5):
    """Colour part of a surface without new geometry: a belly, a muzzle, socks, a tail tip, moss on top of a rock.

    Faces inside the ball (center, radius; radius may be (rx, ry, rz)) get the material, or
    faces that look towards `facing` (such as (0, 0, 1) for the top), or with both, faces that
    do both. `sharpness` is how directly they must face it, from -1 to 1. Returns how many faces changed.
    """
    obj = _object(obj)
    if obj.modifiers:
        _bake(obj)
    mesh = obj.data
    chosen = _material(material, '', (.8, .8, .8, 1))
    if not mesh.materials:
        mesh.materials.append(_material(None, f'{obj.name} Base', (.8, .8, .8, 1)))
    slot = next((index for index, item in enumerate(mesh.materials) if item == chosen), None)
    if slot is None:
        mesh.materials.append(chosen)
        slot = len(mesh.materials) - 1
    world = obj.matrix_world
    turn = world.to_3x3().inverted_safe().transposed()
    middle = Vector(center) if center is not None else None
    reach = Vector((radius,) * 3 if isinstance(radius, (int, float)) else radius) if radius is not None else None
    towards = Vector(facing).normalized() if facing is not None else None
    if middle is None and towards is None:
        raise ValueError('give a center and radius, a facing direction, or both')
    if middle is not None and reach is None:
        raise ValueError('center needs a radius')

    def depth(place):
        offset = world @ place - middle
        return (offset.x / reach.x) ** 2 + (offset.y / reach.y) ** 2 + (offset.z / reach.z) ** 2 - 1

    bm = bmesh.new()
    bm.from_mesh(mesh)
    inside, on_edge = {}, set()
    if middle is not None:
        # Slide the nearest points onto the edge of the ball and cut the faces it crosses, so the
        # colour ends in a clean line and not in the staircase of the faces. Points move by less
        # than one face, along the surface.
        inside = {vert.index: depth(vert.co) for vert in bm.verts}
        moves = {}
        for edge in bm.edges:
            a, b = edge.verts
            if (inside[a.index] < 0) == (inside[b.index] < 0):
                continue
            share = inside[a.index] / (inside[a.index] - inside[b.index])
            near, far = (a, share) if share <= .5 else (b, 1 - share)
            if near.index not in moves or far < moves[near.index][0]:
                moves[near.index] = (far, a.co.lerp(b.co, share), near)
        for _, crossing, vert in moves.values():
            vert.co = crossing
        on_edge = set(moves)
        for face in list(bm.faces):
            corners = face.verts[:]
            if len(corners) != 4:
                continue
            for first in (0, 1):
                a, b, c, d = corners[first], corners[first + 1], corners[first + 2], corners[(first + 3) % 4]
                if (a.index in on_edge and c.index in on_edge and b.index not in on_edge and d.index not in on_edge
                        and (inside[b.index] < 0) != (inside[d.index] < 0)):
                    bmesh.utils.face_split(face, a, c)
                    break
    changed = 0
    for face in bm.faces:
        if middle is not None:
            free = [inside[vert.index] for vert in face.verts if vert.index not in on_edge]
            if (sum(free) / len(free) if free else depth(face.calc_center_median())) > 0:
                continue
        if towards is not None and (turn @ face.normal).normalized().dot(towards) < sharpness:
            continue
        face.material_index = slot
        changed += 1
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()
    return changed


# ---------------------------------------------------------------- ground and rocks

def rock(name, location=(0, 0, 0), size=1.0, seed=0, material=None, roughness=.35, detail=5, faceted=False, layers=0,
         target=None):
    """A natural rock or boulder with broad chiselled faces, worn edges and a rough surface, sitting on the ground.

    `size` may be (x, y, z). `roughness` runs from 0 (a smooth river stone) to about .7 (craggy).
    `layers` is a number of flat beds stacked in it, with ledges between them, as in sedimentary rock.
    """
    size = Vector((size, size, size * .7) if isinstance(size, (int, float)) else size)
    rng = random.Random(seed)
    # The broad shape is what is left of a ball after a number of flat cuts.
    cuts = [(_random_direction(rng), rng.uniform(.3, .5)) for _ in range(16)]
    edge = 6 + 22 * (1 - min(1.0, roughness / .7))          # How far the edges between the cuts are worn round.
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=max(1, min(6, detail)), radius=.5)
    for vert in bm.verts:
        direction = vert.co.normalized()
        reach = .5 ** -edge
        for normal, distance in cuts:
            facing = normal.dot(direction)
            if facing > .05:
                reach += (distance / facing) ** -edge
        length = reach ** (-1 / edge)
        length *= 1 + roughness * (.22 * _rough(direction, 2.2, seed, 4) + .07 * _rough(direction, 9.0, seed + 5, 3))
        vert.co = direction * length
        if layers:                      # Beds of harder and softer stone: ledges that step in and out.
            step = max(-1.0, min(1.0, 3 * math.sin((vert.co.z + .5) * layers * math.tau + seed)))
            vert.co.x *= 1 + .05 * step
            vert.co.y *= 1 + .05 * step
        if vert.co.z < -.2:             # A flattened underside.
            vert.co.z = -.2 + (vert.co.z + .2) * .2
    # Fit the lump to the asked size, standing on its origin.
    low = Vector(tuple(min(vert.co[axis] for vert in bm.verts) for axis in range(3)))
    high = Vector(tuple(max(vert.co[axis] for vert in bm.verts) for axis in range(3)))
    middle = (low + high) / 2
    for vert in bm.verts:
        vert.co = Vector(((vert.co.x - middle.x) / (high.x - low.x) * size.x, (vert.co.y - middle.y) / (high.y - low.y) * size.y,
                          (vert.co.z - low.z) / (high.z - low.z) * size.z))
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    if not faceted:
        _smooth_faces(mesh)
    _remove(name)
    obj = _new(name, mesh, target, location)
    obj.rotation_euler.z = rng.uniform(0, math.tau)
    obj.data.materials.append(_material(material, 'Rock', (.33, .32, .3, 1), kind='rock'))
    return obj


def terrain(name, size=20.0, relief=.4, hill=0.0, hill_radius=None, seed=0, material=None, resolution=None,
            location=(0, 0, 0), round=True, peaks=(), snow=.6, lake=None, target=None):
    """Natural ground: a patch of rolling land `size` across, optionally with one hill of height `hill` in the middle.

    The patch is round, like a diorama, unless `round=False` asks for a square.
    `peaks` is [(x, y, height, radius)]: rocky mountains with ridges, bare rock where they are
    steep and snow above the share `snow` of the highest (None for no snow). `lake` is
    (x, y, radius): a basin with still water in it, the child object '<name> Water'. Positions
    are measured from the middle of the patch. Grass, scatter and forest keep off the water and
    off the steep heart of the peaks by themselves.
    """
    hill_radius = hill_radius or size * .28
    resolution = resolution or (192 if peaks else 128 if lake else 96)
    bm = bmesh.new()
    bmesh.ops.create_grid(bm, x_segments=resolution, y_segments=resolution, size=size / 2)
    for vert in bm.verts:
        if round:                       # A square grid drawn onto a disc keeps its even faces.
            x, y = vert.co.x / (size / 2), vert.co.y / (size / 2)
            vert.co.x = x * math.sqrt(max(0.0, 1 - y * y / 2)) * size / 2
            vert.co.y = y * math.sqrt(max(0.0, 1 - x * x / 2)) * size / 2
        distance = vert.co.xy.length
        vert.co.z = (hill * math.exp(-(distance / hill_radius) ** 2 * 1.4)
                     + relief * _rough((vert.co.x, vert.co.y, 0), 2.2 / size, seed, 4)
                     + relief * .12 * _rough((vert.co.x, vert.co.y, 0), 14 / size, seed + 3, 3))
    level = None
    if lake:
        # A basin: the land around is drawn to one level, and sinks below it inside the shore.
        lake_x, lake_y, lake_radius = lake[:3]
        near = [vert.co.z for vert in bm.verts if (vert.co.xy - Vector((lake_x, lake_y))).length < lake_radius * 1.5]
        if not near:
            raise ValueError('the lake lies outside the ground')
        level = sum(near) / len(near)
        for vert in bm.verts:
            far = (vert.co.xy - Vector((lake_x, lake_y))).length / lake_radius
            if far < 1.6:
                hold = 1 - max(0.0, min(1.0, (far - 1.05) / .55)) ** 2
                bed = level + lake_radius * .04 - lake_radius * .22 * max(0.0, 1 - far * far)
                vert.co.z = vert.co.z + (bed - vert.co.z) * hold
    rise = {}
    for peak_x, peak_y, peak_height, peak_radius in peaks:
        for vert in bm.verts:
            far = (vert.co.xy - Vector((peak_x, peak_y))).length / peak_radius
            if far >= 1:
                continue
            place = (vert.co.x, vert.co.y, 0)
            ridge = 1 - abs(_rough(place, 1.6 / peak_radius, seed + 11, 4))
            crag = _rough(place, 7 / peak_radius, seed + 17, 3)
            shape = (1 - far) ** 1.6 * (1 - .35 * far)
            lift = peak_height * shape * (.62 + .38 * ridge + .1 * crag * (1 - shape))
            vert.co.z += lift
            rise[vert.index] = rise.get(vert.index, 0.0) + lift
    highest = max((item[2] for item in peaks), default=0.0)
    if peaks:
        bm.normal_update()
        bm.verts.ensure_lookup_table()
        for face in bm.faces:
            lifted = sum(rise.get(vert.index, 0.0) for vert in face.verts) / len(face.verts)
            if lifted < highest * .04:
                continue
            if snow is not None and lifted > highest * snow * (1 + .12 * _rough(face.calc_center_median(), 3 / size, seed + 5, 2)) and face.normal.z > .45:
                face.material_index = 2
            elif face.normal.z < .8 or lifted > highest * .45:
                face.material_index = 1
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    _smooth_faces(mesh)
    _remove(name)
    _remove(f'{name} Water')
    obj = _new(name, mesh, target, location)
    obj.data.materials.append(_material(material, 'Ground', (.16, .3, .09, 1), kind='grass'))
    keep = []
    if peaks:
        obj.data.materials.append(_material(None, 'Mountain Rock', (.33, .31, .29, 1), kind='rock'))
        obj.data.materials.append(_material(None, 'Mountain Snow', (.9, .92, .95, 1), kind='snow'))
        for peak_x, peak_y, _, peak_radius in peaks:
            keep += [peak_x + location[0], peak_y + location[1], peak_radius * .6]
    if lake:
        from . import scene_helpers
        water = bpy.data.materials.get('Lake Water') or scene_helpers.material('Lake Water', (.03, .12, .16, 1), 0.0, .04)
        disc = bmesh.new()
        bmesh.ops.create_circle(disc, cap_ends=True, segments=64, radius=lake_radius * 1.02,
                                matrix=Matrix.Translation((lake_x, lake_y, level)))
        water_mesh = bpy.data.meshes.new(f'{name} Water')
        disc.to_mesh(water_mesh)
        disc.free()
        water_mesh.materials.append(water)
        surface = _new(f'{name} Water', water_mesh, target)
        surface.parent = obj
        keep += [lake_x + location[0], lake_y + location[1], lake_radius * 1.08]
    if keep:
        obj['keep_clear'] = keep
    return obj


def surface_at(obj, origin, direction):
    """Where a ray from `origin` along `direction` first meets a surface: (point, normal) in world space.

    A ray that misses gives the point of the surface nearest to `origin` instead, so there is
    always an answer for a surface that has faces. Use it to seat parts on a body or on uneven ground.
    """
    obj = _object(obj)
    bpy.context.view_layer.update()
    inverse = obj.matrix_world.inverted_safe()
    aim = inverse.to_3x3() @ Vector(direction)
    if aim.length < 1e-9:
        raise ValueError('direction must not be zero')
    hit, place, normal, _ = obj.ray_cast(inverse @ Vector(origin), aim.normalized())
    if not hit:
        hit, place, normal, _ = obj.closest_point_on_mesh(inverse @ Vector(origin))
        if not hit:
            return None
    return obj.matrix_world @ place, (inverse.to_3x3().transposed() @ normal).normalized()


def _snap(body, place):
    """The point of a body's surface nearest to a rough world position, and the normal there."""
    inverse = body.matrix_world.inverted_safe()
    found, point, normal, _ = body.closest_point_on_mesh(inverse @ Vector(place[:3]))
    if not found:
        raise ValueError(f'{body.name!r} has no surface to put this on')
    return body.matrix_world @ point, (inverse.to_3x3().transposed() @ normal).normalized()


def _follow(obj, body):
    """Make a detail move with the body it sits on, without moving it now."""
    obj.parent = body
    obj.matrix_parent_inverse = body.matrix_world.inverted_safe()
    return obj


def height_at(obj, x, y):
    """World height of a surface (such as terrain) under a point, to stand things on it."""
    found = surface_at(obj, (x, y, 1e4), (0, 0, -1))
    return found[0].z if found else _object(obj).matrix_world.translation.z


# ---------------------------------------------------------------- plants

def _leaf(points, faces, place, normal, along, length, width):
    """One leaf: a pointed blade folded a little along its middle."""
    side = normal.cross(along).normalized()
    base = len(points)
    points += [place, place + along * length * .5 + side * width - normal * width * .25,
               place + along * length, place + along * length * .5 - side * width - normal * width * .25,
               place + along * length * .5 + normal * width * .1]
    faces += [(base, base + 1, base + 2, base + 4), (base, base + 4, base + 2, base + 3)]


def _random_direction(rng):
    while True:
        vector = Vector((rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-1, 1)))
        if .05 < vector.length <= 1:
            return vector.normalized()


def tree(name, location=(0, 0, 0), height=5.0, trunk_radius=None, levels=4, branching=3, spread=42, gnarl=.35,
         crown_start=.3, crown_width=None, leaves='leaves', leaf_size=None, density=1.0, seed=0, bark=None,
         foliage=None, detail='medium', hollow=False, kind='broadleaf', target=None):
    """A branching tree grown from a few numbers: flared trunk with roots, tapering boughs and a crown.

    kind='pine' grows a conifer instead: a straight trunk with tiers of drooping boughs that
    narrow to a point (pine, fir, spruce); of the settings above only height, trunk_radius,
    crown_start, crown_width (.3 slim, .5 broad), density, gnarl, seed, the materials and detail apply.
    leaves: 'leaves' for clumps of single leaves at the ends of the boughs, 'canopy' for soft
    rounded masses (stylised or low-poly), None for a bare tree. `spread` is the angle of the
    boughs in degrees, `gnarl` how crooked they are (0 straight, .6 ancient), `crown_start` where
    the trunk divides (share of the height) and `crown_width` how wide the crown is against the
    height (1.3 for a broad old oak, .5 for a poplar; None leaves it as it grew).
    `detail` is 'low' (about 35,000 faces, for trees in the distance or in numbers), 'medium'
    (about 55,000) or 'high' (about 170,000, for one tree seen close). `hollow=True` gives the
    trunk a dark hollow on the -Y side. The crown is the child object '<name> Leaves'.
    """
    if detail not in _TREE_DETAIL:
        raise ValueError("detail must be 'low', 'medium' or 'high'")
    if kind == 'pine':
        return _pine(name, location, height, trunk_radius, crown_start, crown_width, gnarl, density, seed, bark, foliage, detail, target)
    if kind != 'broadleaf':
        raise ValueError("kind must be 'broadleaf' or 'pine'")
    wood_levels, leaf_share, core_detail = _TREE_DETAIL[detail]
    rng = random.Random(seed)
    trunk_radius = trunk_radius or height * .055
    trunk_length = height * crown_start
    points, radii, edges, ends = [], [], [], []
    crown = {}

    def add(place, radius, parent=None):
        points.append(place.copy())
        radii.append(radius)
        if parent is not None:
            edges.append((parent, len(points) - 1))
        return len(points) - 1

    def grow(parent, place, direction, length, radius, level):
        steps = 4 if level == 0 else 3
        direction = direction.normalized()
        for step in range(steps):
            bend = _random_direction(rng) * gnarl * (.3 if level == 0 else .75)
            bend.z += .12 if level else 0
            direction = (direction + bend).normalized()
            place = place + direction * length / steps
            thick = radius * (1 - (step + 1) / steps * .3)
            parent = add(place, thick, parent)
        if level >= levels:
            ends.append(parent)
        if level == 0:
            crown.update(first=len(points), foot=place.copy())
        if level >= levels:
            return
        side = direction.orthogonal().normalized()
        other = direction.cross(side)
        count = branching + (1 if level and rng.random() < .3 else 0)
        first = rng.uniform(0, math.tau)
        for item in range(count + (1 if level < 2 else 0)):
            around = first + math.tau * item / count + rng.uniform(-.35, .35)
            # The extra one is a leader that carries on upward and fills the middle of the crown.
            tilt = math.radians(spread) * (rng.uniform(.65, 1.25) if item < count else rng.uniform(.1, .3))
            child = direction * math.cos(tilt) + (side * math.cos(around) + other * math.sin(around)) * math.sin(tilt)
            thinner = rng.uniform(.66, .8) if level == 0 else rng.uniform(.58, .72)
            grow(parent, place, child, length * rng.uniform(.62, .8), thick * thinner, level + 1)

    root = add(Vector((0, 0, -trunk_radius * .3)), trunk_radius * 1.9)
    collar = add(Vector((0, 0, trunk_radius * 1.6)), trunk_radius * 1.1, root)
    for item in range(5):                    # Roots that reach out along the ground.
        around = math.tau * item / 5 + rng.uniform(-.3, .3)
        reach = Vector((math.cos(around), math.sin(around), 0))
        knee = add(reach * trunk_radius * 2.3 + Vector((0, 0, -trunk_radius * .2)), trunk_radius * .5, root)
        add(reach * trunk_radius * 4.4 + Vector((0, 0, -trunk_radius * .9)), trunk_radius * .16, knee)
    grow(collar, points[collar], Vector((0, 0, 1)), trunk_length - trunk_radius * 1.6, trunk_radius, 0)
    reach = 0.0
    if levels > 0:
        # Fit the crown between the top of the trunk and the asked height.
        foot = crown['foot']
        tall = max(place.z for place in points[crown['first']:]) - foot.z
        fit = (height - foot.z) / tall if tall > 1e-6 else 1.0
        for index in range(crown['first'], len(points)):
            points[index] = foot + (points[index] - foot) * fit
        reach = max(((points[index] - foot).xy.length for index in range(crown['first'], len(points))), default=0.0)
        if crown_width and reach > 1e-6:
            wider = crown_width * height / 2 / reach
            for index in range(crown['first'], len(points)):
                points[index].x = foot.x + (points[index].x - foot.x) * wider
                points[index].y = foot.y + (points[index].y - foot.y) * wider
            reach *= wider
    radii = [max(radius, height * .004) for radius in radii]

    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(points, edges, [])
    _remove(name)
    wood = _new(name, mesh, target, location)
    skin = wood.modifiers.new('Skin', 'SKIN')
    skin.use_smooth_shade = True
    for index, node in enumerate(mesh.skin_vertices[0].data):
        node.radius = (radii[index], radii[index])
        node.use_root = index == root
    if wood_levels:
        fine = wood.modifiers.new('Subdivision', 'SUBSURF')
        fine.levels = fine.render_levels = wood_levels
    _bake(wood)
    _smooth_faces(wood.data)
    wood.data.materials.append(_material(bark, 'Bark', (.19, .12, .07, 1), kind='bark'))
    if hollow:
        # A dark, slightly sunken patch on the trunk; the wood is too coarse to cut into.
        from . import scene_helpers
        dark = bpy.data.materials.get('Tree Hollow') or scene_helpers.material('Tree Hollow', (.012, .008, .005, 1), 0.0, 1.0)
        bpy.context.view_layer.update()
        point, out = _snap(wood, Vector(location) + Vector((0, -trunk_radius * 4, max(trunk_length * .45, trunk_radius * 3))))
        up = (Vector((0, 0, 1)) - out * out.z).normalized()
        frame = Matrix((out.cross(up), up, out)).transposed().to_4x4()
        hole = bmesh.new()
        bmesh.ops.create_uvsphere(hole, u_segments=20, v_segments=10, radius=1.0, matrix=Matrix.Translation(point - Vector(location))
                                  @ frame @ Matrix.Diagonal((trunk_radius * .38, trunk_radius * .8, trunk_radius * .12, 1)))
        hole_mesh = bpy.data.meshes.new(f'{name} Hollow')
        hole.to_mesh(hole_mesh)
        hole.free()
        _smooth_faces(hole_mesh)
        hole_mesh.materials.append(dark)
        _new(f'{name} Hollow', hole_mesh, target).parent = wood
    if not leaves:
        return wood

    green = _material(foliage, 'Leaves', (.13, .33, .07, 1), kind='leaf')
    ends = ends or [len(points) - 1]
    # Enough foliage at each tip for the tips together to close the crown, however many there are.
    mass_size = min(height * .22, max(height * .06, 1.25 * max(reach, height * .2) / math.sqrt(len(ends))))
    if leaves == 'canopy':
        leaf_mesh = bpy.data.meshes.new(f'{name} Leaves')
        mass = bmesh.new()
        for index in ends:
            centre = points[index]
            size = mass_size * rng.uniform(1.0, 1.5)
            matrix = Matrix.Translation(centre) @ Matrix.Diagonal((size, size, size * .78, 1))
            for vert in bmesh.ops.create_icosphere(mass, subdivisions=3, radius=1.0, matrix=matrix)['verts']:
                vert.co += (vert.co - centre).normalized() * size * .28 * _rough(vert.co, 1.4 / size, seed, 2)
        mass.to_mesh(leaf_mesh)
        mass.free()
        _smooth_faces(leaf_mesh)
        materials = [green]
    else:
        # A clump of leaves over a dark core at the end of every bough: full from outside, never see-through.
        leaf_size = leaf_size or height * leaf_share
        core, verts, faces = bmesh.new(), [], []
        for index in ends:
            size = mass_size * rng.uniform(.85, 1.25)
            count = round(48 * density * (size / leaf_size) ** 2)        # Enough leaves to hide the core.
            _clump(core, verts, faces, points[index], size, size * .8, rng, seed + index, leaf_size, count, False, core_detail)
        leaf_mesh = _foliage_mesh(f'{name} Leaves', core, verts, faces)
        materials = [green, _shade_of(green)]
    crown_object = _new(f'{name} Leaves', leaf_mesh, target)
    crown_object.parent = wood
    for item in materials:
        crown_object.data.materials.append(item)
    return wood


def _pine(name, location, height, trunk_radius, crown_start, crown_width, gnarl, density, seed, bark, foliage, detail, target):
    """A conifer: a straight tapering trunk, tiers of boughs that droop and shorten towards the tip."""
    rng = random.Random(seed)
    fine = {'low': .7, 'medium': 1.0, 'high': 1.5}[detail]
    trunk_radius = trunk_radius or height * .028
    foot = height * crown_start
    reach = (crown_width or .34) * height / 2
    lean = Vector((rng.uniform(-1, 1), rng.uniform(-1, 1), 0)) * gnarl * height * .03

    def middle(z):
        share = z / height
        return lean * math.sin(share * math.pi) + Vector((0, 0, z))

    wood = bmesh.new()
    sides, rings, last = 8, 12, None
    for ring in range(rings):
        share = ring / rings
        radius = trunk_radius * (1 - .93 * share) * (1.7 - 14 * share if share < .05 else 1)
        row = [wood.verts.new(middle(share * height - (trunk_radius if ring == 0 else 0))
                              + Vector((math.cos(math.tau * side / sides), math.sin(math.tau * side / sides), 0)) * radius) for side in range(sides)]
        if last:
            for side in range(sides):
                wood.faces.new((last[side], last[(side + 1) % sides], row[(side + 1) % sides], row[side]))
        last = row
    tip = wood.verts.new(middle(height))
    for side in range(sides):
        wood.faces.new((last[side], last[(side + 1) % sides], tip))

    core, verts, faces = bmesh.new(), [], []
    bmesh.ops.create_cone(core, cap_ends=True, segments=10, radius1=reach * .2, radius2=0.0, depth=(height - foot) * .96,
                          matrix=Matrix.Translation(middle((foot + height) / 2) - Vector((0, 0, (height - foot) * .02))))
    tiers = max(10, min(34, round(height * 2.2 * fine)))
    for tier in range(tiers):
        share = tier / tiers
        z = foot + (height - foot) * share ** .9
        long = reach * ((1 - share) ** .85 + .06) * rng.uniform(.88, 1.08)
        boughs = max(6, round((8 + 7 * (1 - share)) * min(1.3, fine)))
        first = rng.uniform(0, math.tau)
        needle = max(long * .46, height * .04)
        for bough in range(boughs):
            around = first + math.tau * bough / boughs + rng.uniform(-.25, .25)
            out = Vector((math.cos(around), math.sin(around), 0))
            side = Vector((-out.y, out.x, 0))
            start = middle(z + rng.uniform(-.3, .3) * (height - foot) / tiers)
            far = long * rng.uniform(.8, 1.1)
            end = start + out * far + Vector((0, 0, far * (.55 * share - .38)))
            thick = max(trunk_radius * .22 * (1 - share), height * .0025)
            ring = [wood.verts.new(start + (side * math.cos(angle) + Vector((0, 0, 1)) * math.sin(angle)) * thick) for angle in (0, 2.1, 4.2)]
            point = wood.verts.new(start + (end - start) * .8 - Vector((0, 0, far * .05)))
            for index in range(3):
                wood.faces.new((ring[index], ring[(index + 1) % 3], point))
            sprays = max(4, round(7 * density * fine))
            for spray in range(sprays):
                along_bough = .1 + .9 * spray / (sprays - 1)
                place = start + (end - start) * along_bough + Vector((0, 0, -far * .08 * math.sin(along_bough * math.pi)))
                size = needle * (1.05 - .5 * along_bough) * rng.uniform(.85, 1.15)
                for hand in (-1, 1):
                    along = (out * .7 + side * hand * rng.uniform(.6, 1.0) + Vector((0, 0, rng.uniform(-.35, -.05)))).normalized()
                    normal = (Vector((0, 0, 1)) - along * along.z).normalized()
                    _leaf(verts, faces, place, normal, along, size, size * .42)
            along = (end - start).normalized()
            _leaf(verts, faces, end - along * needle * .3, (Vector((0, 0, 1)) - along * along.z).normalized(), along, needle * .6, needle * .22)
    for spike in range(5):                    # The leader at the very top.
        around = math.tau * spike / 5
        along = (Vector((math.cos(around), math.sin(around), 0)) * .35 + Vector((0, 0, 1))).normalized()
        normal = Vector((math.cos(around), math.sin(around), 0))
        normal = (normal - along * normal.dot(along)).normalized()
        _leaf(verts, faces, middle(height * .965), normal, along, height * .045, height * .009)

    mesh = bpy.data.meshes.new(name)
    wood.to_mesh(mesh)
    wood.free()
    _smooth_faces(mesh)
    _remove(name)
    trunk = _new(name, mesh, target, location)
    trunk.data.materials.append(_material(bark, 'Pine Bark', (.2, .12, .08, 1), kind='bark'))
    green = _material(foliage, 'Pine Needles', (.03, .12, .055, 1), kind='leaf')
    crown = _new(f'{name} Leaves', _foliage_mesh(f'{name} Leaves', core, verts, faces), target)
    crown.parent = trunk
    crown.data.materials.append(green)
    crown.data.materials.append(_shade_of(green))
    return trunk


# detail: (subdivision of the wood, leaf length against the height, subdivision of the cores under the leaves)
_TREE_DETAIL = {'low': (0, .06, 1), 'medium': (0, .042, 1), 'high': (1, .028, 2)}


def _shade_of(green):
    """A darker partner of a leaf material, for what lies inside a mass of leaves.

    It is a copy of the material with its colour dimmed where the colour is decided: on the
    shader itself or, for a material built from nodes, after them. The viewport colour of a
    node material says nothing about how it renders.
    """
    name = green.name + ' Shade'
    shade = bpy.data.materials.get(name)
    if shade is not None:
        return shade
    shade = green.copy()
    shade.name = name
    shade.diffuse_color = (*(value * .4 for value in green.diffuse_color[:3]), 1)
    tree = shade.node_tree
    for shader in ([item for item in tree.nodes if item.type == 'BSDF_PRINCIPLED'] if tree else []):
        socket = shader.inputs['Base Color']
        if socket.is_linked:
            source = socket.links[0].from_socket
            dim = tree.nodes.new('ShaderNodeHueSaturation')
            dim.location = (shader.location.x - 200, shader.location.y)
            dim.inputs['Value'].default_value = .4
            tree.links.new(source, dim.inputs['Color'])
            tree.links.new(dim.outputs['Color'], socket)
        else:
            socket.default_value = (*(value * .4 for value in socket.default_value[:3]), 1)
    return shade


def _clump(core, verts, faces, centre, radius, tall, rng, seed, leaf_size, count, grounded, core_detail=2):
    """A rounded mass of leaves: a lumpy core, and leaves lying over it that point outward."""
    centre = Vector(centre)
    matrix = Matrix.Translation(centre) @ Matrix.Diagonal((radius * .8, radius * .8, tall * .8, 1))
    made = bmesh.ops.create_icosphere(core, subdivisions=core_detail, radius=1.0, matrix=matrix)['verts']
    for vert in made:
        vert.co = centre + (vert.co - centre) * (1 + .16 * _rough(vert.co - centre, 2.4 / radius, seed, 3))
    for _ in range(max(8, count)):
        out = _random_direction(rng)
        if grounded:                           # Nothing grows on the underside of a bush.
            out.z = abs(out.z) * .9 + rng.uniform(-.25, .1)
            out.normalize()
        lump = (1 + .18 * _rough(out, 2.0, seed, 3)) * rng.uniform(.84, 1.02)
        place = centre + Vector((out.x * radius, out.y * radius, out.z * tall)) * lump
        along = (out * .6 + _random_direction(rng) + Vector((0, 0, -.35))).normalized()
        normal = (out + _random_direction(rng) * .5).normalized()
        normal = (normal - along * normal.dot(along)).normalized()
        _leaf(verts, faces, place, normal, along, leaf_size * rng.uniform(.7, 1.3), leaf_size * .34)


def _foliage_mesh(name, core, verts, faces):
    """One mesh of the cores (material 1) and the leaves (material 0)."""
    for face in core.faces:
        face.material_index = 1
    leaves = bpy.data.meshes.new(name + ' leaves')
    leaves.from_pydata(verts, [], faces)
    core.from_mesh(leaves)
    bpy.data.meshes.remove(leaves)
    mesh = bpy.data.meshes.new(name)
    core.to_mesh(mesh)
    core.free()
    _smooth_faces(mesh)
    return mesh


def bush(name, location=(0, 0, 0), radius=.6, height=None, seed=0, material=None, leaf_size=None, density=1.0, target=None):
    """A leafy bush or shrub: a dark core hidden under leaves that point outward."""
    rng = random.Random(seed)
    height = height or radius * 1.5
    green = _material(material, 'Leaves', (.13, .33, .07, 1), kind='leaf')
    core, verts, faces = bmesh.new(), [], []
    _clump(core, verts, faces, (0, 0, height * .5), radius, height * .5, rng, seed, leaf_size or radius * .2, round(420 * density), True)
    mesh = _foliage_mesh(name, core, verts, faces)
    _remove(name)
    obj = _new(name, mesh, target, location)
    obj.data.materials.append(green)
    obj.data.materials.append(_shade_of(green))
    obj.rotation_euler.z = rng.uniform(0, math.tau)
    return obj


def _tuft(name, rng, blades, height, radius, material, target):
    verts, faces = [], []
    for _ in range(blades):
        around = rng.uniform(0, math.tau)
        out = Vector((math.cos(around), math.sin(around), 0))
        place = out * radius * rng.random() * .5
        tall = height * rng.uniform(.55, 1.15)
        lean = rng.uniform(.15, .7)
        wide = height * rng.uniform(.05, .085)
        side = Vector((-out.y, out.x, 0))
        base = len(verts)
        for step, share in enumerate((0, .4, .75)):
            middle = place + out * tall * lean * share ** 2 + Vector((0, 0, tall * share))
            thin = wide * (1 - share * .6)
            verts += [middle - side * thin, middle + side * thin]
            if step:
                faces.append((base + step * 2 - 2, base + step * 2 - 1, base + step * 2 + 1, base + step * 2))
        verts.append(place + out * tall * lean + Vector((0, 0, tall)))
        faces.append((base + 4, base + 5, base + 6))
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    _smooth_faces(mesh)
    _remove(name)
    obj = _new(name, mesh, target)
    obj.data.materials.append(material)
    return obj


def grass(name, surface, height=.25, density=30.0, seed=0, material=None, count=None, target=None):
    """Grass over a surface: upright tufts of curved blades, `density` of them to the square metre.

    The default covers the ground when seen from a few metres; use 8 for sparse tufts and 60 for
    a lawn seen close. `count` asks for a number of tufts instead. Like `scatter`, it makes instances.
    """
    rng = random.Random(seed)
    green = _material(material, 'Grass', (.2, .42, .08, 1), kind='grass')
    tufts = [_tuft(f'{name} Tuft {item + 1}', rng, 14, height, height * .6, green, target) for item in range(3)]
    if count is None:
        count = round(min(60000, density * _area(surface)))
    return scatter(name, surface, tufts, count=count, scale=(.6, 1.35), seed=seed, align=False, target=target)


def _area(surface):
    """Area of an object's surface in the world."""
    surface = _object(surface)
    bpy.context.view_layer.update()
    measured = surface.evaluated_get(bpy.context.evaluated_depsgraph_get())
    size = surface.matrix_world.to_scale()
    return sum(face.area for face in measured.data.polygons) * (abs(size.x * size.y * size.z) ** (2 / 3) or 1)


def scatter(name, surface, sources, count=200, scale=(.7, 1.3), seed=0, align=True, spacing=None, clear=(), target=None):
    """Spread copies of objects over a surface: grass, flowers, pebbles, bushes, trees, mushrooms.

    sources: objects to copy (their origin should be at their foot); they are moved into the
    hidden collection '<name> Sources'. `align=True` tilts each copy with the surface;
    False keeps them upright. The copies are instances, so thousands stay light: the object's
    own mesh is empty and its size reads as zero, while the copies show in the viewport and in
    renders. The property 'copies' on the object holds how many were asked for.
    `spacing` is the least distance between copies (it may leave fewer than `count`), and
    `clear` is [(x, y, radius)]: circles in the world that stay empty, for a clearing, a path or
    the foot of something that already stands there.
    """
    surface = _object(surface)
    sources = [_object(item) for item in (sources if isinstance(sources, (list, tuple)) else [sources])]
    kept = list(surface.get('keep_clear', []))
    clear = list(clear) + [tuple(kept[index:index + 3]) for index in range(0, len(kept) - 2, 3)]
    _remove(name)
    store = bpy.data.collections.get(f'{name} Sources') or bpy.data.collections.new(f'{name} Sources')
    if store.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(store)
    for source in sources:
        for owner in list(source.users_collection):
            owner.objects.unlink(source)
        store.objects.link(source)
    store.hide_viewport = store.hide_render = True
    area = _area(surface)

    group = bpy.data.node_groups.new(f'{name} Scatter', 'GeometryNodeTree')
    group.interface.new_socket('Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')
    nodes, links = group.nodes, group.links
    def node(kind, x, **settings):
        made = nodes.new(kind)
        made.location = (x, 0)
        for key, value in settings.items():
            setattr(made, key, value)
        return made
    ground = node('GeometryNodeObjectInfo', -700, transform_space='RELATIVE')
    ground.inputs['Object'].default_value = surface
    points = node('GeometryNodeDistributePointsOnFaces', -450)
    points.inputs['Density'].default_value = count / max(area, 1e-6)
    points.inputs['Seed'].default_value = seed
    parts = node('GeometryNodeCollectionInfo', -450, transform_space='ORIGINAL')
    parts.location.y = -300
    parts.inputs['Collection'].default_value = store
    parts.inputs['Separate Children'].default_value = True
    parts.inputs['Reset Children'].default_value = True
    copies = node('GeometryNodeInstanceOnPoints', 0)
    copies.inputs['Pick Instance'].default_value = True
    spin = node('FunctionNodeRandomValue', -450, data_type='FLOAT')
    spin.location.y = -550
    sizes = node('FunctionNodeRandomValue', -450, data_type='FLOAT')
    sizes.location.y = -800
    def limits(random_node, low, high, seed_value):
        for socket in random_node.inputs:
            if socket.enabled and socket.type == 'VALUE' and socket.name in ('Min', 'Max'):
                socket.default_value = low if socket.name == 'Min' else high
            if socket.name == 'Seed':
                socket.default_value = seed_value
        return next(socket for socket in random_node.outputs if socket.enabled)
    turn = node('FunctionNodeAxisAngleToRotation', -220)
    turn.location.y = -550
    turn.inputs['Axis'].default_value = (0, 0, 1)
    links.new(limits(spin, 0.0, math.tau, seed + 1), turn.inputs['Angle'])
    links.new(ground.outputs['Geometry'], points.inputs['Mesh'])
    if spacing:
        points.distribute_method = 'POISSON'
        points.inputs['Distance Min'].default_value = spacing
        points.inputs['Density Max'].default_value = 1.6 * count / max(area, 1e-6)
    spots = points.outputs['Points']
    if clear:
        where = node('GeometryNodeInputPosition', -450)
        where.location.y = 250
        level = node('ShaderNodeVectorMath', -300, operation='MULTIPLY')
        level.location.y = 250
        level.inputs[1].default_value = (1, 1, 0)
        links.new(where.outputs[0], level.inputs[0])
        taken = None
        for row, circle in enumerate(clear):
            far = node('ShaderNodeVectorMath', -150, operation='DISTANCE')
            far.location.y = 250 + row * 180
            far.inputs[1].default_value = (circle[0], circle[1], 0)
            links.new(level.outputs[0], far.inputs[0])
            near = node('FunctionNodeCompare', 0, data_type='FLOAT', operation='LESS_THAN')
            near.location.y = 250 + row * 180
            near.inputs[1].default_value = circle[2]
            links.new(far.outputs['Value'], near.inputs[0])
            if taken is None:
                taken = near.outputs[0]
            else:
                either = node('FunctionNodeBooleanMath', 120, operation='OR')
                either.location.y = 250 + row * 180
                links.new(taken, either.inputs[0])
                links.new(near.outputs[0], either.inputs[1])
                taken = either.outputs[0]
        empty = node('GeometryNodeDeleteGeometry', 0, domain='POINT')
        empty.location.y = 120
        links.new(spots, empty.inputs['Geometry'])
        links.new(taken, empty.inputs['Selection'])
        spots = empty.outputs[0]
    links.new(spots, copies.inputs['Points'])
    links.new(parts.outputs[0], copies.inputs['Instance'])
    if align:
        tilt = node('FunctionNodeRotateRotation', -100, rotation_space='LOCAL')
        tilt.location.y = -400
        links.new(points.outputs['Rotation'], tilt.inputs['Rotation'])
        links.new(turn.outputs['Rotation'], tilt.inputs['Rotate By'])
        links.new(tilt.outputs['Rotation'], copies.inputs['Rotation'])
    else:
        links.new(turn.outputs['Rotation'], copies.inputs['Rotation'])
    links.new(limits(sizes, scale[0], scale[1], seed + 2), copies.inputs['Scale'])
    end = node('NodeGroupOutput', 250)
    links.new(copies.outputs['Instances'], end.inputs[0])

    obj = _new(name, bpy.data.meshes.new(name), target)
    modifier = obj.modifiers.new('Scatter', 'NODES')
    modifier.node_group = group
    obj['copies'] = int(count)
    return obj


def _with_crown(wood):
    """Put a tree's leaves into the mesh of its wood, so that the tree is one object to copy."""
    crown = bpy.data.objects.get(wood.name + ' Leaves')
    if crown is None:
        return wood
    bm = bmesh.new()
    bm.from_mesh(wood.data)
    wooden, slots = len(bm.faces), len(wood.data.materials)
    bm.from_mesh(crown.data)
    bm.faces.ensure_lookup_table()
    for index in range(wooden, len(bm.faces)):
        bm.faces[index].material_index += slots
    for item in crown.data.materials:
        wood.data.materials.append(item)
    bm.to_mesh(wood.data)
    bm.free()
    _remove(crown.name)
    return wood


def forest(name, surface, count=40, height=(6.0, 11.0), variants=4, spacing=None, clear=(), seed=0, bark=None,
           foliage=None, leaves='leaves', detail='low', kind='broadleaf', target=None, **tree_settings):
    """Many trees over a surface, light enough for hundreds: a few different trees are grown once and copied.

    `height` is the range of their heights, `variants` how many different trees are grown,
    `spacing` the least distance between trunks (about half a tree's height when not given) and
    `clear` is [(x, y, radius)]: circles that stay free of trees, for a clearing or a path.
    kind='pine' makes a conifer forest, which stands closer together.
    Other settings go to `tree` (levels, spread, gnarl, crown_width...). Stand a few single
    trees with `tree` where one is seen close. Like `scatter`, it makes instances.
    """
    rng = random.Random(seed)
    low, high = (height, height) if isinstance(height, (int, float)) else height
    sources = []
    for item in range(max(1, int(variants))):
        settings = dict(gnarl=rng.uniform(.25, .5), spread=rng.uniform(34, 48), crown_start=rng.uniform(.3, .45))
        if kind == 'pine':
            settings = dict(gnarl=rng.uniform(.1, .5), crown_start=rng.uniform(.12, .3), crown_width=rng.uniform(.28, .4))
        settings.update(tree_settings)
        tall = low + (high - low) * (item / max(1, variants - 1) if variants > 1 else .5)
        wood = tree(f'{name} Tree {item + 1}', (0, 0, 0), height=tall, seed=seed + item * 7 + 1, bark=bark, foliage=foliage,
                    leaves=leaves, detail=detail, kind=kind, target=target, **settings)
        sources.append(_with_crown(wood))
    return scatter(name, surface, sources, count=count, scale=(.85, 1.15), seed=seed, align=False,
                   spacing=spacing or (low + high) * (.13 if kind == 'pine' else .22), clear=clear, target=target)


# ---------------------------------------------------------------- details on a body

def _turned(axis):
    """A rotation that carries +Z onto a direction."""
    return Vector((0, 0, 1)).rotation_difference(Vector(axis).normalized()).to_matrix().to_4x4()


def _plain(name, color, roughness=.5, glow=0.0):
    from . import scene_helpers
    made = bpy.data.materials.get(name)
    if made is None:
        made = scene_helpers.material(name, color, 0.0, roughness)
        shader = next((item for item in made.node_tree.nodes if item.type == 'BSDF_PRINCIPLED'), None) if made.node_tree else None
        if glow and shader is not None and 'Emission Strength' in shader.inputs:
            shader.inputs['Emission Color'].default_value = color
            shader.inputs['Emission Strength'].default_value = glow
    return made


def eyes(name, body, place, radius=.05, look=(0, -1, 0), mirror=True, iris=(.3, .16, .05, 1), pupil=.5, sink=.42, target=None):
    """Lively cartoon eyes seated in a body: glossy white, coloured iris, dark pupil and a bright highlight.

    `place` is roughly where one eye goes, in world space; it is moved onto the surface.
    `mirror=True` adds its partner on the other side of the body (across X). `look` is where
    they look, `pupil` the size of the pupil in the iris (0 to 1), `sink` how deep they sit
    (0 on the surface, .5 half buried; the default leaves a little over half showing). Call it after the body is fused.
    """
    body = _object(body)
    bpy.context.view_layer.update()
    places = [Vector(place[:3])]
    if mirror:
        across = body.matrix_world.translation.x
        places.append(Vector((2 * across - place[0], place[1], place[2])))
    materials = [_plain(f'{name} White', (.95, .95, .93, 1), .08), _plain(f'{name} Iris', tuple(iris[:3]) + (1,), .12),
                 _plain(f'{name} Pupil', (.01, .01, .012, 1), .05), _plain(f'{name} Highlight', (1, 1, 1, 1), .1, 3.0)]
    wide = math.radians(40)
    bm = bmesh.new()
    for spot in places:
        point, normal = _snap(body, spot)
        gaze = (Vector(look).normalized() * .6 + normal * .4).normalized()
        centre = point + normal * radius * (1 - 2 * sink)
        made = bmesh.ops.create_uvsphere(bm, u_segments=32, v_segments=24, radius=radius, matrix=Matrix.Translation(centre) @ _turned(gaze))
        for face in {face for vert in made['verts'] for face in vert.link_faces}:
            angle = (face.calc_center_median() - centre).angle(gaze, 0.0)
            face.material_index = 2 if angle < wide * pupil else 1 if angle < wide else 0
            face.smooth = True
        side = gaze.cross(Vector((0, 0, 1)))
        side = side.normalized() if side.length > 1e-6 else Vector((1, 0, 0))
        glint = centre + (gaze + Vector((0, 0, .5)) + side * .35).normalized() * radius * .96
        for vert in bmesh.ops.create_icosphere(bm, subdivisions=2, radius=radius * .17, matrix=Matrix.Translation(glint))['verts']:
            for face in vert.link_faces:
                face.material_index = 3
                face.smooth = True
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    _remove(name)
    obj = _new(name, mesh, target)
    for item in materials:
        mesh.materials.append(item)
    return _follow(obj, body)


def line_on(name, body, points, thickness=.012, material=None, lift=0.0, target=None):
    """A thin cord lying on a surface through `points`: a mouth, brows, belly bands, stripes, seams, wrinkles.

    The points are rough world positions; the line is curved through them and laid onto the
    surface. `lift` raises it off the surface; by default it is half sunk in.
    """
    body = _object(body)
    bpy.context.view_layer.update()
    marks = [Vector(point[:3]) for point in points]
    if len(marks) < 2:
        raise ValueError('a line needs at least two points')
    path = []
    for index in range(len(marks) - 1):
        before, start, end, after = marks[max(0, index - 1)], marks[index], marks[index + 1], marks[min(len(marks) - 1, index + 2)]
        steps = max(2, min(40, round((end - start).length / max(thickness * 3, 1e-5))))
        for step in range(steps):
            share = step / steps
            # A curve through the points (Catmull-Rom), so that three points already give an arc.
            path.append(.5 * ((2 * start) + (end - before) * share + (2 * before - 5 * start + 4 * end - after) * share ** 2
                              + (3 * start - before - 3 * end + after) * share ** 3))
    path.append(marks[-1])
    chain = []
    for spot in path:
        point, normal = _snap(body, spot)
        chain.append((*(point + normal * lift), thickness))
    made = skin_body(name, [chain], subdivision=1, target=target,
                     material=_material(material, f'{name} Material', (.03, .02, .02, 1)) if material else _plain('Dark Line', (.03, .02, .02, 1), .6))
    return _follow(made, body)


def mouth(name, body, left, right, smile=.35, thickness=.012, material=None, target=None):
    """A mouth line between two corner points on a face: smiling, or sad with a negative `smile`."""
    left, right = Vector(left[:3]), Vector(right[:3])
    drop = smile * (right - left).length * .5
    points = []
    for share in (0, .25, .5, .75, 1):
        point = left.lerp(right, share)
        point.z -= drop * (1 - (2 * share - 1) ** 2)
        points.append(point)
    return line_on(name, body, points, thickness, material, target=target)


def spikes(name, body, places, length=.1, radius=.03, lean=(0, 0, 0), flat=1.0, material=None, sink=.15, target=None):
    """Pointed parts standing on a surface: claws, toenails, teeth, horns, back plates, spines, thorns.

    places: rough world points, each moved onto the surface; a place may be (x, y, z, scale).
    Every spike stands straight out of the surface where it is, bent towards `lean`. `flat`
    below 1 thins them across X into plates. `sink` is the share of the length buried in the body.
    """
    body = _object(body)
    bpy.context.view_layer.update()
    if not places:
        raise ValueError('places must not be empty')
    bm = bmesh.new()
    for spot in places:
        size = spot[3] if len(spot) > 3 else 1.0
        point, normal = _snap(body, spot)
        axis = (normal + Vector(lean)).normalized()
        long = length * size
        matrix = (Matrix.Translation(point - axis * long * sink) @ Matrix.Diagonal((flat, 1, 1, 1)) @ _turned(axis)
                  @ Matrix.Translation((0, 0, long / 2)))
        bmesh.ops.create_cone(bm, cap_ends=True, segments=14, radius1=radius * size, radius2=radius * size * .06, depth=long, matrix=matrix)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    _smooth_faces(mesh)
    _remove(name)
    obj = _new(name, mesh, target)
    mesh.materials.append(_material(material, f'{name} Material', (.9, .87, .78, 1)) if material else _plain('Horn', (.9, .87, .78, 1), .35))
    return _follow(obj, body)


# ---------------------------------------------------------------- light and checks

def _bounds(objects):
    low, high = Vector((math.inf,) * 3), Vector((-math.inf,) * 3)
    for obj in objects:
        for corner in obj.bound_box:
            place = obj.matrix_world @ Vector(corner)
            low = Vector(map(min, low, place))
            high = Vector(map(max, high, place))
    return (low, high) if low.x < math.inf else (Vector((-5, -5, 0)), Vector((5, 5, 5)))


def daylight(elevation=45.0, rotation=135.0, strength=4.0, warmth=.3, sky=1.0, haze=0.0, name='Sun', target=None):
    """Outdoor light in one call: a sun, a sky that matches it and, with `haze` above 0, mist that thickens with distance.

    `elevation` is the height of the sun in degrees (10 for evening, 60 for midday), `rotation`
    the compass direction it shines towards, `warmth` its colour from white (0) to orange (1),
    `sky` the brightness of the sky and `haze` the mist from 0 to 1. The mist is a box around
    what is in the scene; mist put on the world itself renders black. Returns the sun.
    """
    scene = bpy.context.scene
    bpy.context.view_layer.update()
    light = bpy.data.lights.get(name) if bpy.data.lights.get(name) and bpy.data.lights[name].type == 'SUN' else bpy.data.lights.new(name, 'SUN')
    light.energy = strength
    light.angle = math.radians(2.0)
    light.color = (1.0, 1.0 - .24 * warmth, 1.0 - .5 * warmth)
    sun = bpy.data.objects.get(name)
    if sun is None or sun.data != light:
        sun = bpy.data.objects.new(name, light)
        (target or _home()).objects.link(sun)
    sun.rotation_euler = (math.radians(90 - elevation), 0, math.radians(rotation))
    world = scene.world or bpy.data.worlds.new('World')
    scene.world = world
    world.use_nodes = True
    nodes, links = world.node_tree.nodes, world.node_tree.links
    nodes.clear()
    out = nodes.new('ShaderNodeOutputWorld')
    back = nodes.new('ShaderNodeBackground')
    # A sky that is light near the horizon and bluer overhead, a little warm when the sun is low.
    ray = nodes.new('ShaderNodeNewGeometry')
    split = nodes.new('ShaderNodeSeparateXYZ')
    ramp = nodes.new('ShaderNodeValToRGB')
    low_sun = max(0.0, min(1.0, 1 - elevation / 40)) * warmth
    ramp.color_ramp.elements[0].position, ramp.color_ramp.elements[1].position = .0, .55
    ramp.color_ramp.elements[0].color = (.78 + .2 * low_sun, .84 - .1 * low_sun, .9 - .35 * low_sun, 1)
    ramp.color_ramp.elements[1].color = (.2, .42, .85, 1)
    back.inputs['Strength'].default_value = sky
    links.new(ray.outputs['Incoming'], split.inputs['Vector'])
    links.new(split.outputs['Z'], ramp.inputs['Fac'])
    links.new(ramp.outputs['Color'], back.inputs['Color'])
    links.new(back.outputs['Background'], out.inputs['Surface'])
    old = bpy.data.objects.get(f'{name} Haze')
    if old is not None:
        _remove(old.name)
    if haze > 0:
        things = [obj for obj in scene.objects if obj.type == 'MESH' and obj.visible_get()]
        low, high = _bounds(things)
        size = (high - low) * 1.3 + Vector((2, 2, 2))
        bm = bmesh.new()
        bmesh.ops.create_cube(bm, size=1.0, matrix=Matrix.Translation((low + high) / 2) @ Matrix.Diagonal((*size, 1)))
        mesh = bpy.data.meshes.new(f'{name} Haze')
        bm.to_mesh(mesh)
        bm.free()
        box = _new(f'{name} Haze', mesh, target)
        box.display_type = 'WIRE'
        box.hide_select = True
        mist = bpy.data.materials.get(f'{name} Haze') or bpy.data.materials.new(f'{name} Haze')
        mist.use_nodes = True
        mist.node_tree.nodes.clear()
        end = mist.node_tree.nodes.new('ShaderNodeOutputMaterial')
        fog = mist.node_tree.nodes.new('ShaderNodeVolumePrincipled')
        fog.inputs['Density'].default_value = haze * .45 / max(size.x, size.y)
        fog.inputs['Color'].default_value = (.85, .9, 1, 1)
        fog.inputs['Anisotropy'].default_value = .3
        mist.node_tree.links.new(fog.outputs[0], end.inputs['Volume'])
        mesh.materials.append(mist)
    return sun


def check(objects=None, ground=0.0, budget=400000, quick=False):
    """Measure what was built, because a picture hides these: weight, loose pieces, holes and parts that float.

    Returns {'faces': the faces of the real meshes, 'drawn': the same with every copy counted, 'objects': the heaviest ones with their
    faces, pieces, whether the surface is closed, size and the gap to the nearest other object,
    'problems': plain sentences, empty when nothing was found}. `objects` limits it to some
    objects or names; `ground` is the height things may stand on; `budget` the faces a scene may have.
    `quick=True` leaves out pieces and holes. It runs by itself after every build that adds objects,
    and what it finds comes back in that build's `progress.problems`.
    """
    bpy.context.view_layer.update()
    graph = bpy.context.evaluated_depsgraph_get()
    chosen = ([obj for obj in (_object(item) for item in objects) if obj.type == 'MESH'] if objects else
              [obj for obj in bpy.context.view_layer.objects if obj.type == 'MESH' and obj.visible_get()])
    names = {obj.name for obj in chosen}
    weight, real = {}, 0
    for copy in graph.object_instances:
        if copy.object.type != 'MESH':
            continue
        owner = (copy.parent.original if copy.is_instance and copy.parent else copy.object.original).name
        if owner in names:
            weight[owner] = weight.get(owner, 0) + len(copy.object.data.polygons)
            real += 0 if copy.is_instance else len(copy.object.data.polygons)
    report, problems, solid = [], [], []
    for obj in chosen:
        measured = obj.evaluated_get(graph)
        mesh = measured.data
        entry = dict(name=obj.name, faces=weight.get(obj.name, 0))
        if obj.get('copies'):
            entry['copies'] = obj['copies']
        if 0 < len(mesh.polygons) <= 400000 and quick:
            low, high = _bounds([obj])
            solid.append((obj, measured, low, high, entry))
        elif 0 < len(mesh.polygons) <= 400000:
            bm = bmesh.new()
            bm.from_mesh(mesh)
            group = list(range(len(bm.verts)))
            def top(item):
                while group[item] != item:
                    group[item] = group[group[item]]
                    item = group[item]
                return item
            for edge in bm.edges:
                group[top(edge.verts[0].index)] = top(edge.verts[1].index)
            entry['pieces'] = len({top(item) for item in range(len(group))})
            entry['closed'] = all(len(edge.link_faces) == 2 for edge in bm.edges)
            bm.free()
            low, high = _bounds([obj])
            entry['size'] = [round(value, 3) for value in high - low]
            solid.append((obj, measured, low, high, entry))
        report.append(entry)
    if len(solid) <= 60:
        for obj, measured, low, high, entry in solid:
            reach = max(high - low)
            step = max(1, len(measured.data.vertices) // 120)
            samples = [obj.matrix_world @ measured.data.vertices[index].co for index in range(0, len(measured.data.vertices), step)]
            gap = math.inf
            for other, other_measured, other_low, other_high, _ in solid:
                if other is obj:
                    continue
                apart = max(max(low[axis] - other_high[axis], other_low[axis] - high[axis]) for axis in range(3))
                if apart >= gap:
                    continue
                inverse = other.matrix_world.inverted_safe()
                for place in samples:
                    found, point, _, _ = other_measured.closest_point_on_mesh(inverse @ place)
                    if found:
                        gap = min(gap, (other.matrix_world @ point - place).length)
            entry['gap'] = round(gap, 3) if gap < math.inf else None
            allowed = max(reach * .08, .01)
            if gap < math.inf and gap > allowed and low.z - ground > allowed:
                problems.append(f"'{obj.name}' floats: the nearest object is {gap:.2f} away and it is {low.z - ground:.2f} above the ground")
    report.sort(key=lambda entry: -entry['faces'])
    if real > budget:
        heavy = ', '.join(f"'{entry['name']}' {entry['faces']:,}" for entry in report if not entry.get('copies'))
        problems.append(f'The meshes have {real:,} faces, over the {budget:,} wanted; the heaviest: {heavy[:160]}')
    return dict(faces=real, drawn=sum(weight.values()), objects=report[:25], problems=problems)


# ---------------------------------------------------------------- working a surface

def _ready(obj):
    """An object's mesh with its modifiers made real, for work on its points."""
    obj = _object(obj)
    if obj.type != 'MESH':
        raise ValueError(f'{obj.name!r} is not a mesh')
    if obj.modifiers:
        _bake(obj)
    bpy.context.view_layer.update()
    return obj


def _local_stroke(mesh, world, back, spots, aims, radius, kind, strength):
    """Bulk access for dense localized brushes. Commit coordinates only after all strokes succeed."""
    try:
        import numpy as np
    except ImportError:
        return None
    count = len(mesh.vertices)
    xyz = np.empty((count, 3), dtype=np.float32)
    mesh.vertices.foreach_get('co', xyz.ravel())
    moving = np.zeros(count, dtype=bool)
    transform = np.asarray(world, dtype=np.float32)
    edges = None
    for spot, aim in zip(spots, aims):
        delta = np.einsum('ij,kj->ki', transform[:3, :3], xyz)
        delta += transform[:3, 3]
        delta -= np.asarray(spot, dtype=np.float32)
        dist2 = np.einsum('ij,ij->i', delta, delta)
        ids = np.flatnonzero(dist2 < radius * radius)
        if not len(ids):
            continue
        moving[ids] = True
        weight = (1 - dist2[ids, None] / (radius * radius)) ** 2
        if kind == 'smooth':
            if edges is None:
                edges = np.empty((len(mesh.edges), 2), dtype=np.int32)
                mesh.edges.foreach_get('vertices', edges.ravel())
            # Include neighbors outside the brush. Each pass reads the previous pass in full.
            lookup = np.full(count, -1, dtype=np.int32)
            lookup[ids] = np.arange(len(ids))
            a, b = edges.T
            left, right = lookup[a] >= 0, lookup[b] >= 0
            rows = np.concatenate((lookup[a[left]], lookup[b[right]]))
            neighbors = np.concatenate((b[left], a[right]))
            degree = np.maximum(1, np.bincount(rows, minlength=len(ids)))[:, None]
            factor = weight * min(1., max(0., strength))
            for _ in range(4):
                total = np.column_stack([np.bincount(rows, weights=xyz[neighbors, j], minlength=len(ids))
                                         for j in range(3)])
                xyz[ids] += (total / degree - xyz[ids]) * factor
        elif kind == 'push':
            xyz[ids] += np.asarray(back.to_3x3() @ aim) * (strength * radius * weight)
        else:  # Pinch commutes with the affine transform.
            xyz[ids] += (np.asarray(back @ spot) - xyz[ids]) * (min(1., max(-1., strength)) * .6 * weight)
    if moving.any():
        mesh.vertices.foreach_set('co', xyz.ravel())
        mesh.update()
        bpy.context.view_layer.update()
    return int(moving.sum())


def sculpt(obj, kind='inflate', center=None, radius=None, strength=.3, direction=None, mirror=False):
    """Reshape part of a surface as a soft brush would, fading out from `center` to `radius`.

    kind: 'inflate' swells the surface (a negative strength hollows it: an eye socket, a dimple),
    'push' moves it along `direction`, 'smooth' evens it out, 'flatten' presses it onto a plane
    facing `direction`, 'pinch' draws it towards the center (a crease, a sharper ridge).
    `strength` is a share of the radius for inflate and push, and from 0 to 1 for the others.
    Without a center the whole surface is worked, with strength as a share of its size.
    `mirror=True` does the same on the other side of the body (across X). Returns the points moved.
    """
    if kind not in ('inflate', 'push', 'smooth', 'flatten', 'pinch'):
        raise ValueError("kind must be 'inflate', 'push', 'smooth', 'flatten' or 'pinch'")
    if kind == 'push' and direction is None:
        raise ValueError('push needs a direction')
    if (center is None) != (radius is None):
        raise ValueError('give a center and a radius together, or neither')
    obj = _ready(obj)
    world = obj.matrix_world
    back = world.inverted_safe()
    turn = back.to_3x3().transposed()
    spots = [None] if center is None else [Vector(center)]
    aims = [Vector(direction).normalized() if direction is not None else None]
    if mirror and center is not None:
        across = world.translation.x
        spots.append(Vector((2 * across - center[0], center[1], center[2])))
        aims.append(Vector((-aims[0].x, aims[0].y, aims[0].z)) if aims[0] is not None else None)
    if (kind in ('smooth', 'push', 'pinch') and center is not None and radius > 0
            and len(obj.data.vertices) >= 10000 and not obj.data.shape_keys
            and obj.mode == 'OBJECT' and abs(world.to_3x3().determinant()) > 1e-10):
        count = _local_stroke(obj.data, world, back, spots, aims, radius, kind, strength)
        if count is not None:
            return count
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()
    size = max(obj.dimensions) or 1.0
    moved = set()
    for spot, aim in zip(spots, aims):
        reach = radius if spot is not None else size
        weights = {}
        for vert in bm.verts:
            if spot is None:
                weights[vert] = 1.0
                continue
            far = (world @ vert.co - spot).length / reach
            if far < 1:
                weights[vert] = (1 - far * far) ** 2
        if not weights:
            continue
        moved.update(vert.index for vert in weights)
        if kind == 'smooth':
            for _ in range(4):
                goal = {vert: sum((edge.other_vert(vert).co for edge in vert.link_edges), Vector()) / max(1, len(vert.link_edges))
                        for vert in weights}
                for vert, weight in weights.items():
                    vert.co = vert.co.lerp(goal[vert], max(0.0, min(1.0, strength)) * weight)
            continue
        plane = aim
        if kind == 'flatten' and plane is None:
            plane = sum(((turn @ vert.normal) * weight for vert, weight in weights.items()), Vector()).normalized()
        heart = spot if spot is not None else world @ (sum((vert.co for vert in weights), Vector()) / len(weights))
        for vert, weight in weights.items():
            place = world @ vert.co
            if kind == 'inflate':
                place += (turn @ vert.normal).normalized() * strength * reach * weight
            elif kind == 'push':
                place += aim * strength * reach * weight
            elif kind == 'pinch':
                place = place.lerp(heart, max(-1.0, min(1.0, strength)) * weight * .6)
            else:
                place -= plane * (place - heart).dot(plane) * max(0.0, min(1.0, strength)) * weight
            vert.co = back @ place
        bm.normal_update()
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    bpy.context.view_layer.update()
    return len(moved)


def tint(obj, color, center=None, radius=None, facing=None, soft=.5, amount=1.0):
    """Blend a colour into part of a surface with a soft edge, where `paint` makes a hard one.

    For a dark back fading into a pale belly, blush on cheeks, dusty feet, a lighter muzzle,
    moss creeping up a trunk. The part is a ball (center, radius; radius may be (rx, ry, rz)),
    the faces that look towards `facing`, or both. `soft` is how wide the fade is (0 hard, 1
    fading all the way) and `amount` how strong the colour is. It works on a fine mesh, such as
    a fused body, and can be called many times. Returns the points coloured.
    """
    obj = _ready(obj)
    mesh = obj.data
    if center is None and facing is None:
        raise ValueError('give a center and radius, a facing direction, or both')
    if center is not None and radius is None:
        raise ValueError('center needs a radius')
    layer = mesh.attributes.get('Tint')
    if layer is None or layer.domain != 'POINT' or layer.data_type != 'FLOAT_COLOR':
        if layer is not None:
            mesh.attributes.remove(layer)
        layer = mesh.attributes.new('Tint', 'FLOAT_COLOR', 'POINT')
        for item in layer.data:
            item.color = (0, 0, 0, 0)
    world = obj.matrix_world
    turn = world.to_3x3().inverted_safe().transposed()
    middle = Vector(center) if center is not None else None
    reach = Vector((radius,) * 3 if isinstance(radius, (int, float)) else radius) if radius is not None else None
    towards = Vector(facing).normalized() if facing is not None else None
    soft = max(1e-4, min(1.0, soft))
    wanted = Vector(color[:3])
    # Writing a color can invalidate Blender's normal cache. Tint never moves
    # vertices, so read normals once before interleaving reads with color writes.
    normals = None
    if towards is not None and len(mesh.vertices):
        from array import array
        normals = array('f', [0.0]) * (3 * len(mesh.vertices))
        mesh.vertices.foreach_get('normal', normals)
    done = 0
    for vert in mesh.vertices:
        weight = 1.0
        if middle is not None:
            offset = world @ vert.co - middle
            far = math.sqrt((offset.x / reach.x) ** 2 + (offset.y / reach.y) ** 2 + (offset.z / reach.z) ** 2)
            weight *= max(0.0, min(1.0, (1 - far) / soft))
        if towards is not None and weight:
            start = 3 * vert.index
            normal = Vector(normals[start:start + 3])
            weight *= max(0.0, min(1.0, ((turn @ normal).normalized().dot(towards) + soft) / (2 * soft)))
        weight *= max(0.0, min(1.0, amount))
        if weight <= 0:
            continue
        old = layer.data[vert.index].color
        cover = old[3] + weight * (1 - old[3])
        mixed = (Vector(old[:3]) * old[3] * (1 - weight) + wanted * weight) / cover
        layer.data[vert.index].color = (*mixed, cover)
        done += 1
    if not mesh.materials:
        mesh.materials.append(_material(None, f'{obj.name} Base', (.8, .8, .8, 1)))
    for material in mesh.materials:
        tree = material.node_tree if material else None
        shader = next((item for item in tree.nodes if item.type == 'BSDF_PRINCIPLED'), None) if tree else None
        if shader is None or tree.nodes.get('Tint blend'):
            continue
        source = tree.nodes.new('ShaderNodeAttribute')
        source.attribute_name = 'Tint'
        source.location = (shader.location.x - 420, shader.location.y + 220)
        blend = tree.nodes.new('ShaderNodeMix')
        blend.name = 'Tint blend'
        blend.data_type = 'RGBA'
        blend.location = (shader.location.x - 210, shader.location.y + 120)
        socket = lambda sockets, identifier: next(item for item in sockets if item.identifier == identifier)
        base = shader.inputs['Base Color']
        if base.is_linked:
            tree.links.new(base.links[0].from_socket, socket(blend.inputs, 'A_Color'))
        else:
            socket(blend.inputs, 'A_Color').default_value = base.default_value
        tree.links.new(source.outputs['Color'], socket(blend.inputs, 'B_Color'))
        tree.links.new(source.outputs['Alpha'], socket(blend.inputs, 'Factor_Float'))
        tree.links.new(socket(blend.outputs, 'Result_Color'), base)
    mesh.update()
    return done


def _alone(obj):
    """Make an object the only selected one and the active one, as operators expect."""
    for other in bpy.context.view_layer.objects:
        other.select_set(other == obj)
    bpy.context.view_layer.objects.active = obj


def quads(obj, faces=4000, symmetry=False, high_detail=False):
    """Rebuild a dense body as a light mesh of even four-sided faces, which shades, unwraps and bends better.

    Use it on a fused body before painting it: colour regions are lost. `faces` is about how
    many faces to aim for. Blender cannot do this for every mesh; then the body is left as it
    was and the answer is False. It is slow on dense bodies: many faces, or a body much denser
    than a default fuse, are refused unless `high_detail=True`.
    """
    if isinstance(faces, bool) or not isinstance(faces, (int, float)) or not math.isfinite(faces) or int(faces) < 1:
        raise ValueError('faces must be a positive number')
    _limit(int(faces), QUADS_FACES, high_detail, 'faces', 'aim for fewer faces')
    source = _object(obj)
    if source.type == 'MESH':
        # Count what Quadriflow would read, modifiers included, before anything is changed.
        bpy.context.view_layer.update()
        dense = len(source.evaluated_get(bpy.context.evaluated_depsgraph_get()).data.polygons)
        _limit(dense, QUADS_SOURCE_FACES, high_detail, f'{source.name!r} face count',
               'rebuild it at a lower fuse or blob resolution first, or skip br.quads: paint, tint, sculpt and details '
               'do not need it')
    obj = _ready(source)
    spare = obj.data.copy()
    materials = list(obj.data.materials)
    _alone(obj)
    try:
        done = 'FINISHED' in bpy.ops.object.quadriflow_remesh(mode='FACES', target_faces=int(faces), use_mesh_symmetry=symmetry,
                                                              use_preserve_sharp=False, use_preserve_boundary=False, seed=0)
    except RuntimeError:
        done = False
    if not done or not obj.data.polygons:
        failed = obj.data
        obj.data = spare
        if failed != spare and failed.users == 0:
            bpy.data.meshes.remove(failed)
        return False
    bpy.data.meshes.remove(spare)
    if not obj.data.materials:
        for item in materials:
            obj.data.materials.append(item)
    _smooth_faces(obj.data)
    return True


def unwrap(obj, margin=.02):
    """Give a mesh a UV map, laid out without stretching, so that image textures and baking work on it."""
    obj = _ready(obj)
    _alone(obj)
    bpy.ops.object.mode_set(mode='EDIT')
    try:
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.uv.smart_project(island_margin=margin)
    finally:
        bpy.ops.object.mode_set(mode='OBJECT')
    return obj.data.uv_layers.active.name if obj.data.uv_layers.active else None


def rig(name, body, bones, mirror=False, target=None):
    """A skeleton for a body, weighted to it, so that the body can be posed and animated.

    bones: {'spine': [(x, y, z), ...], 'arm': [...]}: every chain is a row of joints, and a
    chain that starts on a joint of another grows from that bone. `mirror=True` makes the
    chains that lie off the middle on both sides (across X), named '.L' and '.R'. Use it on one
    fused body. A chain that starts on no joint hangs from the nearest bone made before it, so
    the skeleton is one piece, and what was attached to the body (eyes, mouth, claws) follows
    the bone nearest to it. Returns the armature; its property 'weighted' says whether the body
    follows the bones (Blender cannot weight every mesh).
    """
    body = _ready(body)
    details = [child for child in body.children if child.type != 'ARMATURE']
    chains = bones.items() if isinstance(bones, dict) else enumerate(bones)
    _remove(name)
    data = bpy.data.armatures.new(name)
    frame = bpy.data.objects.new(name, data)
    (target or _home()).objects.link(frame)
    _alone(frame)
    bpy.ops.object.mode_set(mode='EDIT')
    try:
        ends = {}
        for label, joints in chains:
            if len(joints) < 2:
                raise ValueError(f'the chain {label!r} needs at least two joints')
            sides = [('', 1)]
            if mirror and any(abs(joint[0]) > 1e-4 for joint in joints):
                sides = [('.L', 1), ('.R', -1)]
            for suffix, sign in sides:
                parent = None
                for index in range(len(joints) - 1):
                    head = Vector((joints[index][0] * sign, joints[index][1], joints[index][2]))
                    tail = Vector((joints[index + 1][0] * sign, joints[index + 1][1], joints[index + 1][2]))
                    bone = data.edit_bones.new(f'{label} {index + 1}{suffix}')
                    bone.head, bone.tail = head, tail
                    key = tuple(round(value, 4) for value in head)
                    bone.parent = parent or ends.get(key)
                    if bone.parent is None and len(data.edit_bones) > 1:
                        bone.parent = min((other for other in data.edit_bones if other != bone),
                                          key=lambda other: min((other.head - head).length, (other.tail - head).length))
                    bone.use_connect = parent is not None
                    ends[tuple(round(value, 4) for value in tail)] = bone
                    parent = bone
    finally:
        bpy.ops.object.mode_set(mode='OBJECT')
    weighted = False
    for way in ('ARMATURE_AUTO', 'ARMATURE_ENVELOPE'):
        for other in bpy.context.view_layer.objects:
            other.select_set(other in (body, frame))
        bpy.context.view_layer.objects.active = frame
        for group in list(body.vertex_groups):
            if group.name in data.bones:
                body.vertex_groups.remove(group)
        try:
            bpy.ops.object.parent_set(type=way)
        except RuntimeError:
            continue
        weighted = sum(1 for vert in body.data.vertices if vert.groups) > len(body.data.vertices) * .9
        if weighted:
            break
    frame['weighted'] = weighted
    bpy.context.view_layer.update()
    for detail in details:
        # A detail goes with the bone its middle lies nearest to.
        place = detail.matrix_world.copy()
        low, high = _bounds([detail])
        middle = frame.matrix_world.inverted_safe() @ ((low + high) / 2)

        def away(bone):
            along = bone.tail_local - bone.head_local
            share = max(0.0, min(1.0, (middle - bone.head_local).dot(along) / max(along.length_squared, 1e-12)))
            return (middle - bone.head_local - along * share).length

        detail.parent = frame
        detail.parent_type = 'BONE'
        detail.parent_bone = min(data.bones, key=away).name
        detail.matrix_world = place
    return frame
