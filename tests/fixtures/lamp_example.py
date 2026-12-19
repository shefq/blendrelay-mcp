# Example agent script: an articulated desk lamp from separately editable parts.
# Run through general.execute (the execute_blender_python path); `br` and `bpy` are provided.
# Lofted shade, two struts between hinge points, a curved cable, distinct materials.
import math

teal = br.material('Lamp Teal Enamel', (.02, .32, .33, 1), roughness=.35)
brass = br.material('Lamp Brushed Brass', (.78, .6, .3, 1), metallic=1, roughness=.3)
ivory = br.material('Lamp Ivory Ceramic', (.92, .89, .8, 1), roughness=.45)
cable_black = br.material('Lamp Cable', (.02, .02, .02, 1), roughness=.6)
plinth_grey = br.material('Lamp Plinth Charcoal', (.08, .08, .09, 1), roughness=.7)


def ring(radius, z, samples=32, center=(0, 0)):
    return [(center[0] + radius * math.cos(2 * math.pi * i / samples),
             center[1] + radius * math.sin(2 * math.pi * i / samples), z) for i in range(samples)]


plinth = br.cube('Lamp Plinth', location=(0, 0, .05), dimensions=(.6, .6, .1), material=plinth_grey, bevel=.01)
# A closed, capped base housing; then seated exactly on the plinth.
base = br.loft_profiles('Lamp Base', [ring(.11, 0), ring(.12, .015), ring(.1, .045), ring(.06, .06)],
                        caps=True, smooth=True, material=ivory)
base.location.z += 1.0  # Start above; place_on drops it onto the plinth top.
br.place_on(base, plinth)

shoulder = (0, 0, .1 + .06)
elbow = (.12, 0, .48)
head = (.34, 0, .56)
lower_arm = br.connect_between('Lamp Lower Arm', shoulder, elbow, .009, material=brass)
upper_arm = br.connect_between('Lamp Upper Arm', elbow, head, .008, material=brass)
hinge = br.connect_between('Lamp Elbow Hinge', (elbow[0], -.02, elbow[2]), (elbow[0], .02, elbow[2]), .014, material=brass)

# An open, flared shade hanging from the head, opening downward.
shade = br.loft_profiles('Lamp Shade', [ring(.03, head[2] - .005, center=head[:2]),
                                         ring(.06, head[2] - .06, center=head[:2]),
                                         ring(.11, head[2] - .14, center=head[:2])],
                         flip=True, smooth=True, material=teal)
cable = br.pipe_along_curve('Lamp Cable', [(-.02, 0, .17), (-.12, .02, .14), (-.22, .08, .11), (-.3, .1, .1)],
                            .004, material=cable_black)
result = {name: obj.name for name, obj in dict(plinth=plinth, base=base, lower_arm=lower_arm, upper_arm=upper_arm,
                                               hinge=hinge, shade=shade, cable=cable).items()}
