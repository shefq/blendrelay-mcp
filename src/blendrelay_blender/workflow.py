"""Task-aware quality profiles and compact prompt context for general Blender work."""
import re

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

def choose(requested, prompt, selected=False, blender_mode="OBJECT"):
    if requested != "AUTO": return requested
    for category, pattern in CATEGORIES.items():
        if re.search(pattern, prompt, re.I): return category
    if blender_mode != "OBJECT" or selected: return "EDIT"
    return "CREATE"

def is_creation(category):
    return category in {"BUILD", "CREATE"}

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
ORGANIC = (r"\b(animals?|creatures?|characters?|person|people|humans?|wom[ae]n|girls?|boys?|child(ren)?|bab(y|ies)|mascots?|"
           r"monsters?|dragons?|dinosaurs?|dogs?|pupp(y|ies)|cats?|kittens?|fox(es)?|bears?|birds?|owls?|ducks?|penguins?|fish(es)?|"
           r"whales?|horses?|rabbits?|bunn(y|ies)|wol(f|ves)|deer|cows?|pigs?|sheep|lions?|tigers?|elephants?|monkeys?|frogs?|"
           r"snakes?|turtles?|mice|mouse|insects?|butterfl(y|ies)|bees?|octopus|"
           r"trees?|oaks?|pines?|palms?|forests?|woods|plants?|bush(es)?|shrubs?|grass(y|es)?|flowers?|lea(f|ves)|foliage|gardens?|"
           r"meadows?|jungles?|mushrooms?|vines?|moss(y)?|ferns?|cactus|cacti|"
           r"rocks?|rocky|boulders?|stones?|cliffs?|mountains?|hills?|terrain|landscapes?|islands?|caves?|clouds?|organic)\b")
ORGANIC_RULES = """
ORGANIC FORMS:
The body of a creature or character must not be left as separate stacked primitives: finish it as one continuous surface. The `br` recipes inside execute_blender_python are the fast path: one call does what takes hundreds of lines by hand, so use them for the base and spend your own modelling on what they do not cover. Positions are world space; each recipe returns its object and replaces an object of the same name, so a shape is corrected by calling it again with other numbers. New objects go into the active collection.
Bodies:
- br.blob(name, balls, resolution=110, smooth=10, material=None): one smooth body from overlapping volumes, for heads, torsos, muzzles, cheeks, paws and toes. balls = [(x, y, z, r) or (x, y, z, rx, ry, rz) or with three more numbers for rotation in degrees].
- br.skin_body(name, chains, mirror=False, subdivision=2, material=None): tubes whose thickness changes along their length and that join smoothly, for limbs, tails, necks, ears, horns and fingers. chains = {'spine': [(x, y, z, radius), ...], 'leg': [...]}; chains that share a point are joined there; mirror=True copies everything across X.
- br.fuse(objects, name, resolution=120, smooth=8, material=None): joins overlapping parts (blobs, skin bodies, ordinary primitives) into one seamless surface and removes the parts. Parts must overlap. Raise smooth for softer joins and resolution for finer detail.
- br.paint(obj, material, center=None, radius=None, facing=None, sharpness=.5): colours a region of a fine surface with a clean edge instead of extra geometry: a belly, a muzzle, socks, a tail tip, inner ears.
- br.natural_material(name, color, kind='skin', variation=.3, top=None, top_amount=.5): a material whose colour drifts in patches and whose surface has fine relief, in place of one flat colour. kind is 'fur', 'skin', 'scales', 'bark', 'leaf', 'moss', 'grass', 'rock', 'soil', 'sand', 'snow' or 'wood'. top=(r, g, b) lays a second colour on whatever faces upward: moss on a rock, snow on a branch.
Working a surface (on a fused body or any fine mesh):
- br.sculpt(obj, kind='inflate', center=None, radius=None, strength=.3, direction=None, mirror=False): reshapes part of a surface like a soft brush, fading from center to radius. 'inflate' swells (negative strength hollows: eye sockets, dimples, a navel), 'push' moves along direction (a brow ridge, a snout pulled forward), 'smooth' evens out, 'flatten' presses flat, 'pinch' sharpens a ridge or crease. mirror=True does both sides. Use it for cheeks, brows, muscles, knuckles and folds instead of adding more balls.
- br.tint(obj, color, center=None, radius=None, facing=None, soft=.5, amount=1): blends a colour in with a soft edge, where br.paint makes a clean one: a dark back fading into a pale belly (facing=(0, 0, 1)), blush, dusty feet, a lighter muzzle, moss up a trunk. Call it as often as you like.
- br.quads(obj, faces=4000): rebuilds a dense body as a light mesh of even four-sided faces; call it before paint, tint and details, when the body will be rigged, exported or must be light. Returns False when Blender cannot do it. br.unwrap(obj): gives a mesh a UV map for image textures.
- br.rig(name, body, bones, mirror=False): a skeleton weighted to the body so that it can be posed and animated. bones = {'spine': [(x, y, z), ...], 'arm': [...]}; a chain that starts on a joint of another grows from it; bones are named 'spine 1', 'arm 2.L'. Pose with rig.pose.bones[name].rotation_euler after setting rotation_mode='XYZ'. Use it when the request asks for a pose change or animation of a fused body. Rig last: eyes, mouth, claws and other details already attached to the body then follow the nearest bone by themselves, and a chain that starts on no joint hangs from the nearest bone.
Details on a body (call them after the fuse; each takes rough world points and moves them onto the surface, and follows the body):
- br.eyes(name, body, place, radius=.05, look=(0, -1, 0), mirror=True, iris=(.3, .16, .05, 1), pupil=.5, sink=.42): glossy eyes with iris, pupil and highlight; place is one eye, mirror adds the other across X. They sit a little over half out of the head; raise sink towards .5 for flatter eyes.
- br.mouth(name, body, left, right, smile=.35, thickness=.012): a mouth line between two corner points. br.line_on(name, body, points, thickness=.012, material=None): any thin line laid on the surface through points: brows, belly bands, stripes, wrinkles, seams.
- br.spikes(name, body, places, length=.1, radius=.03, lean=(0, 0, 0), flat=1.0, material=None): claws, toenails, teeth, horns, spines; a place may carry a scale (x, y, z, scale) so they shrink along a tail; flat=.35 thins them into back plates.
- br.surface_at(obj, origin, direction): the (point, normal) where a ray meets a surface, or the nearest surface point when it misses, to seat your own parts (nose, nostrils, ears, buttons).
Plants, rocks and ground:
- br.tree(name, location, height=5, trunk_radius=None, levels=4, branching=3, spread=42, gnarl=.35, crown_start=.3, crown_width=None, leaves='leaves', leaf_size=None, density=1, seed=0, bark=None, foliage=None, detail='medium', hollow=False, kind='broadleaf'): a flared trunk with roots, tapering boughs and clumps of leaves; kind='pine' grows a conifer (pine, fir, spruce) with tiers of drooping boughs, shaped by height, crown_start and crown_width (.3 slim, .5 broad). detail='high' for one tree seen close, 'low' for trees further away; leaves='canopy' gives soft rounded masses, None a bare tree; gnarl .6 is ancient and crooked; crown_width is the width of the crown against the height (1.3 for a broad old oak, .5 for a poplar); hollow=True adds a dark hollow in the trunk.
- br.forest(name, surface, count=40, height=(6, 11), variants=4, spacing=None, clear=(), seed=0, bark=None, foliage=None, kind='broadleaf'): many trees as light copies of a few grown ones; kind='pine' for a conifer forest. clear=[(x, y, radius)] keeps circles free for a clearing or a path. Use it for any group of more than about five trees, and br.tree for the few seen close.
- br.bush(name, location, radius=.6, height=None, seed=0, material=None). br.rock(name, location, size=1, seed=0, material=None, roughness=.35, faceted=False, layers=0): size may be (x, y, z); layers=4 stacks beds with ledges.
- br.terrain(name, size=20, relief=.4, hill=0, hill_radius=None, seed=0, material=None, round=True): a round patch of rolling ground (round=False for a square), with one hill in the middle when hill is its height. peaks=[(x, y, height, radius)] raises rocky mountains with ridges, bare rock and snow caps (snow=.6 is the share of the height where snow starts, None for none), and lake=(x, y, radius) sinks a basin with still water, the child '<name> Water'; grass, scatter and forest keep off the water and the steep rock by themselves. For a mountain scene use one large terrain (size 100 or more, round=False) with the peaks at the back, and do not build the mountains or the lake by hand. br.height_at(obj, x, y) gives the ground height to stand things on.
- br.grass(name, surface, height=.25, density=30, seed=0, material=None), and br.scatter(name, surface, sources, count=200, scale=(.7, 1.3), seed=0, align=True, spacing=None, clear=()) for copies of any objects (flowers, pebbles, mushrooms, bushes); spacing is the least distance between copies and clear=[(x, y, radius)] keeps circles empty. Both make instances: the object's own mesh is empty and its size reads as zero, while the copies show in the viewport and in renders.
Light and checks:
- br.daylight(elevation=45, rotation=135, strength=4, warmth=.3, sky=1, haze=0): sun, matching sky and optional mist (haze 0 to 1) for any outdoor scene. Never put a volume on the world: it renders black.
- br.check(objects=None, ground=0, budget=400000): measures what a picture hides and returns {'faces', 'drawn', 'objects', 'problems'}: parts that float free of everything, the weight of the scene, pieces and holes per object. Run it once before you finish, put its result in `result`, and fix what 'problems' lists.
- Seeing your work: pass look="around" to execute_blender_python to get six views around the subject (front, front right, back right, back, left, above) in one picture with the result of that same step, look="camera" for a quick render through the scene camera with lights, sky and mist, or look="viewport"; look_only=[names] shows those objects alone. This replaces a separate capture_viewport call, which takes the same choices as view= and only=. Look around a creature once after the fuse and once after the details: faults hide on the far side.
- After a step that creates objects, the result's progress.problems lists what floats or is too heavy without your asking; fix those before going on.
For a creature or character: settle the proportions and the pose first; block every body part, toes and fingers included, so that neighbours overlap; fuse them into one surface; paint the colour regions. Then do a detail pass, which is what makes it look finished: eyes with br.eyes, a mouth, nostrils, claws or teeth, and the marks of its kind (belly bands, back plates, spots, inner ears, whiskers). Look at it from the front and from the side, and correct proportions by rebuilding with other numbers. The fused body is one ordinary mesh that can be rigged and edited later.
The plant, rock and ground recipes are a starting point: give them your own materials, vary sizes and seeds, and add what makes the scene particular (a fallen log, roots, flowers, a path). Model something yourself where that gives a better result, and keep ordinary modelling for hard, manufactured parts.
"""


def organic_rules(prompt):
    """The recipes for natural shapes, when the request names a living or natural subject."""
    return ORGANIC_RULES if re.search(ORGANIC, prompt or '', re.I) else ''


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
