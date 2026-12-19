# Efficient scene editing

The Workflow setting offers **Auto** and explicit workflows (Focused Change, Full
Creation, Animation, Rigging, Shading, Nodes, Simulation, Rendering, Data). An
explicit choice always wins over the prompt's wording as the category; the guidance
still follows what the request asks, so "Create a forest with a lake" on Focused Change
keeps the tree and terrain recipes and "Recolor the selected tree" on Full Creation gets
the material helpers.

Auto describes each turn once (`workflow.task`): the requested action is found
before any subject word, so "Create a lamp ... with soft lighting and a camera" is a
creation with lighting and camera as secondary requirements, "Make the selected
chair 15% taller" is an edit with a measurable target (z ×1.15), "Add a bevel" is an
edit and "Add three oak trees" a creation. "Inspect", "list" or a question with no
change asked for is read-only: no creation, repair or verification guidance, and an
answer without edits is complete. Blender mode and selection are context; a
selection that is only the untouched startup cube does not make a request an edit
unless the prompt refers to it. While that cube is visible and untouched, a creation is
told to keep clear of it (hide it or build beside it, never inside it). Requests without a verb fall back to the earlier
subject-word rules. The same description decides rough-first guidance, helper hints,
selection captures, whether an edit is expected and which check is asked for.
Both workflows allow corrections and arbitrary Python when required. There is no
hard four-call limit or automatic termination after the first edit.

## Context and verification

Edit Mode coordinates are rounded to six decimal places, expressed locally with
the object transform, and shared selected/adjacent vertices are deduplicated.
Truncated selections are explicitly marked. Fine-scale work can inspect the live
BMesh for full precision. Focused Object Mode tasks get one selection-framed view;
Build tasks retain three. Edit Mode captures the current viewport. Screenshots
default to 512 pixels on the longest edge; callers can request 128–1920 pixels.
Only explicitly attached references are included. Reference images that need
conversion are re-encoded without touching the scene's render output settings.

Guidance is task-specific. The organic catalog is split into sections (bodies,
natural colour, surface, posing, details, trees, forest, plants, rocks, ground,
outdoor light, checks); a request gets only those its task needs, so recolouring a
selected tree gets the material helpers and none of the creation recipes, and a fox
on a mossy rock gets bodies, details and rocks but no forest, lake or terrain.
`workflow.organic_rules(prompt)` still returns the whole catalog for other callers.
Creations of products, vehicles and buildings get short domain cues and the six
modeling helper signatures (about 1.2 KB); placing edits get `place_on` and
`fit_inside` only. The MCP tool list is unchanged.

The target region keeps `matrix_world`, the eight `world_corners`, units and
`meters_per_blender_unit` at six decimals, with counts and truncation flags for its
overlap candidates (10 shown) and selected objects (20 shown). A box left visible
without **Apply to Region** is sent as `applied: false` with a note not to modify it.

Verification defaults to Auto: mesh topology checks and visual checks when relevant
and the existing Auto-Verify toggle is enabled. Geometry suppresses final visual
checks; Geometry + Visual requests both. Verification instructions are agent
guidance; with visual checks off, the task-specific check and the recipe catalog ask
for no pictures either (data checks only), so the two never disagree. Structured mesh operations return geometry checks automatically. These
checks count degeneracy and boundaries; they do not prove alignment, watertightness
requirements, intersection freedom, or design quality.

Each turn asks for the check that fits its task in the same run: before/after
dimensions for a resize, the slot and shader values for a material, mesh_edit's
topology for Edit Mode work, sampled frames for animation, and for a creation one
look at the result, reusing a `look="around"` or camera image returned with a build
step. An Auto creation starts no second agent and adds no renders. The separate
visual repair pass still follows an explicit **Full Creation** with Auto-Verify; it
reuses a whole-scene picture the run took after its last edit job, whatever that
job's outcome (same frame, no `look_only`), instead of rendering three new views.

Every request that asks for a change expects an edit. A Python step counts as an edit
when its result shows a change: objects created or removed, or datablocks Blender
re-evaluated (`progress.changed`: pending updates are flushed before the step, and a
depsgraph handler attached only while the step runs collects every evaluation's
updates, including those a script triggers itself with `view_layer.update()`; the
checkpoint save after the step is not counted). A step with no detected change is counted as
unverified: it neither fails the run nor clears an earlier failed edit, and a run
that only has such steps finishes with "no scene change detected". Changes Blender
does not re-evaluate (custom properties, mesh coordinates without `mesh.update()`)
are therefore reported as unverified, not as missing.

`progress.checks` carries up to six helper postconditions (`status` passed, failed or
partial; measured values and tolerance) or `{'status': 'unverified', 'scope':
'arbitrary Python'}`. `progress.problems` reports only what the step created; a
floating part is labelled a candidate because it is found by sampling and a hanging
or flying part can be intended. Every tool result stays under 1,000,000 bytes as the
client receives it (the content list and `structuredContent`, which repeats the text,
measured together as the gateway writes them, with non-ASCII text escaped). The images
share what the text leaves; one over its share becomes a smaller JPEG preview, and if
the result is still too large the largest image becomes a file reference. Each changed
image is listed in `result.image_budget`; the files stay on disk at full size. Text is
never cut: a result whose text alone does not fit is written whole to `results/` in the
runtime data folder (the newest 50 are kept) and replaced by a summary (`oversized`,
size, top-level keys, a 2,000-character preview and the file's `path`).
`blendrelay_read_artifact` reads it back in pages of at most 300,000 bytes (pass
`offset=next_offset` for the next page); only JSON in that folder is readable as text.

## MCP jobs

Commands wait at the gateway for up to eight seconds by default (wait_seconds
accepts 0–30). This does not block Blender acknowledgement handling in the runtime.
Queued/running results can be polled; completed results do not need polling.
Responses omit submitted arguments, source code, and internal fingerprints.
The runtime keeps a queue per Blender instance in the order jobs were accepted, a
list of running jobs for busy checks and the creation times of finished receipts.
Polls, submissions and busy checks read no receipt except the one they act on;
reading a job's status never changes the dispatch order. Receipts stay durable JSON
files; startup reads each once and marks queued or running work interrupted, never
replayed. A queued job whose receipt cannot be read for a moment (a lock by a
scanner or backup) keeps its place: the poll sends nothing and the next one tries
again. After 20 such polls, or at once for a receipt that is no longer JSON, the job
is failed without running ("This operation was not run ...") and the queue goes on;
if even that write fails, it moves behind the other jobs. Finished receipts still
expire after 24 hours, at most 32 per submission.
Reading a job with another instance's ID is refused (`WRONG_INSTANCE`), and a
finished operation ID submitted again from another scene of the same Blender returns
`ID_CONFLICT` instead of the old result.
Repeated identical results on the same gateway connection are marked unchanged;
repeat_result=true explicitly retrieves the full result again. Interrupted jobs
must not be blindly resubmitted. Duplicate edits are not automatically suppressed
because repeating an edit can be intentional; callers should reuse operation IDs
for retry safety.

## Structured mesh actions

Use mesh_edit (or blendrelay_blender_job with action=mesh_edit) and arguments containing
operation: bevel, extrude, inset, bridge, move_normal, or assign_material.
distance is in **local mesh units**, not automatically metres, and segments is
1–64. Material assignment takes an existing material name. These actions operate
on live Edit Mode selections, check parameters before editing, and return before/
after geometry reports. Extrusion moves every new vertex along the summed normals of
the exact vertex it came from (carried through a temporary vertex layer that is
removed afterwards), so coincident vertices of faces facing apart move apart, in
linear time. Bridge currently requires two equal-sized closed boundary
loops in each target mesh. More general shapes can use execute. validate_selection
accepts names or defaults to selected mesh objects.

## Modeling helpers

`execute_blender_python` scripts can call these `br` helpers (module
`modeling.py`, loaded on first use). Coordinates are world space and lengths
Blender units; `units='m'`, `'cm'` or `'mm'` converts once with the scene's
meters-per-unit. Each helper checks its input before it changes or creates
anything, works in the current scene only, never deletes or renames existing data
(a taken name gets Blender's numeric suffix), and raises ValueError with the reason.
An object to move (`place_on`, `fit_inside`) or a collection to put new objects in
(the target, the active collection, or for `array_radial` the source's collections)
that is also linked into another scene is refused: changing it here would change that
scene too. So is an object to move whose child or deeper descendant is in another
scene, since that descendant follows its parent's transform (children in this scene
only move with their parent as usual). `loft_profiles` also refuses rings that touch or coincide, faces that fold
onto a line and caps on rings without area, and checks every made face has an area.

| Call | Result |
| --- | --- |
| `br.place_on(obj, support, gap=0)` | Moves `obj` along world Z only so its bottom rests `gap` above the mesh straight below its bottom center (one ray against the evaluated support). XY, rotation, scale and parent stay. A miss changes nothing. On uneven ground the contact is exact under that center only. Returns `obj`. |
| `br.fit_inside(obj, guide, margin=0)` | Centers `obj` in the guide's oriented box and scales it uniformly (aspect ratio kept) to touch the box inset by `margin` on its tightest axis; every corner is checked. Singular or sheared guides and impossible margins are refused; the guide is not changed. Returns `obj`. |
| `br.connect_between(name, start, end, radius, vertices=16, material=None, target=None, caps=True)` | A cylinder mesh from point to point, origin at the midpoint. Returns the object. |
| `br.pipe_along_curve(name, points, radius, resolution=12, bevel_resolution=4, smooth=True, material=None, target=None, caps=True)` | A curve with a round bevel through every point (Bezier with automatic handles, or a polyline with `smooth=False`); kept as a curve. Returns the object. |
| `br.loft_profiles(name, rings, closed=True, caps=False, flip=False, smooth=False, material=None, target=None)` | Quads through rings of equally many points; seam at point 0; open ends unless `caps=True`; faces point out when rings run counter-clockwise seen from the last ring. Returns the object. |
| `br.array_radial(source, count, center=(0, 0, 0), include_source=True, offset=0, rotate=True, target=None)` | `count` members 360/count degrees apart around world Z (never one at 360°); with `include_source` the source is the first and is not moved, otherwise `count` copies start `offset` degrees round. Copies share the mesh. Returns the members. |

Positional tolerance in the tests is 0.0001 Blender units for meter-scale
fixtures, scaled by the size for larger ones. Example scripts:
`tests/fixtures/lamp_example.py` and `tests/fixtures/shelf_example.py`. Script runs no
longer clear objects' selection locks, and each 3D view's overlay switches are put
back as they were before the job.

## Conversation and usage

Continue conversation is optional and defaults off. When enabled, IDs are saved
per BlendRelay workspace ID and backend under the runtime conversations directory.
Codex uses exec resume with the explicit ID; Antigravity uses --conversation;
OpenCode uses --session with its sessionID.
New Conversation clears the ID for that backend without deleting the old history.
Scene versions sharing the workspace ID share the conversation, with fresh scene
context supplied on every prompt. Copies made with Save As may also share that ID;
use New Conversation if the design has diverged. CLI resume failures are surfaced;
they do not silently start a replacement conversation.

Each run writes a .usage.json report beside its log. It separates provider input,
output, cache, and thinking fields and counts completed tool calls once. Stage
usage estimates are attributed to the preceding tool and are not exact billing.
Repeated requests generate a warning. Actual provider token savings require a
real task comparison; tests do not launch paid agent runs.

## Access boundaries

The focused prompt tells the agent not to search old logs, source, or unrelated
files. This is **not a filesystem sandbox**. CLI permissions govern separate shell
and file tools; unrestricted Blender Python can also access files. Existing CLI
permissions are unchanged. BlendRelay does not claim to enforce filesystem denial
or strict selected-only mutation for arbitrary scripts.

Only the repository is updated. Reload/restart the addon and MCP gateway/runtime
from the updated source when deploying. Existing installed addon copies are not
changed by this repository update.

Tests: python -m unittest discover -s tests -p "test_*.py" (with src on PYTHONPATH),
and for each Blender build, blender --background --factory-startup --python-exit-code 1
--python tests/blender_<case>.py for general, optimization, organic, editor_fixes,
scene_animation and ai_generation. Live GUI test (Windows; its own runtime and a hidden
Blender window): python tests/run_general_live.py, with BLENDRELAY_TEST_BLENDER naming
another blender.exe than 4.5. Benchmarks: python tools/benchmarks/run_benchmarks.py LABEL
(results under .test-output/bench/LABEL).
