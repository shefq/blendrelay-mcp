"""Task-aware quality profiles and compact prompt context for general Blender work."""
import re
from functools import lru_cache

RESOURCE_PROFILES = {
    "OBJECT_MATERIAL": dict(initial_calls=15, initial_edits=4, polls_per_job=10, max_calls=60, max_edits=16, verification_passes=1),
    "FULL_BUILD": dict(initial_calls=40, initial_edits=10, polls_per_job=20, max_calls=120, max_edits=30, verification_passes=2),
    "BUILD_ASSETS": dict(initial_calls=60, initial_edits=15, polls_per_job=30, max_calls=180, max_edits=45, verification_passes=2),
    "COMPLEX_SCENE": dict(initial_calls=100, initial_edits=25, polls_per_job=40, max_calls=250, max_edits=60, verification_passes=3),
}
RESOURCE_MODE_ITEMS = (
    ("OBJECT_MATERIAL", "Focused Task", "Localized modeling, data, shading, lighting, or modifier work"),
    ("FULL_BUILD", "Full Creation", "Complete objects, scenes, node systems, rigs, or animation work"),
    ("BUILD_ASSETS", "Creation + Assets", "Complete work with asset discovery, imports, and refinement"),
    ("COMPLEX_SCENE", "Complex Production", "Large, detailed, animated, simulated, or multi-stage work"),
)
QUALITY_ITEMS = (
    ("DRAFT", "Draft", "Fast functional result with one relevant check"),
    ("STANDARD", "Standard", "Complete usable result with appropriate detail"),
    ("HIGH", "High", "Polished result with targeted correction passes"),
    ("MAXIMUM", "Maximum", "Highest detail and repeated task-specific verification"),
)
PERMISSION_ITEMS = (("SAFE", "Safe", "Use individual Python and provider permission switches"),
                    ("AUTONOMOUS", "Autonomous", "Authorize unattended Blender editing and asset operations for this scene"))
QUALITY_SCALE = {"DRAFT": .6, "STANDARD": .85, "HIGH": 1.0, "MAXIMUM": 1.35}

CATEGORIES = {
    "ANIMATION": r"\b(animate|animation|keyframe|f-?curve|nla|timeline|motion|walk cycle|lip.?sync)\b",
    "RIGGING": r"\b(rig|armature|bone|skin|weight paint|constraint|ik|fk|pose)\b",
    "SIMULATION": r"\b(simulat|cloth|fluid|smoke|fire|rigid body|soft body|collision|particle|hair|cache)\b",
    "NODES": r"\b(geometry nodes?|shader nodes?|node group|procedural nodes?)\b",
    "COMPOSITING": r"\b(composit|video sequence|vse|color grade|tracking|masking)\b",
    "RENDERING": r"\b(render|lighting|camera|world|cycles|eevee|view layer|output settings?)\b",
    "SHADING": r"\b(material|shader|texture|uv|unwrap|lookdev)\b",
    "DATA": r"\b(rename|organize|collection|clean.?up|purge|link|append|export|import|convert|metadata)\b",
    "SCULPT": r"\b(sculpt|remesh|voxel|multires|retopolog)\b",
    "CREATE": r"\b(create|build|generate|model|make|add|entire|complete|whole scene|environment)\b",
}

def profile(mode, quality="HIGH"):
    result = dict(RESOURCE_PROFILES.get(mode, RESOURCE_PROFILES["FULL_BUILD"]))
    scale = QUALITY_SCALE.get(quality, 1.0)
    for key in ("initial_calls", "initial_edits"): result[key] = max(1, round(result[key] * scale))
    if quality == "DRAFT": result["verification_passes"] = 1
    if quality == "MAXIMUM": result["verification_passes"] += 1
    result.update(mode=mode, quality=quality, auto_extend=True)
    return result

def resource_limits(mode, quality="HIGH"):
    current = profile(mode, quality)
    return current["initial_calls"], current["initial_edits"], current["polls_per_job"]

def compact(value):
    if isinstance(value, float): return round(value, 6)
    if isinstance(value, list): return [compact(item) for item in value]
    if isinstance(value, dict):
        result = {key: compact(item) for key, item in value.items() if key not in {"world", "normal_world"}}
        if "vertices" in result and "adjacent_vertices" in result:
            indices = {item["index"] for item in result["vertices"] if isinstance(item, dict) and "index" in item}
            result["adjacent_vertices"] = [item for item in result["adjacent_vertices"] if item["index"] not in indices]
        return result
    return value

TASK_RULES = {
    "ANIMATION": "Inspect actions, F-curves, NLA, constraints and timing. Preserve existing motion unless the request changes it. Verify key frames and representative timeline frames.",
    "RIGGING": "Inspect armatures, hierarchy, constraints, vertex groups and deformation. Verify rest/pose state and representative poses.",
    "SIMULATION": "Inspect scene scale, dependencies, caches and frame range. Configure the requested simulation and verify representative frames without assuming a finished render is required.",
    "NODES": "Inspect relevant node trees, interfaces and evaluated output. Build readable named node groups and verify parameters plus evaluated geometry or shading.",
    "COMPOSITING": "Inspect compositor or sequencer data, inputs, frame range and output settings. Verify the actual processed result at representative frames.",
    "RENDERING": "Inspect cameras, lights, world, color management, engine and output settings. Change only the requested render pipeline and verify with appropriate renders.",
    "SHADING": "Inspect materials, node trees, UVs and image dependencies. Preserve geometry unless the request requires a geometry correction and verify representative surfaces.",
    "DATA": "Inspect datablocks, links, collections and naming before changing them. Verify structure and references; visual rendering is optional.",
    "SCULPT": "Inspect scale, topology, modifiers and sculpt state. Preserve useful detail and verify silhouette, topology and requested surface changes.",
    "EDIT": "Make the selected or local change precisely, inspect connected dependencies when needed, and use mode-appropriate verification.",
    "BUILD": "Create the complete requested Blender result in coherent stages and verify every requested component.",
    "CREATE": "Create the complete requested Blender result in coherent stages and verify every requested component.",
    "INSPECT": "Read the requested scene data and answer from it. This request does not ask for changes.",
}

# The user watches the run in Blender. Both parts cost a few words inside responses the
# agent sends anyway: no extra requests and no extra tool calls.
PROGRESS_RULE = (
    "The user follows your work live in Blender. Before each group of tool calls, write one short sentence "
    "in plain words saying what you will do next; do not restate the plan, name tools or IDs, or explain tool output. "
    "Give every tool call that accepts a `label` a short one that names the step for the user, such as "
    "\"Model the bottle body\"."
)

# The whole scene early, then detail. The build is the same work in another order, so it costs
# next to nothing; it lets the user stop or redirect before the detail is paid for.
ROUGH_FIRST_RULE = """
ROUGH VERSION FIRST:
In your first build step, place every main element of the request at about its final position and size, as simple shapes with plain colours, and label that step "Rough version". Then say in one short sentence that the rough version is ready and what you will refine next. After that, refine in place: add detail, materials and small parts to what stands, and rebuild an object only when its proportions are wrong. Do not finish one object completely before the others exist, and do not build the scene twice.
"""


def rough_first_rule(category, enabled=True):
    """Guidance to show the whole scene early, for a request that builds something new."""
    return ROUGH_FIRST_RULE if enabled and is_creation(category) else ''


# Living and natural subjects. An agent left to itself stacks spheres and cylinders for these,
# so a request that names one gets the recipes for continuous surfaces.
CREATURE = (r"\b(animals?|creatures?|characters?|person|people|humans?|wom[ae]n|girls?|boys?|child(ren)?|bab(y|ies)|mascots?|"
            r"monsters?|dragons?|dinosaurs?|dogs?|pupp(y|ies)|cats?|kittens?|fox(es)?|bears?|birds?|owls?|ducks?|penguins?|fish(es)?|"
            r"whales?|horses?|rabbits?|bunn(y|ies)|wol(f|ves)|deer|cows?|pigs?|sheep|lions?|tigers?|elephants?|monkeys?|frogs?|"
            r"snakes?|turtles?|mice|mouse|insects?|butterfl(y|ies)|bees?|octopus)\b")
TREES = r"\b(trees?|oaks?|pines?|palms?|birch(es)?|maples?|willows?|firs?|spruces?|forests?|woods|groves?|orchards?)\b"
FOREST = r"\b(forests?|woods|groves?|orchards?|woodland|jungles?)\b"
PLANTS = (r"\b(plants?|bush(es)?|shrubs?|hedges?|grass(y|es)?|lawns?|flowers?|lea(f|ves)|foliage|gardens?|meadows?|jungles?|"
          r"mushrooms?|vines?|ferns?|cactus|cacti)\b")
ROCKS = r"\b(rocks?|rocky|boulders?|stones?|pebbles?|cliffs?)\b"
TERRAIN = r"\b(mountains?|hills?|terrain|landscapes?|islands?|caves?|clouds?|lakes?|valleys?|canyons?)\b"
MOSS = r"\b(moss(y)?|lichen)\b"
ORGANIC = "|".join((CREATURE, TREES, PLANTS, MOSS, ROCKS, TERRAIN, r"\borganic\b"))

# The organic catalog in reusable sections. A request gets only the sections its task
# needs (see guidance()); organic_rules() still returns the whole catalog for existing callers.
ORGANIC_SECTIONS = {
    'recipes': """
ORGANIC FORMS:
The `br` recipes inside execute_blender_python are the fast path: one call does what takes hundreds of lines by hand, so use them for the base and spend your own modelling on what they do not cover. Positions are world space; each recipe returns its object and replaces an object of the same name, so a shape is corrected by calling it again with other numbers. New objects go into the active collection.
""",
    'bodies': """Bodies (a creature or character must not be left as separate stacked primitives: finish it as one continuous surface):
- br.blob(name, balls, resolution=110, smooth=10, material=None): one smooth body from overlapping volumes, for heads, torsos, muzzles, cheeks, paws and toes. balls = [(x, y, z, r) or (x, y, z, rx, ry, rz) or with three more numbers for rotation in degrees]. Use a few dozen balls, not rows of hundreds: limbs, tails and necks are br.skin_body chains.
- br.skin_body(name, chains, mirror=False, subdivision=2, material=None): tubes whose thickness changes along their length and that join smoothly, for limbs, tails, necks, ears, horns and fingers. chains = {'spine': [(x, y, z, radius), ...], 'leg': [...]}; chains that share a point are joined there; mirror=True copies everything across X.
- br.fuse(objects, name, resolution=120, smooth=8, material=None): joins overlapping parts (blobs, skin bodies, ordinary primitives) into one seamless surface and removes the parts. Parts must overlap. Raise smooth for softer joins and resolution for finer detail.
- Work limits: blob and fuse refuse resolution over 256, smooth over 50 or more than 1000 balls, and quads more than 4000 faces or a body over 80,000 faces, with an error saying what to lower. Pass high_detail=True only when the user asked for high detail or a high-poly result; otherwise lower the numbers.
""",
    'materials': """Natural colour:
- br.natural_material(name, color, kind='skin', variation=.3, top=None, top_amount=.5): a material whose colour drifts in patches and whose surface has fine relief, in place of one flat colour. kind is 'fur', 'skin', 'scales', 'bark', 'leaf', 'moss', 'grass', 'rock', 'soil', 'sand', 'snow' or 'wood'. top=(r, g, b) lays a second colour on whatever faces upward: moss on a rock, snow on a branch.
- br.paint(obj, material, center=None, radius=None, facing=None, sharpness=.5): colours a region of a fine surface with a clean edge instead of extra geometry: a belly, a muzzle, socks, a tail tip, inner ears.
- br.tint(obj, color, center=None, radius=None, facing=None, soft=.5, amount=1): blends a colour in with a soft edge, where br.paint makes a clean one: a dark back fading into a pale belly (facing=(0, 0, 1)), blush, dusty feet, a lighter muzzle, moss up a trunk. Call it as often as you like.
""",
    'surface': """Working a surface (on a fused body or any fine mesh):
- br.sculpt(obj, kind='inflate', center=None, radius=None, strength=.3, direction=None, mirror=False): reshapes part of a surface like a soft brush, fading from center to radius. 'inflate' swells (negative strength hollows: eye sockets, dimples, a navel), 'push' moves along direction (a brow ridge, a snout pulled forward), 'smooth' evens out, 'flatten' presses flat, 'pinch' sharpens a ridge or crease. mirror=True does both sides. Use it for cheeks, brows, muscles, knuckles and folds instead of adding more balls.
- br.quads(obj, faces=4000): rebuilds a dense body as a light mesh of even four-sided faces. It is slow (Quadriflow): skip it by default, since paint, tint, sculpt, details and renders work on the fused body; use it, before paint, tint and details, only when the body will be rigged, exported or must be light. Returns False when Blender cannot do it. br.unwrap(obj): gives a mesh a UV map for image textures.
""",
    'rigging': """Posing and animation:
- br.rig(name, body, bones, mirror=False): a skeleton weighted to the body so that it can be posed and animated. bones = {'spine': [(x, y, z), ...], 'arm': [...]}; a chain that starts on a joint of another grows from it; bones are named 'spine 1', 'arm 2.L'. Pose with rig.pose.bones[name].rotation_euler after setting rotation_mode='XYZ'. Use it when the request asks for a pose change or animation of a fused body. Rig last: eyes, mouth, claws and other details already attached to the body then follow the nearest bone by themselves, and a chain that starts on no joint hangs from the nearest bone.
""",
    'details': """Details on a body (call them after the fuse; each takes rough world points and moves them onto the surface, and follows the body):
- br.eyes(name, body, place, radius=.05, look=(0, -1, 0), mirror=True, iris=(.3, .16, .05, 1), pupil=.5, sink=.42): glossy eyes with iris, pupil and highlight; place is one eye, mirror adds the other across X. They sit a little over half out of the head; raise sink towards .5 for flatter eyes.
- br.mouth(name, body, left, right, smile=.35, thickness=.012): a mouth line between two corner points. br.line_on(name, body, points, thickness=.012, material=None): any thin line laid on the surface through points: brows, belly bands, stripes, wrinkles, seams.
- br.spikes(name, body, places, length=.1, radius=.03, lean=(0, 0, 0), flat=1.0, material=None): claws, toenails, teeth, horns, spines; a place may carry a scale (x, y, z, scale) so they shrink along a tail; flat=.35 thins them into back plates.
- br.surface_at(obj, origin, direction): the (point, normal) where a ray meets a surface, or the nearest surface point when it misses, to seat your own parts (nose, nostrils, ears, buttons).
""",
    'trees': """Trees:
- br.tree(name, location, height=5, trunk_radius=None, levels=4, branching=3, spread=42, gnarl=.35, crown_start=.3, crown_width=None, leaves='leaves', leaf_size=None, density=1, seed=0, bark=None, foliage=None, detail='medium', hollow=False, kind='broadleaf'): a flared trunk with roots, tapering boughs and clumps of leaves; kind='pine' grows a conifer (pine, fir, spruce) with tiers of drooping boughs, shaped by height, crown_start and crown_width (.3 slim, .5 broad). detail='high' for one tree seen close, 'low' for trees further away; leaves='canopy' gives soft rounded masses, None a bare tree; gnarl .6 is ancient and crooked; crown_width is the width of the crown against the height (1.3 for a broad old oak, .5 for a poplar); hollow=True adds a dark hollow in the trunk. Vary seed per tree.
""",
    'forest': """- br.forest(name, surface, count=40, height=(6, 11), variants=4, spacing=None, clear=(), seed=0, bark=None, foliage=None, kind='broadleaf'): many trees as light copies of a few grown ones; kind='pine' for a conifer forest. clear=[(x, y, radius)] keeps circles free for a clearing or a path. Use it for any group of more than about five trees, and br.tree for the few seen close.
""",
    'plants': """Plants:
- br.bush(name, location, radius=.6, height=None, seed=0, material=None).
- br.grass(name, surface, height=.25, density=30, seed=0, material=None), and br.scatter(name, surface, sources, count=200, scale=(.7, 1.3), seed=0, align=True, spacing=None, clear=()) for copies of any objects (flowers, pebbles, mushrooms, bushes); spacing is the least distance between copies and clear=[(x, y, radius)] keeps circles empty. Both make instances: the object's own mesh is empty and its size reads as zero, while the copies show in the viewport and in renders.
""",
    'rocks': """Rocks:
- br.rock(name, location, size=1, seed=0, material=None, roughness=.35, faceted=False, layers=0): size may be (x, y, z); layers=4 stacks beds with ledges.
""",
    'terrain': """Ground:
- br.terrain(name, size=20, relief=.4, hill=0, hill_radius=None, seed=0, material=None, round=True): a round patch of rolling ground (round=False for a square), with one hill in the middle when hill is its height. peaks=[(x, y, height, radius)] raises rocky mountains with ridges, bare rock and snow caps (snow=.6 is the share of the height where snow starts, None for none), and lake=(x, y, radius) sinks a basin with still water, the child '<name> Water'; grass, scatter and forest keep off the water and the steep rock by themselves. For a mountain scene use one large terrain (size 100 or more, round=False) with the peaks at the back, and do not build the mountains or the lake by hand. br.height_at(obj, x, y) gives the ground height to stand things on.
""",
    'outdoor': """- br.daylight(elevation=45, rotation=135, strength=4, warmth=.3, sky=1, haze=0): sun, matching sky and optional mist (haze 0 to 1) for any outdoor scene. Never put a volume on the world: it renders black.
""",
    'checks': """Checks:
- br.check(objects=None, ground=0, budget=400000): measures what a picture hides and returns {'faces', 'drawn', 'objects', 'problems'}: parts that float free of everything, the weight of the scene, pieces and holes per object. Run it once before you finish, put its result in `result`, and fix what 'problems' lists.
- Seeing your work: pass look="around" to execute_blender_python to get six views around the subject (front, front right, back right, back, left, above) in one picture with the result of that same step, look="camera" for a quick render through the scene camera with lights, sky and mist, or look="viewport"; look_only=[names] shows those objects alone. This replaces a separate capture_viewport call, which takes the same choices as view= and only=. Look around a creature once after the fuse and once after the details: faults hide on the far side.
- After a step that creates objects, the result's progress.problems lists what floats or is too heavy without your asking, and progress.mesh lists mesh faults (open edges, inside-out shells, zero-area faces, unmerged vertices) of the objects the step made or changed; fix those before going on.
""",
    'staging': """Heavy organic work runs in stages, each its own short execute_blender_python call, so Blender stays responsive between them: 1) block the volumes, 2) one fuse (and br.quads only if the body is to be rigged or exported), 3) sculpt and paint, 4) details; for scenes, one terrain, one forest or one dense scatter per call. Never chain several heavy recipes in one script. After each call read progress.problems and progress.mesh and fix them before the next stage; a slow stage is split, not retried larger.
""",
    'creature_workflow': """For a creature or character: settle the proportions and the pose first; block every body part, toes and fingers included, so that neighbours overlap; fuse them into one surface; paint the colour regions. Then do a detail pass, which is what makes it look finished: eyes with br.eyes, a mouth, nostrils, claws or teeth, and the marks of its kind (belly bands, back plates, spots, inner ears, whiskers). Look at it from the front and from the side, and correct proportions by rebuilding with other numbers. The fused body is one ordinary mesh that can be rigged and edited later.
""",
    'nature_workflow': """The plant, rock and ground recipes are a starting point: give them your own materials, vary sizes and seeds, and add what makes the scene particular (a fallen log, roots, flowers, a path). Model something yourself where that gives a better result, and keep ordinary modelling for hard, manufactured parts.
""",
}
# The comprehensive catalog, every section once, for callers that want all of it.
ORGANIC_RULES = ''.join(ORGANIC_SECTIONS.values())


def organic_rules(prompt):
    """The whole organic catalog when the request names a living or natural subject.

    Kept for existing callers. The add-on's prompt uses guidance(task(...)), which sends
    only the sections the task needs.
    """
    return ORGANIC_RULES if re.search(ORGANIC, prompt or '', re.I) else ''


# ── Intent-first task description ────────────────────────────────────────────
# One small, pure description per turn: the requested action is found before any
# subject word, so "a lamp ... with soft lighting and a camera" is a creation with
# lighting as a secondary requirement, not a rendering task.

EXPLICIT_MODES = {'EDIT', 'BUILD', 'ANIMATION', 'RIGGING', 'SHADING', 'NODES', 'SIMULATION', 'RENDERING', 'DATA'}
_POLITE = re.compile(r"^\s*(?:(?:please|pls|kindly|now|ok(?:ay)?|hey|also|then|and|so|next|first)\b[\s,]*"
                     r"|(?:can|could|would|will)\s+you\s+(?:please\s+)?|i\s+(?:want|need|would\s+like)\s+(?:you\s+)?(?:to\s+)?"
                     r"|i'?d\s+like\s+(?:you\s+)?(?:to\s+)?|let'?s\s+|go\s+ahead\s+and\s+|help\s+me\s+|try\s+to\s+)+", re.I)
# The first verb of a clause decides the action. Values: the action it names.
VERBS = {
    **dict.fromkeys(('create', 'build', 'generate', 'model', 'design', 'construct', 'craft', 'produce', 'assemble',
                     'populate', 'scatter', 'grow', 'spawn', 'draw', 'block', 'blockout'), 'create'),
    **dict.fromkeys(('sculpt', 'remesh', 'retopologize', 'retopologise'), 'sculpt'),
    **dict.fromkeys(('resize', 'scale', 'rescale', 'move', 'rotate', 'align', 'bevel', 'chamfer', 'extrude', 'inset',
                     'subdivide', 'smooth', 'fix', 'repair', 'adjust', 'change', 'modify', 'tweak', 'edit', 'delete',
                     'remove', 'replace', 'duplicate', 'copy', 'mirror', 'flip', 'center', 'centre', 'position',
                     'place', 'put', 'stretch', 'shrink', 'enlarge', 'thicken', 'taper', 'cut', 'split', 'merge',
                     'join', 'separate', 'bridge', 'raise', 'lower', 'lengthen', 'shorten', 'widen', 'narrow',
                     'straighten', 'bend', 'twist', 'offset', 'snap', 'attach', 'parent', 'unparent', 'hide', 'unhide',
                     'apply', 'refine', 'improve', 'simplify', 'decimate', 'triangulate', 'weld', 'fill', 'clean',
                     'tidy', 'shift', 'nudge', 'swap', 'turn', 'stack', 'arrange', 'distribute', 'array', 'fit',
                     'reshape', 'update', 'set', 'correct', 'polish', 'rebuild', 'redo'), 'edit'),
    **dict.fromkeys(('recolor', 'recolour', 'color', 'colour', 'paint', 'texture', 'retexture', 'shade', 'tint',
                     'dye', 'unwrap'), 'material'),
    **dict.fromkeys(('animate', 'keyframe', 'reanimate'), 'animate'),
    **dict.fromkeys(('rig', 'reskin', 'skin'), 'rig'),
    **dict.fromkeys(('simulate', 'bake'), 'simulate'),
    **dict.fromkeys(('render', 'light', 'relight', 'frame'), 'render'),
    **dict.fromkeys(('composite', 'grade'), 'composite'),
    **dict.fromkeys(('rename', 'organize', 'organise', 'export', 'import', 'link', 'append', 'purge', 'convert',
                     'sort', 'group', 'collect', 'save', 'pack', 'unpack'), 'data'),
    **dict.fromkeys(('inspect', 'list', 'describe', 'tell', 'report', 'count', 'measure', 'explain', 'analyze',
                     'analyse', 'summarize', 'summarise', 'identify', 'compare', 'review', 'audit', 'examine',
                     'query', 'get', 'read', 'look'), 'inspect'),
}
# Words that are verbs only at the start of a clause: as nouns they would misroute
# "a lamp with a warm light" or "the model of a car".
_CLAUSE_ONLY = {'model', 'light', 'frame', 'paint', 'color', 'colour', 'texture', 'shade', 'block', 'draw', 'link',
                'group', 'set', 'turn', 'cut', 'copy', 'fit', 'array', 'stack', 'fill', 'skin', 'look', 'get', 'read',
                'list', 'count', 'grade', 'bridge', 'save', 'bake', 'scale', 'center', 'centre', 'position', 'place',
                'put', 'sort', 'mirror', 'flip', 'shift', 'update', 'review', 'report', 'clean', 'apply', 'twist',
                'bend', 'smooth', 'join', 'split', 'tint', 'dye', 'rig', 'pack', 'frame', 'grow', 'move'}
_QUESTION = re.compile(r"^\s*(what|which|where|why|how|who|whose|when|is|are|was|were|does|do|did|has|have|"
                       r"show\s+me|tell\s+me|give\s+me\s+(?:a\s+)?(?:list|summary|report|count))\b", re.I)
# A change asked for anywhere makes a request more than an inspection: "Inspect the scene and fix the
# floating parts", or a repair pass that starts "VISUAL AUDIT & REPAIR".
_ASKS_CHANGE = re.compile(r"\b(make|add|create|build|generate|change|fix|repair|correct|modify|move|remove|delete|replace|"
                          r"recolou?r|animate|rig|edit|adjust|improve|polish|apply|rebuild|redo)\b", re.I)
_REFERS_TO_SELECTION = re.compile(r"\b(selected|selection|this|these|that|those|it|its|them|current|existing)\b", re.I)
_SPECIAL_OBJECTS = (
    ('SIMULATION', r"\b(simulations?|cloth|fluids?|smoke|fire|rigid ?bod(y|ies)|soft ?bod(y|ies)|particles?|particle system|"
                   r"hair|physics|collisions?|caches?)\b"),
    ('RIGGING', r"\b(rigs?|armatures?|bones?|skeletons?|weights?|weight paint(ing)?|ik|fk|constraints?|skinning)\b"),
    ('ANIMATION', r"\b(animations?|keyframes?|walk ?cycles?|motion|turntable|lip.?sync|f-?curves?|nla|actions?)\b"),
    ('NODES', r"\b(geometry nodes?|node groups?|shader nodes?|node trees?|procedural nodes?)\b"),
    ('COMPOSITING', r"\b(compositing|compositor|color grade|colour grade|video sequence|vse)\b"),
    ('SHADING', r"\b(materials?|shaders?|textures?|uvs?|uv map|colou?rs?|finish|albedo|roughness|metallic|paint ?job)\b"),
    ('RENDERING', r"\b(lighting|lights?|cameras?|render(ing)? settings?|renders?|world|hdri|sky|exposure|"
                  r"cycles|eevee|output settings?)\b"),
    ('EDIT', r"\b(bevels?|chamfers?|modifiers?|subdivisions?|subsurf|loop ?cuts?|edge ?loops?|thickness|solidify|seams?|"
             r"creases?|smooth shading|vertex groups?|shape keys?|holes?|handles?)\b"),
)
_COLOUR_WORDS = (r"\b(red|green|blue|yellow|orange|purple|violet|pink|black|white|gr[ae]y|brown|teal|cyan|magenta|"
                 r"gold(en)?|silver|navy|beige|ivory|turquoise|maroon|crimson|lime|mint|glossy|matte|shiny|transparent|"
                 r"metallic|emissive|darker|lighter|brighter)\b")
_ACTION_CATEGORY = {'create': 'CREATE', 'edit': 'EDIT', 'material': 'SHADING', 'animate': 'ANIMATION', 'rig': 'RIGGING',
                    'simulate': 'SIMULATION', 'render': 'RENDERING', 'composite': 'COMPOSITING', 'data': 'DATA',
                    'sculpt': 'SCULPT', 'inspect': 'INSPECT'}
# Where a noun phrase after the verb ends: its object is what decides "add a bevel" vs "add three trees".
_OBJECT_END = re.compile(r"[.;:!?\n]|\b(with|on|onto|in|into|inside|at|behind|beside|next|near|under|over|above|below|"
                         r"to|for|from|by|using|that|which|so|and|then|while|around|across|along|between)\b", re.I)
_CREATE_DETERMINER = re.compile(r"^\s*(a|an|some|one|two|three|four|five|six|seven|eight|nine|ten|a few|several|many|"
                                r"\d+|new|another|more|extra)\b", re.I)
_MEASURE = re.compile(r"(\d+(?:\.\d+)?)\s*(%|percent|times|x)\s*(taller|shorter|higher|lower|wider|narrower|longer|"
                      r"deeper|shallower|bigger|larger|smaller|thicker|thinner)", re.I)
_MEASURE_AXIS = {'taller': ('z', 1), 'higher': ('z', 1), 'shorter': ('z', -1), 'lower': ('z', -1), 'wider': ('x', 1),
                 'narrower': ('x', -1), 'longer': ('y', 1), 'deeper': ('y', 1), 'shallower': ('y', -1),
                 'thicker': ('xy', 1), 'thinner': ('xy', -1), 'bigger': ('xyz', 1), 'larger': ('xyz', 1),
                 'smaller': ('xyz', -1)}
DOMAINS = (
    ('vehicle', r"\b(cars?|trucks?|bus(es)?|bikes?|bicycles?|motorcycles?|motorbikes?|scooters?|vehicles?|planes?|"
                r"aircraft|airplanes?|aeroplanes?|jets?|helicopters?|drones?|boats?|ships?|yachts?|trains?|tanks?|"
                r"spaceships?|spacecraft|rockets?|vans?|tractors?|karts?|wagons?|carts?|wheelbarrows?|skateboards?|"
                r"strollers?|submarines?|forklifts?|excavators?)\b"),
    ('building', r"\b(houses?|buildings?|towers?|castles?|rooms?|interiors?|apartments?|offices?|villas?|cabins?|"
                 r"churche?s?|bridges?|walls?|windows?|doors?|facades?|façades?|roofs?|kitchens?|bathrooms?|"
                 r"architecture|skyscrapers?|temples?|barns?|sheds?|garages?|streets?|city|cities|shelf|shelves|"
                 r"shelving|bookcases?|staircases?|stairs|porch(es)?|balcon(y|ies)|fences?|gates?)\b"),
    ('product', r"\b(lamps?|chairs?|tables?|desks?|stools?|sofas?|couch(es)?|bottles?|cups?|mugs?|vases?|phones?|"
                r"watch(es)?|headphones?|speakers?|furniture|cabinets?|products?|appliances?|kettles?|toasters?|"
                r"benches?|beds?|clocks?|guitars?|robots?|toys?|gadgets?|devices?|controllers?|keyboards?|monitors?|"
                r"laptops?|bags?|shoes?|sneakers?|jewel(le)?ry|rings?|pens?|knives|knife|tools?|helmets?|"
                r"weapons?|swords?|props?|containers?|crates?|barrels?|plinths?|pedestals?|vessels?|bowls?|"
                r"plates?|teapots?|faucets?|lanterns?|chandeliers?|fans?|dressers?|wardrobes?|drawers?|"
                r"umbrellas?|backpacks?|microphones?|radios?|televisions?|tvs?|computers?|printers?|consoles?|"
                r"trophies|trophy|mailbox(es)?|machines?|gears?|hammers?|easels?|pianos?|drums?)\b"),
    ('character', CREATURE),
    ('trees', TREES),
    ('plants', PLANTS),
    ('rocks', ROCKS),
    ('terrain', TERRAIN),
)
_SECONDARY = (
    ('materials', r"\b(materials?|shaders?|textures?|colou?rs?|enamel|brass|metal(lic)?|wood(en)?|glass|ceramic|"
                  r"fabric|leather|plastic|chrome|marble|concrete|gloss(y)?|matte)\b"),
    ('lighting', r"\b(lighting|lights?|lit|sunlight|daylight|studio|glow(ing)?|emissive|diffuser)\b"),
    ('camera', r"\b(cameras?|shot|framing|composition|close-?up|three-quarter|angle)\b"),
    ('animation', r"\b(animat\w*|keyframes?|motion|walk cycle|turntable|loop(ing)?)\b"),
    ('separate_parts', r"\b(separate(ly)?\s+(editable|parts|objects|meshes)|editable\s+(parts|components)|named\s+parts)\b"),
)
_CHECK = {'INSPECT': 'values', 'EDIT': 'transform', 'SHADING': 'material', 'ANIMATION': 'motion', 'RIGGING': 'motion',
          'SIMULATION': 'motion', 'RENDERING': 'visual', 'COMPOSITING': 'visual', 'NODES': 'structure',
          'DATA': 'structure', 'SCULPT': 'topology', 'CREATE': 'visual', 'BUILD': 'visual'}


def _clauses(prompt):
    """The prompt's sentences, each without a polite lead-in ("please", "can you", "I want you to")."""
    for clause in re.split(r"(?:[.;!?\n]+\s*|\s+(?:and then|then)\s+)", prompt or ''):
        clause = _POLITE.sub('', clause).strip(' ,')
        if clause:
            yield clause


def _primary_verb(prompt):
    """(action, verb, rest of the clause after the verb) for the request's first verb, or (None, None, '')."""
    clauses = list(_clauses(prompt))
    # A clause-leading verb wins: "Create ... with soft lighting" never becomes a lighting task.
    for clause in clauses:
        words = re.findall(r"[a-z][a-z'-]*", clause.lower())
        if words and (words[0] in VERBS or words[0] in ('make', 'add', 'give', 'show')):
            return _verb_action(words[0], clause), words[0], clause[clause.lower().index(words[0]) + len(words[0]):]
    # Otherwise the first verb inside a clause, skipping words that are usually nouns there.
    for clause in clauses:
        for match in re.finditer(r"[a-z][a-z'-]*", clause.lower()):
            word = match.group(0)
            if (word in VERBS and word not in _CLAUSE_ONLY) or word in ('make', 'add'):
                return _verb_action(word, clause[match.start():]), word, clause[match.end():]
    return None, None, ''


def _verb_action(verb, clause):
    rest = clause.lower().split(verb, 1)[-1]
    if verb == 'make':
        # "make a stool" builds; "make the chair taller" / "make it blue" changes what exists.
        return 'create' if _CREATE_DETERMINER.match(rest) else 'edit'
    if verb == 'add':
        return 'add'
    if verb == 'give':
        return 'edit'  # "give it a teal shade" changes what exists.
    if verb == 'show':
        return 'inspect' if re.match(r"\s*(me|us|what|which|how|where)\b", rest) else 'edit'
    return VERBS[verb]


def _object_phrase(rest):
    """The noun phrase right after the verb: up to the first preposition or clause end."""
    match = _OBJECT_END.search(rest)
    return rest[:match.start()] if match else rest


@lru_cache(maxsize=1)
def _routing_patterns():
    """Compile once on first use. Never cache user prompts or scene data."""
    return {group: tuple((name, re.compile(pattern, re.I)) for name, pattern in pairs)
            for group, pairs in (('objects', _SPECIAL_OBJECTS), ('domains', DOMAINS),
                                 ('secondary', _SECONDARY), ('categories', CATEGORIES.items()))}


def _special(text):
    for category, pattern in _routing_patterns()['objects']:
        if pattern.search(text):
            return category
    return None


_DEFINITE = {'the', 'this', 'that', 'these', 'those', 'selected', 'existing', 'my', 'our', 'its', 'their', 'his', 'her'}


def _mentions(text):
    """{domain: named as something new}: a mention after "the", "this" or "selected" is existing context."""
    found = {}
    for name, pattern in _routing_patterns()['domains']:
        for match in pattern.finditer(text):
            before = re.findall(r"[a-z']+", text[max(0, match.start() - 40):match.start()].lower())[-3:]
            new = not any(word in _DEFINITE for word in before)
            found[name] = found.get(name, False) or new
    return found


def _measurable(prompt):
    match = _MEASURE.search(prompt or '')
    if not match:
        return None
    amount, unit, word = float(match.group(1)), match.group(2).lower(), match.group(3).lower()
    axis, sign = _MEASURE_AXIS[word]
    if unit in ('%', 'percent'):
        factor = 1 + sign * amount / 100
    else:
        factor = amount if sign > 0 else (1 / amount if amount else 1)
    return dict(property='dimensions', axes=axis, factor=round(factor, 6), source=match.group(0))


def task(prompt, requested='AUTO', selected=False, blender_mode='OBJECT', default_cube_only=False, region=False):
    """Describe one turn: primary action, subjects, secondary requirements, scope, expected change and check.

    `requested` is the user's workflow setting: anything other than AUTO is kept as the
    category. Blender mode and selection are context. A selection that is only the
    default startup cube, with a request that does not refer to it, is not an edit target.
    """
    text = prompt or ''
    mentioned = _mentions(text)
    secondary = [name for name, pattern in _routing_patterns()['secondary'] if pattern.search(text)]
    refers = bool(_REFERS_TO_SELECTION.search(text))
    meaningful = bool(selected) and not (default_cube_only and not refers)
    action, verb, rest = _primary_verb(text)
    if action is None and _QUESTION.match(text) and not _ASKS_CHANGE.search(text):
        action = 'inspect'
    elif action == 'inspect' and _ASKS_CHANGE.search(text):
        change = _ASKS_CHANGE.search(text)  # "Inspect the scene and fix the floating parts" changes it.
        verb = change.group(1).lower()
        rest = text[change.end(1):]
        action = _verb_action(verb, text[change.start():])
    if action == 'add':
        special = _special(_object_phrase(rest))
        action = {'SIMULATION': 'simulate', 'RIGGING': 'rig', 'ANIMATION': 'animate', 'NODES': 'nodes',
                  'COMPOSITING': 'composite', 'SHADING': 'material', 'RENDERING': 'render',
                  'EDIT': 'edit'}.get(special, 'create')
        category = {'nodes': 'NODES'}.get(action) or _ACTION_CATEGORY[action]
    elif action in ('create', 'edit'):
        phrase = _object_phrase(rest)
        special = _special(phrase)
        if special == 'EDIT':
            special = None if action == 'create' else 'EDIT'
        if action == 'edit' and special in (None, 'EDIT') and re.search(_COLOUR_WORDS, phrase, re.I):
            special = 'SHADING'  # "make it blue" changes a colour, not a shape.
        category = special or _ACTION_CATEGORY[action]
        if special:
            action = {'SIMULATION': 'simulate', 'RIGGING': 'rig', 'ANIMATION': 'animate', 'NODES': 'nodes',
                      'COMPOSITING': 'composite', 'SHADING': 'material', 'RENDERING': 'render'}.get(special, action)
    elif action:
        category = _ACTION_CATEGORY[action]
    else:
        # No verb to go by: the conservative subject-word fallback of earlier releases.
        category = next((name for name, pattern in _routing_patterns()['categories'] if pattern.search(text)), None)
        if category is None:
            category = 'EDIT' if (blender_mode != 'OBJECT' or meaningful) else 'CREATE'
        action = {v: k for k, v in _ACTION_CATEGORY.items()}.get(category, 'edit')
    if category == 'CREATE' and blender_mode != 'OBJECT' and action != 'create':
        category = 'EDIT'
    explicit = requested not in (None, '', 'AUTO')
    if explicit:
        category = requested
    read_only = category == 'INSPECT'
    measurable = None if read_only else _measurable(text)
    if measurable and category == 'CREATE' and meaningful:
        category, action = 'EDIT', 'edit'  # "the selected chair, 15% taller" changes what exists.
    scope = ('region' if region else 'edit_mode' if blender_mode != 'OBJECT' else
             'selection' if meaningful and (refers or not is_creation(category)) else 'scene')
    check = 'values' if read_only else _CHECK.get(category, 'structure')
    if category == 'EDIT' and blender_mode == 'EDIT_MESH':
        check = 'topology'
    primary_secondary = {'SHADING': 'materials', 'RENDERING': 'lighting', 'ANIMATION': 'animation'}.get(category)
    # A creation is about what it makes: "three oak trees behind the house" makes trees; the house is context.
    # An explicit workflow keeps its category, but what the request makes or changes stays its subject.
    makes = is_creation(category) and (verb is None or action == 'create')
    subjects = [name for name, new in mentioned.items() if new or not makes]
    context_subjects = [name for name in mentioned if name not in subjects]
    return dict(category=category, action=action, verb=verb, subjects=subjects, context_subjects=context_subjects,
                secondary=[item for item in secondary if item != primary_secondary],
                scope=scope, expects_change=not read_only, read_only=read_only, explicit=explicit,
                measurable=measurable, check=check, selection_is_target=meaningful)


def choose(requested, prompt, selected=False, blender_mode="OBJECT"):
    """The task category alone; see task() for the full description."""
    return task(prompt, requested, selected, blender_mode)['category']


def is_creation(category):
    return category in {"BUILD", "CREATE"}


def organic_sections(description, prompt=''):
    """Names of the organic catalog sections a task needs, in catalog order."""
    category, subjects, text = description['category'], set(description['subjects']), prompt or ''
    wanted = set()
    creature = 'character' in subjects
    nature = subjects & {'trees', 'plants', 'rocks', 'terrain'}
    mossy = bool(re.search(MOSS, text, re.I))
    if description['read_only']:
        return []
    # The request's own action decides when an explicit workflow names another one: "Create a
    # forest" on Focused Change still builds trees, "Recolor the tree" on Full Creation is a material.
    action = description.get('action') if description.get('verb') else None  # A verb, not a fallback guess.
    builds = action == 'create' or category == 'SCULPT' or (
        is_creation(category) and action not in ('material', 'animate', 'rig', 'edit'))
    if builds:
        if creature:
            wanted |= {'bodies', 'materials', 'surface', 'details', 'checks', 'creature_workflow'}
            if re.search(r"\b(pose[ds]?|posing|rig(ged)?|animat\w*|walk(ing)?|run(ning)?|jump(ing)?|wav(e|ing))\b", text, re.I):
                wanted.add('rigging')
        if 'trees' in subjects:
            wanted |= {'trees', 'materials', 'checks', 'nature_workflow'}
            count = re.search(r"\b(\d+|six|seven|eight|nine|ten|dozen|many|lots|rows?)\b", text, re.I)
            if re.search(FOREST, text, re.I) or count and not re.fullmatch(r"[1-5]", count.group(1)):
                wanted.add('forest')
        if 'plants' in subjects:
            wanted |= {'plants', 'materials', 'checks', 'nature_workflow'}
        if 'rocks' in subjects or mossy:
            wanted |= {'rocks' if 'rocks' in subjects else 'materials', 'materials', 'checks', 'nature_workflow'}
        if 'terrain' in subjects:
            wanted |= {'terrain', 'materials', 'checks', 'nature_workflow'}
            if re.search(FOREST, text, re.I):
                wanted.add('forest')
        if subjects & {'trees', 'plants', 'terrain'} or (
                (creature or nature) and re.search(r"\b(outdoors?|sunlight|daylight|sun|sky)\b", text, re.I)):
            wanted.add('outdoor')
        if creature or subjects & {'trees', 'plants', 'terrain'}:
            wanted.add('staging')  # Fusing, remeshing and growing are the heavy steps: one per call.
    elif category in ('ANIMATION', 'RIGGING') or action in ('animate', 'rig'):
        if creature:
            wanted.add('rigging')
    elif category == 'SHADING' or action == 'material':
        if creature or nature or mossy:
            wanted.add('materials')
    elif category == 'EDIT' or action == 'edit':
        if creature:
            wanted |= {'surface'}
    if wanted and builds:
        wanted.add('recipes')  # How recipes build and replace objects: only for work that builds.
    return [name for name in ORGANIC_SECTIONS if name in wanted]


DOMAIN_CUES = {
    'product': ("PRODUCT: settle the silhouette and real-world proportions in meters first; give shells and panels real "
                "thickness, leave clearances at moving parts, and make attachment points (hinges, joints, stems, cables) "
                "meet their parts exactly. Keep each part a separate named object with its own material."),
    'vehicle': ("VEHICLE: match silhouette and proportions (wheelbase, track, ride height) at real size; panels need "
                "thickness and wheels clearance in their arches; make wheels, glass, body and trim separate named parts."),
    'building': ("BUILDING: work from overall dimensions in meters (a storey about 3 m, doors about 2.1 m high); build a "
                 "repeated module (window, bay, shelf, column) once and repeat it as linked copies; cut openings with "
                 "real wall thickness."),
    'character': ("CHARACTER: keep one continuous silhouette and give joints (shoulders, elbows, hips, knees, neck) "
                  "enough geometry to deform."),
    'nature': "VEGETATION: grow a few seeded variants and repeat them as instances with varied seed, scale and rotation.",
}
# The construction helpers of modeling.py, by name: sent only to tasks that can use them.
MODELING_HELPERS = {
    'loft_profiles': "- br.loft_profiles(name, rings, closed=True, caps=False, flip=False, smooth=False, material=None): quads through rings of equally many points (shades, housings, vases, bodies of revolution); faces point out when each ring runs counter-clockwise seen from the last ring.",
    'connect_between': "- br.connect_between(name, start, end, radius, vertices=16, material=None): a cylinder from point to point (struts, legs, rods, axles).",
    'pipe_along_curve': "- br.pipe_along_curve(name, points, radius, smooth=True, material=None): a round tube through the points that stays an editable curve (cables, rails, hoses).",
    'array_radial': "- br.array_radial(source, count, center=(0, 0, 0), include_source=True, offset=0, rotate=True): linked copies evenly around world Z (spokes, petals, chair legs); returns every member.",
    'place_on': "- br.place_on(obj, support, gap=0): moves obj along world Z only, until its bottom center rests on the mesh below.",
    'fit_inside': "- br.fit_inside(obj, guide, margin=0): centers obj in the guide's oriented box and scales it uniformly to fit inside.",
}
MODELING_INTRO = ("Modeling helpers in execute_blender_python (world space, Blender units; units='m' converts meters with "
                  "the scene scale; invalid input raises ValueError before anything changes):\n")
_PLACING = re.compile(r"\b(place|put|sit|sits|seat|rest|stand|align|center|centre|fit|inside|onto|on top of)\b", re.I)
# Spatial constraint helpers: named only when the request explicitly asks for that kind of layout.
SPATIAL_HELPERS = {
    'align': "- br.align(obj, target, axes='XYZ', anchor='CENTER', target_anchor='CENTER', offset=(0, 0, 0)): moves obj so its world bounds MIN/CENTER/MAX meets the target's (object or point) on the given axes only; offset adds clearance. Rest on top: axes='Z', anchor='MIN', target_anchor='MAX'.",
    'match_dimensions': "- br.match_dimensions(obj, target, axes='XYZ', uniform=False): scales obj (about its origin) so its world extents on the axes equal the target's; uniform=True for rotated objects or keeping proportions.",
    'distribute': "- br.distribute(objects, axis='X', gap=None): equal gaps between world bounds along one axis; gap=None keeps the outer two fixed, a number spaces from the first. Returns them in order.",
}
_SPATIAL = {
    'align': re.compile(r"\b(align(?:ed|ing|s)?|line (?:them |it |\w+ )?up|lined up|flush with)\b", re.I),
    'match_dimensions': re.compile(r"\b(match(?:es|ing)? (?:the |its |their )?(?:size|dimensions?|width|height|depth|length)"
                                   r"|same (?:size|width|height|depth|length|dimensions?) as)\b", re.I),
    'distribute': re.compile(r"\b(distribute[ds]?|distributing|evenly spaced|space (?:\w+ ){0,3}evenly|equal(?:ly)? "
                             r"(?:gaps?|spacing|spaced)|even (?:gaps?|spacing))\b", re.I),
}
# Assembly validation (validation.py): named only for explicit validation, repair or assembly requests.
VALIDATION_HELPERS = {
    'validate_model': "- br.validate_model(objects, dimensions={name:(x,y,z)}, gaps=[(lower,upper,'Z',0)], geometry=False): check approximate world bounds after assembly. Inspect issues. Use repair=True only for intended upper-part gap corrections, then verify.",
}
_VALIDATE = re.compile(r"\b(validat\w*|assembl\w*|floating parts?|interpenetrat\w*|penetrat\w*"
                       r"|(?:check|verify|fix) (?:the |all |any )?(?:gaps?|contacts?|fit))\b", re.I)
# Assembly helpers every made-object build can use. Creation prompts get them in one compact line;
# an explicit layout or validation request still gets the full line of the helper it names.
ASSEMBLY_HELPERS = ('align', 'match_dimensions', 'distribute', 'validate_model')
ASSEMBLY_LINE = ("- Assembly: br.align(obj, target, axes='Z', anchor='MIN', target_anchor='MAX') seats a part on another's "
                 "bounds (axes='X'/'Y' for side contacts, offset for clearance); br.match_dimensions(obj, target, axes='X') "
                 "makes repeated parts equal; br.distribute(objects, axis='X') spaces a row evenly; "
                 "br.validate_model(parts, dimensions={name: (x, y, z)}, gaps=[(lower, upper, 'Z', 0)]) checks the "
                 "standing assembly (repair=True only for intended upper-part gaps).")
HARD_SUBJECTS = {'product', 'vehicle', 'building'}
ORGANIC_SUBJECTS = {'character', 'trees', 'plants', 'rocks', 'terrain'}
COMPONENT_PLAN = ("COMPONENT PLAN: before the first build call, list the parts in your reasoning (no tool call) as "
                  "name | shape or helper | size in m | attaches to (part and side) | material, and name the objects "
                  "exactly as planned.")
PROGRESSIVE_BUILD = ("PROGRESSIVE CONSTRUCTION: build in short separate execute_blender_python calls of a few parts "
                     "each: 1) rough blocks of every part at final size and place; 2) seat and size them (br.align, "
                     "br.place_on, br.match_dimensions, br.distribute); 3) br.validate_model with the planned dimensions "
                     "and contact gaps, fixing its issues; 4) detail, bevels and materials one part group per call. After "
                     "each call read progress.checks, progress.problems and progress.mesh and fix them before the next "
                     "stage; split a failing step instead of rewriting everything.")
_COMPLEX = re.compile(r"\b(detailed|complex|intricate|realistic|high[- ]?detail|complete|fully|assembl\w*|mechanism|"
                      r"interior|scene|multiple|several|parts|components)\b", re.I)


def hard_surface_build(description):
    """Whether the task builds a made object (product, vehicle, building, or an object no domain names)."""
    if description['read_only'] or not is_creation(description['category']):
        return False
    subjects = set(description['subjects'])
    if subjects & HARD_SUBJECTS:
        return True
    return not subjects and description['scope'] != 'region'


def complex_build(description, prompt=''):
    """Whether a made-object build is large enough to plan in stages."""
    if not hard_surface_build(description):
        return False
    subjects = set(description['subjects'])
    return bool(subjects & {'vehicle', 'building'} or len(subjects) > 1 or len(description['secondary']) >= 2
                or _COMPLEX.search(prompt or '') or len(prompt or '') > 160)


def modeling_helpers(description, prompt=''):
    """The helper lines a task can use: construction and assembly sets for made objects and buildings, placement
    for placing edits, and a spatial helper on edits only when the request explicitly asks for that layout."""
    if description['read_only']:
        return []
    names = []
    category = description['category']
    if hard_surface_build(description):
        names = list(MODELING_HELPERS) + list(ASSEMBLY_HELPERS)
    elif category == 'EDIT' and (_PLACING.search(prompt or '') or description['scope'] == 'region'):
        names = ['place_on', 'fit_inside']
    elif is_creation(category) and description['scope'] == 'region':
        names = ['fit_inside', 'place_on']
    if category == 'EDIT' or is_creation(category):
        names += [name for name, pattern in _SPATIAL.items() if pattern.search(prompt or '')]
        if _VALIDATE.search(prompt or ''):
            names.append('validate_model')
    return list(dict.fromkeys(names))


CHECK_RULES = {
    'transform': ("CHECK: report the target's before and after dimensions or transform and the measured change; "
                  "objects outside the target keep theirs."),
    'material': ("CHECK: confirm the assigned material slot and the requested shader values on the target. Use an "
                 "image only if the request is about appearance you cannot read from values."),
    'topology': "CHECK: use mesh_edit's before/after topology for the selected elements; unrelated geometry stays as it was.",
    'motion': ("CHECK: sample the relevant transforms or hierarchy at a few requested frames, then restore the current "
               "frame. Do not bake unless asked."),
    'structure': "CHECK: read back the changed data and its references.",
    'visual': ("CHECK in this turn: before finishing, confirm every requested part exists with sensible dimensions and "
               "contacts, and look at it once (reuse a look=\"around\" or camera image returned with a build step; no "
               "separate capture needed). Report what you could not verify."),
}
# The same checks when the Verification setting turns visual checks off: data only, no captures.
CHECK_RULES_NO_IMAGES = {
    'material': "CHECK: confirm the assigned material slot and the requested shader values on the target.",
    'visual': ("CHECK in this turn: before finishing, confirm from scene data that every requested part exists with "
               "sensible dimensions and contacts (br.check lists floating parts where the build has them). Visual "
               "verification is off: take no captures. Report what you could not verify."),
}
SECONDARY_NAMES = {'materials': 'materials', 'lighting': 'lighting', 'camera': 'camera framing',
                   'animation': 'animation', 'separate_parts': 'separately editable parts'}


def guidance(description, prompt='', visual=True):
    """Task-specific guidance for the production prompt: brief, domain cues, organic sections and check.

    `visual` is the turn's verification setting (as passed to instructions()): without it the
    check and the catalog ask for no pictures, so both instruction sources agree.
    """
    if description['read_only']:
        return ''
    category = description['category']
    lines = []
    secondary = [SECONDARY_NAMES[item] for item in description['secondary']]
    brief = f"Routed task: {description['action'] or category.lower()}"
    if description['subjects']:
        brief += '; subject: ' + ', '.join(description['subjects'])
    if secondary:
        brief += '; secondary: ' + ', '.join(secondary) + ' (after the main result)'
    lines.append(brief + '.')
    if description['measurable']:
        m = description['measurable']
        lines.append(f"Measurable target: {m['source']} (x{m['factor']} along {m['axes']}) for the part the request names; "
                     "measure it before and after, and change what exists in place, no rebuild.")
    if is_creation(category):
        subjects = description['subjects']
        if 'character' in subjects:
            lines.append(DOMAIN_CUES['character'])
        for domain in ('product', 'vehicle', 'building'):
            if domain in subjects:
                lines.append(DOMAIN_CUES[domain])
        if set(subjects) & {'trees', 'plants'}:
            lines.append(DOMAIN_CUES['nature'])
        if hard_surface_build(description):
            lines.append(COMPONENT_PLAN)
            if complex_build(description, prompt):
                lines.append(PROGRESSIVE_BUILD)
    rules = CHECK_RULES if visual else {**CHECK_RULES, **CHECK_RULES_NO_IMAGES}
    lines.append(rules.get(description['check'], rules['structure']))
    text = '\nTASK FOCUS:\n' + '\n'.join(lines) + '\n'
    helpers = modeling_helpers(description, prompt)
    if helpers:
        assembly = is_creation(category) and all(name in helpers for name in ASSEMBLY_HELPERS)
        shown = [MODELING_HELPERS.get(name) or SPATIAL_HELPERS.get(name) or VALIDATION_HELPERS[name]
                 for name in helpers if not (assembly and name in ASSEMBLY_HELPERS)]
        text += MODELING_INTRO + '\n'.join(shown + ([ASSEMBLY_LINE] if assembly else [])) + '\n'
    sections = organic_sections(description, prompt)
    if sections and sections[0] != 'recipes':
        text += 'Helpers in execute_blender_python (`br`, world space):\n'
    catalog = ''.join(ORGANIC_SECTIONS[name] for name in sections)
    if not visual:
        catalog = _without_pictures(catalog)
    return text + catalog


def _without_pictures(text):
    """The catalog text without its advice to look at the result (for turns with visual checks off)."""
    kept = [line for line in text.split('\n') if not line.startswith('- Seeing your work:')]
    return ('\n'.join(kept)
            .replace(' Look around a creature once after the fuse and once after the details: faults hide on the far side.', '')
            .replace(' Look at it from the front and from the side, and correct proportions by rebuilding with other numbers.',
                     ' Check its proportions from its dimensions, and correct them by rebuilding with other numbers.'))


def bounded(items, limit):
    """(first `limit` items, total count, truncated) for a list sent in the prompt."""
    items = list(items or [])
    return items[:limit], len(items), len(items) > limit


def compact_region(region, applied=True, overlap_limit=10):
    """The target box for the prompt, keeping its orientation, corners and units.

    `applied` is False for a guide the user left visible without choosing Apply to Region:
    then the payload says it is not this request's target.
    """
    if not region:
        return None
    overlaps, total, truncated = bounded(region.get('overlapping_bounds'), overlap_limit)
    result = {key: region.get(key) for key in ('guide_object', 'center', 'dimensions', 'matrix_world', 'world_corners',
                                               'units', 'meters_per_blender_unit', 'axes')}
    result.update(applied=bool(applied),
                  overlapping_bounds=[{'name': item.get('name'), 'type': item.get('type')} for item in overlaps],
                  overlapping_count=total, overlapping_truncated=truncated)
    selected, count, cut = bounded(region.get('selected_objects'), 20)
    result.update(selected_objects=selected, selected_count=count, selected_truncated=cut)
    if not applied:
        result['note'] = ('A visible guide only: this request was not sent with Apply to Region. '
                          'Do not treat it as the target and never modify or delete it.')
    return result


def blender_rule(version=None):
    """What differs between the Blender versions BlendRelay supports, for the running one."""
    if version is None:
        try:
            import bpy
            version = tuple(bpy.app.version)
        except (ImportError, AttributeError):
            version = (5, 0, 0)
    if version >= (5, 0, 0):
        return ("This is Blender 5: actions are layered, so reach keyframes through action.layers[0].strips[0].channelbags "
                "(each has fcurves) instead of action.fcurves, or set values and call keyframe_insert; "
                "the render engine is 'BLENDER_EEVEE'; do not put a volume on the world.")
    return ("This is Blender 4: set values and call keyframe_insert to animate; the EEVEE render engine is "
            "'BLENDER_EEVEE_NEXT' (there is no 'BLENDER_EEVEE'); do not put a volume on the world.")


def instructions(mode, instance, edit_mode, visual, only_selected, max_mcp_calls=40,
                 max_edit_attempts=10, max_job_polls=20, resource_mode="FULL_BUILD",
                 quality="HIGH", verification_passes=2, autonomous=False):
    task_rule = TASK_RULES.get(mode, TASK_RULES["EDIT"])
    quality_rule = {"DRAFT": "Deliver a functional draft.", "STANDARD": "Deliver a complete usable result.",
                    "HIGH": "Deliver a polished result with appropriate detail.",
                    "MAXIMUM": "Pursue the strongest result with repeated task-specific refinement."}.get(quality, "")
    visual_rule = (f"Capture and inspect at least {verification_passes} useful view group(s) when images can prove the result. "
                   "Use structural checks for data, rigging, animation, nodes and settings; use representative frames for time-dependent work. "
                   "Apply corrections and repeat only the checks that matter." if visual else
                   "Use task-specific structural and scene-state checks because visual verification is disabled.")
    if mode == "INSPECT":
        # A read-only request: no creation, repair or verification work, and an answer without edits is complete.
        visual_rule = ("This request is read-only: inspect and report the requested values. Do not edit the scene, save "
                       "versions or capture images unless the request asks for them; an answer without edits is complete.")
    mode_rule = (f"The prompt began in Blender mode {edit_mode}. Preserve or restore that mode where possible and operate on its current selection using Blender's native data APIs."
                 if edit_mode else "Preserve useful viewport interaction and selection state.")
    permission = ("The user selected Autonomous generation and authorized Blender editing and asset operations for this scene."
                  if autonomous else "Respect the active scene permission switches.")
    return f"""Operate on the current Blender file through BlendRelay. instance_id={instance}.
Use only the MCP server named `blendrelay` for Blender operations. Do not use a different Blender server. If `blendrelay` is unavailable, report that registration problem immediately instead of inspecting local MCP wrapper files or trying another server.
Task category={mode}; workload={resource_mode}; output_quality={quality}.
Current scene state and the current user request supersede old conversation assumptions.

TASK STRATEGY:
{task_rule}
{quality_rule}
Before editing, derive a compact internal brief containing the requested result, scope, dependencies, constraints, exclusions and acceptance checks. Do not spend a tool call reporting it.
{PROGRESS_RULE}
{blender_rule()} Use typed inspection and edit tools when they fit. Use execute_blender_python freely for Blender capabilities that do not have a typed tool. Return compact structured results rather than source or datablock dumps.
{permission}

Use supplied selection, sketches, target regions and reference images directly. Do not repeatedly inspect unchanged or empty data. Do not search logs, wrapper files, add-on source or the run environment while working in Blender.
Read asset policy once when external assets are relevant. Continue with procedural or existing data when no suitable permitted asset exists.

The starting allowance is {max_mcp_calls} MCP calls and {max_edit_attempts} accepted edits. It expands automatically while operations succeed. Each operation may be checked up to {max_job_polls} times while queued or running. Never poll terminal work or resubmit uncertain work with a new ID. A rejected or transport-failed submission does not consume an edit.

{mode_rule}
{'Only the selected target and dependencies required to complete the request may change.' if only_selected else 'Organize new datablocks with clear names and preserve unrelated user content.'}

VERIFICATION:
{visual_rule}
Finish when the requested Blender state and relevant acceptance checks are complete. Do not add cameras, lights, materials, scenery or render settings unless the request or chosen workflow needs them. Report real limitations concisely.
"""
