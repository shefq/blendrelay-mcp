# Example agent script: a wall shelf built to physical dimensions inside a rotated guide box.
# Run through general.execute; the scene has an object 'Shelf Guide' (a box rotated about Z).
# Repeated boards are linked copies of one board; a lofted vase is fitted into one compartment
# and seated on its board. Sizes are meters, converted once with units='m' / the scene scale.
from mathutils import Matrix, Vector

meters = 1 / bpy.context.scene.unit_settings.scale_length   # Blender units per meter.
guide = bpy.data.objects['Shelf Guide']
oak = br.material('Shelf Oak', (.55, .38, .22, 1), roughness=.55)
clay = br.material('Shelf Vase Clay', (.7, .35, .25, 1), roughness=.5)

width, depth, height, board = .8 * meters, .25 * meters, 1.0 * meters, .02 * meters
frame = bpy.data.objects.new('Shelf Frame', None)       # The assembly's handle, aligned with the guide.
bpy.context.collection.objects.link(frame)
frame.matrix_world = Matrix.Translation(guide.matrix_world.translation) @ guide.matrix_world.to_quaternion().to_matrix().to_4x4()

parts = []
for side in (-1, 1):
    panel = br.cube(f'Shelf Side', location=(side * (width - board) / 2, 0, 0), dimensions=(board, depth, height), material=oak)
    parts.append(panel)
back = br.cube('Shelf Back', location=(0, (depth - board) / 2, 0), dimensions=(width - 2 * board, board, height), material=oak)
parts.append(back)
first = br.cube('Shelf Board', location=(0, -board / 2, -height / 2 + board / 2),
                dimensions=(width - 2 * board, depth - board, board), material=oak)
boards = [first]
for level in range(1, 4):
    copy = first.copy()                                   # Linked: one mesh for every board.
    bpy.context.collection.objects.link(copy)
    copy.location.z += level * (height - board) / 3
    boards.append(copy)
for part in parts + boards:
    part.parent = frame                                   # Local coordinates of the frame.

bpy.context.view_layer.update()
# One compartment as its own oriented box, then a vase fitted inside it and seated on its board.
compartment = br.cube('Shelf Compartment Guide', location=(0, -board / 2, -height / 2 + board + (height - 4 * board) / 6),
                      dimensions=(width - 2 * board, depth - board, (height - 4 * board) / 3))
compartment.parent = frame
compartment.display_type = 'WIRE'
compartment.hide_render = True
vase = br.loft_profiles('Shelf Vase', [[(r * __import__('math').cos(a / 16 * 6.283185), r * __import__('math').sin(a / 16 * 6.283185), z)
                                        for a in range(16)] for r, z in ((.04, 0), (.07, .08), (.035, .2), (.045, .24))],
                        caps=True, smooth=True, material=clay, units='m')
bpy.context.view_layer.update()
br.fit_inside(vase, compartment, margin=.02, units='m')
br.place_on(vase, boards[0])
result = dict(boards=[b.name for b in boards], shared=len({b.data.name for b in boards}), vase=vase.name)
