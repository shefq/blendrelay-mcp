"""Prompt-size benchmark for the add-on's production prompt path.

Run inside a fresh background Blender (see run_benchmarks.py):
    blender --background --factory-startup --python-exit-code 1 \
        --python tools/benchmarks/blender_bench_prompts.py -- OUT.json DATA_DIR

For every case of the routing matrix it records:
- guide_expr_bytes: the guide's reference expression (workflow.instructions +
  organic_rules + rough_first_rule), measured only while those functions exist with
  their original meaning;
- instruction_bytes: everything the production path puts before "USER REQUEST";
- full_prompt_bytes: the complete outbound prompt file start_agent writes;
- the routed task mode and which guidance sections were present.

No agent is launched: subprocess.Popen is replaced by a stub that only accepts the
prompt on stdin, and the runtime connection is never opened.
"""
import io
import json
import sys
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'tests'))
import bpy  # noqa: E402
import bmesh  # noqa: E402
from blendrelay_blender import bridge_ui as ui, workflow as w  # noqa: E402
from blender_isolation import isolate  # noqa: E402

argv = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
OUT = Path(argv[0]) if argv else ROOT / '.test-output' / 'bench' / 'prompts.json'
DATA = Path(argv[1]) if len(argv) > 1 else ROOT / '.test-output' / 'bench' / 'prompt-data'
DATA.mkdir(parents=True, exist_ok=True)

ui.refresh_models_async = lambda: None
ui.sketch.register_overlay = lambda: None
ui.viewport_hud.register_hud = lambda: None
isolate()
ui.register()
ui.ensure_connected = lambda context=None: False  # Never reach any runtime.
ui.STATE['connection'] = None
ui.STATE['instance'] = 'bench-instance-0000000000000000'  # Fixed length in every prompt.


class FakeProcess:
    def __init__(self, args, **kwargs):
        self.args = args
        self.stdin = io.StringIO()
        self.stdout = io.StringIO('')
        self.returncode = None
        self.pid = 0

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = 0
        return 0

    def kill(self):
        self.returncode = -9

    terminate = kill


ui.subprocess = types.SimpleNamespace(Popen=FakeProcess, PIPE=-1, DEVNULL=-3, STDOUT=-2,
                                      TimeoutExpired=Exception, run=None)
ui.run_agent_reader = lambda *args, **kwargs: None

README_LAMP = ('Create a studio product shot of a sculptural desk lamp. Give it a deep teal enamel\n'
               'shade, brushed brass hinges, an ivory ceramic base and a warm diffuser. Stage it on a\n'
               'charcoal plinth with soft lighting and a three-quarter camera. Keep the parts separately\n'
               'editable in Blender.')

# (key, prompt, setup, workflow override)
CASES = [
    ('desk_lamp', 'Build a desk lamp', 'empty', 'AUTO'),
    ('readme_lamp', README_LAMP, 'empty', 'AUTO'),
    ('sports_car', 'Create a sports car with studio lighting', 'empty', 'AUTO'),
    ('chair_taller', 'Make the selected chair 15% taller', 'chair', 'AUTO'),
    ('bevel_edges', 'Add a bevel to the selected edges', 'edit_edges', 'AUTO'),
    ('inspect', 'Inspect the scene', 'default', 'AUTO'),
    ('tree_recolor', 'Recolor the selected tree', 'tree', 'AUTO'),
    ('fox_animate', 'Animate the selected fox', 'fox', 'AUTO'),
    ('fox_rock', 'Create a cute fox sitting on a mossy rock.', 'empty', 'AUTO'),
    ('oak_trees', 'Add three oak trees behind the house', 'house', 'AUTO'),
    ('rig_character', 'Rig this selected character', 'fox', 'AUTO'),
    ('cloth_sim', 'Add cloth simulation', 'default', 'AUTO'),
    ('default_cube_create', 'Make a wooden stool', 'default', 'AUTO'),
    ('override_edit', 'Create a forest with a lake', 'empty', 'EDIT'),
    ('override_build', 'Recolor the selected tree', 'tree', 'BUILD'),
]
GUIDE_SELECTED = {'tree_recolor'}  # The guide's baseline uses selected=True only for the tree.
MARKERS = {
    'organic_header': 'ORGANIC FORMS',
    'bodies': 'br.blob(', 'details': 'br.eyes(', 'vegetation': 'br.tree(', 'forest': 'br.forest(',
    'terrain': 'br.terrain(', 'lake': 'lake=(', 'rigging': 'br.rig(', 'rough_first': 'ROUGH VERSION FIRST',
    'mode_aware': 'MODE-AWARE WORKFLOW',
}


def setup(kind):
    bpy.ops.wm.read_factory_settings(use_empty=kind != 'default')
    scene = bpy.context.scene
    scene.blendrelay_runtime_dir = str(DATA)
    scene.blendrelay_agent_backend = 'CLAUDE'
    scene.blendrelay_claude_path = sys.executable  # Any existing file; never launched.
    scene.blendrelay_continue_conversation = False
    if kind == 'default':
        return
    if kind == 'empty':
        return
    if kind == 'chair':
        bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, .5))
        bpy.context.object.name = 'Chair'
    elif kind == 'tree':
        bpy.ops.mesh.primitive_cone_add(location=(0, 0, 1))
        bpy.context.object.name = 'Tree'
    elif kind == 'fox':
        bpy.ops.mesh.primitive_uv_sphere_add(location=(0, 0, .5))
        bpy.context.object.name = 'Fox'
    elif kind == 'house':
        bpy.ops.mesh.primitive_cube_add(size=4, location=(0, 0, 2))
        bpy.context.object.name = 'House'
        bpy.ops.object.select_all(action='DESELECT')
    elif kind == 'edit_edges':
        bpy.ops.mesh.primitive_cube_add()
        bpy.context.object.name = 'Block'
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_mode(type='EDGE')
        bpy.ops.mesh.select_all(action='DESELECT')
        bm = bmesh.from_edit_mesh(bpy.context.object.data)
        bm.edges.ensure_lookup_table()
        for edge in bm.edges[:4]:
            edge.select_set(True)
        bmesh.update_edit_mesh(bpy.context.object.data)


def guide_expression(prompt, selected):
    """The guide's reference measurement, while the original functions exist."""
    try:
        mode = w.choose('AUTO', prompt, selected)
        parts = (w.instructions(mode, 'a' * 32, None, True, selected, autonomous=True),
                 w.organic_rules(prompt), w.rough_first_rule(mode))
        return len(''.join(parts).encode('utf-8')), mode
    except Exception as error:  # A later API may differ; the production numbers still apply.
        return None, f'unavailable: {error}'


def run_case(key, prompt, kind, override):
    setup(kind)
    scene = bpy.context.scene
    scene.blendrelay_task_mode = override
    ui.STATE.update(agent_process=None, codex_process=None, active_agent_run_id=None, stopping_run=None)
    started = time.perf_counter()
    ui.start_agent(bpy.context, prompt_override=prompt)
    elapsed = (time.perf_counter() - started) * 1000
    prompt_files = sorted((DATA / 'workspaces').rglob('*.prompt.txt'), key=lambda p: p.stat().st_mtime_ns)
    text = prompt_files[-1].read_text(encoding='utf-8')
    for path in prompt_files:
        path.unlink()
    head = text.split('\nUSER REQUEST:\n', 1)[0]
    task_line = next((line for line in head.splitlines() if line.startswith('Task category=')), '')
    guide_bytes, guide_mode = guide_expression(prompt, key in GUIDE_SELECTED)
    if bpy.context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    ui.STATE.update(agent_process=None, codex_process=None, active_agent_run_id=None)
    return dict(key=key, prompt=prompt, setup=kind, override=override,
                task_line=task_line, guide_mode=guide_mode, guide_expr_bytes=guide_bytes,
                instruction_bytes=len(head.encode('utf-8')), full_prompt_bytes=len(text.encode('utf-8')),
                start_agent_ms=round(elapsed, 2),
                sections={name: marker in head for name, marker in MARKERS.items()})


results = [run_case(*case) for case in CASES]
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(dict(blender=bpy.app.version_string, cases=results), indent=2), encoding='utf-8')
for row in results:
    print(f"[bench-prompts] {row['key']:<20} {row['task_line']:<70} instr={row['instruction_bytes']:>6} "
          f"full={row['full_prompt_bytes']:>6} guide={row['guide_expr_bytes']}", flush=True)
ui.unregister()
print('BENCH_PROMPTS_PASSED', flush=True)
