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


def _new(name, mesh, target=None, location=(0, 0, 0)):
    obj = bpy.data.objects.new(name, mesh)
    (target or bpy.context.scene.collection).objects.link(obj)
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


def _one_skin(bm, name, resolution, smooth, material, target):
    """Finish loose, overlapping volumes as one smooth closed surface with its origin under its middle."""
    low = Vector(tuple(min(v.co[i] for v in bm.verts) for i in range(3)))
    high = Vector(tuple(max(v.co[i] for v in bm.verts) for i in range(3)))
    origin = Vector(((low.x + high.x) / 2, (low.y + high.y) / 2, low.z))
    bmesh.ops.translate(bm, verts=bm.verts, vec=-origin)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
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

def blob(name, balls, resolution=110, smooth=10, material=None, target=None):
    """One smooth body from overlapping round volumes: heads, torsos, muzzles, paws, clouds.

    balls: [(x, y, z, radius)] or [(x, y, z, rx, ry, rz)] for a stretched ball, with three
    more numbers for its rotation in degrees. Where balls overlap they merge without a seam.
    `resolution` is the detail across the longest side; `smooth` rounds the joins (0 keeps creases).
    """
    if not balls:
        raise ValueError('balls must not be empty')
    bm = bmesh.new()
    for ball in balls:
        rest = list(ball[3:])
        radii = rest[:3] if len(rest) >= 3 else [rest[0]] * 3
        turn = [math.radians(angle) for angle in rest[3:6]] if len(rest) >= 6 else (0, 0, 0)
        matrix = Matrix.Translation(ball[:3]) @ Euler(turn).to_matrix().to_4x4() @ Matrix.Diagonal((*radii, 1))
        bmesh.ops.create_uvsphere(bm, u_segments=24, v_segments=14, radius=1.0, matrix=matrix)
    return _one_skin(bm, name, resolution, smooth, _material(material, f'{name} Material', (.8, .8, .8, 1)) if material else None,
                     target)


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


def fuse(objects, name, resolution=120, smooth=8, material=None, keep=False, target=None):
    """Join any overlapping objects into one continuous smooth surface, as if modelled from one piece of clay.

    Use it on a body blocked out from blobs, skin bodies and ordinary primitives. The parts
    are removed unless `keep=True`. The result has one material; colour regions with `paint`.
    """
    sources = [_object(item) for item in objects]
    if not sources:
        raise ValueError('objects must not be empty')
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
    if not keep:
        for source in sources:
            if source.name != name:
                _remove(source.name)
    return _one_skin(bm, name, resolution, smooth, chosen, target)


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

def rock(name, location=(0, 0, 0), size=1.0, seed=0, material=None, roughness=.35, detail=5, faceted=False, target=None):
    """A natural rock or boulder with broad chiselled faces, worn edges and a rough surface, sitting on the ground.

    `size` may be (x, y, z). `roughness` runs from 0 (a smooth river stone) to about .7 (craggy).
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


def terrain(name, size=20.0, relief=.4, hill=0.0, hill_radius=None, seed=0, material=None, resolution=96,
            location=(0, 0, 0), round=True, target=None):
    """Natural ground: a patch of rolling land `size` across, optionally with one hill of height `hill` in the middle.

    The patch is round, like a diorama, unless `round=False` asks for a square.
    """
    hill_radius = hill_radius or size * .28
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
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    _smooth_faces(mesh)
    _remove(name)
    obj = _new(name, mesh, target, location)
    obj.data.materials.append(_material(material, 'Ground', (.16, .3, .09, 1), kind='grass'))
    return obj


def surface_at(obj, origin, direction):
    """Where a ray from `origin` along `direction` first meets a surface: (point, normal) in world space, or None.

    Use it to seat eyes, a nose, claws or spikes on a body, and anything on uneven ground.
    """
    obj = _object(obj)
    bpy.context.view_layer.update()
    inverse = obj.matrix_world.inverted_safe()
    aim = inverse.to_3x3() @ Vector(direction)
    if aim.length < 1e-9:
        raise ValueError('direction must not be zero')
    hit, place, normal, _ = obj.ray_cast(inverse @ Vector(origin), aim.normalized())
    if not hit:
        return None
    return obj.matrix_world @ place, (inverse.to_3x3().transposed() @ normal).normalized()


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
         foliage=None, target=None):
    """A branching tree grown from a few numbers: flared trunk with roots, tapering boughs and a crown.

    leaves: 'leaves' for clumps of single leaves at the ends of the boughs, 'canopy' for soft
    rounded masses (stylised or low-poly), None for a bare tree. `spread` is the angle of the
    boughs in degrees, `gnarl` how crooked they are (0 straight, .6 ancient), `crown_start` where
    the trunk divides (share of the height) and `crown_width` how wide the crown is against the
    height (1.3 for a broad old oak, .5 for a poplar; None leaves it as it grew).
    The crown is the child object '<name> Leaves'.
    """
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
    fine = wood.modifiers.new('Subdivision', 'SUBSURF')
    fine.levels = fine.render_levels = 1
    _bake(wood)
    _smooth_faces(wood.data)
    wood.data.materials.append(_material(bark, 'Bark', (.19, .12, .07, 1), kind='bark'))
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
        leaf_size = leaf_size or height * .028
        core, verts, faces = bmesh.new(), [], []
        for index in ends:
            size = mass_size * rng.uniform(.85, 1.25)
            count = round(48 * density * (size / leaf_size) ** 2)        # Enough leaves to hide the core.
            _clump(core, verts, faces, points[index], size, size * .8, rng, seed + index, leaf_size, count, False)
        leaf_mesh = _foliage_mesh(f'{name} Leaves', core, verts, faces)
        materials = [green, _shade_of(green)]
    crown_object = _new(f'{name} Leaves', leaf_mesh, target)
    crown_object.parent = wood
    for item in materials:
        crown_object.data.materials.append(item)
    return wood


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


def _clump(core, verts, faces, centre, radius, tall, rng, seed, leaf_size, count, grounded):
    """A rounded mass of leaves: a lumpy core, and leaves lying over it that point outward."""
    centre = Vector(centre)
    matrix = Matrix.Translation(centre) @ Matrix.Diagonal((radius * .8, radius * .8, tall * .8, 1))
    made = bmesh.ops.create_icosphere(core, subdivisions=2, radius=1.0, matrix=matrix)['verts']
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


def scatter(name, surface, sources, count=200, scale=(.7, 1.3), seed=0, align=True, target=None):
    """Spread copies of objects over a surface: grass, flowers, pebbles, bushes, trees, mushrooms.

    sources: objects to copy (their origin should be at their foot); they are moved into the
    hidden collection '<name> Sources'. `align=True` tilts each copy with the surface;
    False keeps them upright. The copies are instances, so thousands stay light: the object's
    own mesh is empty and its size reads as zero, while the copies show in the viewport and in
    renders. The property 'copies' on the object holds how many were asked for.
    """
    surface = _object(surface)
    sources = [_object(item) for item in (sources if isinstance(sources, (list, tuple)) else [sources])]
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
    links.new(points.outputs['Points'], copies.inputs['Points'])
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
