"""Run: blender --background --factory-startup --python tests/blender_editor_fixes.py

A run belongs to the scene it started in; Undo and Restore Version; the chat header in a
narrow editor; captures:

1. A job queued for scene A is refused once scene B is open, and B is not changed.
2. Opening scene B stops a run started in scene A, and so does opening A's file again
   (File > Revert). A stopped run's last output never reaches the chat.
2b. Switching to another scene of the same file stops the run too, and a request the
   stopped run still sends is refused even when stamped with the scene now open.
2c. A copied scene gets its own identity, and the index tells scenes of one file apart.
2d. A run that finishes just as another scene opens starts no repair pass and makes no
   checkpoint there; in its own scene the checkpoint is made as before.
3. A turn still open when the scene changes is closed in the old scene's chat.
4. Undo saves the restored scene to the user's own file, so Ctrl+S goes on saving it; a
   file that cannot be written leaves a working copy, which the panel then points out.
4c. Restore Version opens a working copy and leaves the saved file as it is.
4d. In a file with several scenes, Undo keeps a working copy: saving the whole-file
   checkpoint would also undo work saved in the other scenes.
4f. Versions of one project saved with Save As share the scene's identity: opening the
   other version stops a run, and Undo never saves one version's checkpoint over the other.
   Save As during a run, and a restore the run asked for, keep the run going.
4g. A new task waits while a stopped one shuts down, and a stopped run's late request does
   not count toward the next run.
4h. Older files whose scenes share one identity keep it with the scene the data folder
   knows; a user's folder that happens to be named restored_scenes is not a working copy.
4i. Restore Version waits for a running task, as Undo does.
5. The header keeps every button reachable: the ones without room go into a More menu.
   A short chat still shows the setup step that needs doing, with its action.
6. A camera preview needs no 3D Viewport.
7. The six views ignore the scene's render region and stay within the size asked for,
   down to 128 px, and work without NumPy or with a broken copy of it, also in a Cycles scene.
8. The chat stays under its item limit without losing a turn; a second run in the same turn
   (the check after a build) never takes over the first run's tool rows; pasted pictures a
   saved chat still shows are kept.
"""
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bpy
from blendrelay_blender import agent_stream, ai_editor, bridge_ui as ui, chat_store, general
from blender_isolation import isolate

ui.refresh_models_async = lambda: None
ui.sketch.register_overlay = lambda: None
ui.viewport_hud.register_hud = lambda: None
isolate()
ui.register()

folder = Path(tempfile.mkdtemp(prefix='blendrelay-editor-fixes-'))
root = folder / 'data'
root.mkdir()
ui.STATE['root'] = str(root)


def new_scene(name, objects=()):
    """Save a fresh file `name` with the given primitive meshes; returns its path and identity."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.scene.blendrelay_runtime_dir = str(root)
    for kind in objects:
        getattr(bpy.ops.mesh, f'primitive_{kind}_add')()
    path = folder / name
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    # As after an agent's first turn: the identity is known by the file's path, not yet saved in it.
    general.workspace_root(root, bpy.context.scene)
    return path, bpy.context.scene['blendrelay_workspace_id']


def mesh_names():
    return sorted(obj.name for obj in bpy.data.objects if obj.type == 'MESH')


def open_file(path):
    bpy.ops.wm.open_mainfile(filepath=str(path))
    general.workspace_id(bpy.context.scene, root)  # As the add-on's next poll does.


# ── 1. A job for scene A, picked up while scene B is open ────────────────────
path_a, scene_a = new_scene('a.blend', ['cube'])
path_b, scene_b = new_scene('b.blend', ['uv_sphere'])
assert scene_a != scene_b
job = dict(operation_id='for-a', instance_id=ui.STATE['instance'], action='execute', workspace_id=scene_a,
           arguments={'code': 'import bpy\nbpy.ops.mesh.primitive_monkey_add()'})
assert ui.scene_changed_since(job), 'scene B is open: the job for A must be refused'
assert ui.scene_changed_since(dict(job, workspace_id=scene_b)) == ''
assert ui.scene_changed_since(dict(job, workspace_id=None)) == '', 'jobs from an older runtime still run'
ui.received({'result': {'command': dict(job, ack_id='ack-for-a')}})
ack = ui.STATE['ack']
assert ack['error'] and 'no longer open' in ack['error'] and ack['result'] == {'refused': True}, ack
assert ack['ack_id'] == 'ack-for-a', ack
assert mesh_names() == ['Sphere'], mesh_names()
ui.STATE['ack'] = None
print('[editor-fixes] 1. job for another scene refused:', ack['error'][:70], flush=True)

# ── 2. Opening another scene stops the run; Undo's copy of the same scene does not ──
def fake_run(scene_id, run_id):
    process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ui.STATE.update(agent_process=process, active_agent_run_id=run_id, agent_workspace_id=scene_id, agent_backend='CODEX',
                    agent_file=bpy.data.filepath)  # As start_agent records them.
    return process


open_file(path_a)
ai_editor.clear_activity()
ui.feed('make a monkey', 'user')
process = fake_run(scene_a, 'run-a')
# The same file again (File > Revert): the task's unsaved changes are gone, so it stops.
bpy.ops.wm.revert_mainfile()
assert ui.STATE['agent_process'] is None and 'run-a' in ui.STATE['stopped_runs'], 'Revert must stop the run'
assert 'opened again' in ui.STATE['status'], ui.STATE['status']
deadline = time.monotonic() + 10
while process.poll() is None and time.monotonic() < deadline:
    time.sleep(.1)
assert process.poll() is not None, 'the agent process was not stopped'
print('[editor-fixes] 2. reopening the same file (Revert) stopped the run', flush=True)
ui.STATE['stopping_run'] = None
process = fake_run(scene_a, 'run-a2')
open_file(path_b)
assert ui.STATE['agent_process'] is None and 'run-a2' in ui.STATE['stopped_runs']
deadline = time.monotonic() + 10
while process.poll() is None and time.monotonic() < deadline:
    time.sleep(.1)
assert process.poll() is not None, 'the agent process was not stopped'
footer = [item for item in ai_editor.activity() if item['kind'] == 'footer']
assert footer and footer[-1]['state'] == 'stopped', ai_editor.activity()
# Output the stopped run still prints is logged, not shown.
log = io.StringIO()
reader = agent_stream.Reader('Claude')
shown_before = len(ai_editor.activity())
ui.log_agent_stream('{"type":"assistant","message":{"content":[{"type":"text","text":"late reply"}]}}\n',
                    'Claude', log, reader, lambda: 'run-a2' not in ui.STATE['stopped_runs'])
assert len(ai_editor.activity()) == shown_before and 'late reply' in log.getvalue()
print('[editor-fixes] 2. run stopped when scene B opened; late output kept out of the chat', flush=True)

# ── 2b. Another scene of the same file ───────────────────────────────────────
open_file(path_b)
first = bpy.context.scene
second = bpy.data.scenes.new('Layout B')
window = bpy.context.window_manager.windows[0]
process = fake_run(general.workspace_id(first, root), 'run-b')
assert not ui.stop_run_if_scene_changed(), 'still the scene the run started in'
window.scene = second
assert bpy.context.scene == second
general.workspace_id(second, root)
assert ui.stop_run_if_scene_changed() and ui.STATE['agent_process'] is None and 'run-b' in ui.STATE['stopped_runs']
# While the stopped agent may still be shutting down, the runtime is told its run, not none.
assert ui.reported_run_id() == 'run-b' or process.poll() is not None
late = dict(operation_id='late', instance_id=ui.STATE['instance'], action='execute', agent_run_id='run-b',
            workspace_id=second['blendrelay_workspace_id'], arguments={'code': 'import bpy\nbpy.ops.mesh.primitive_monkey_add()'})
assert 'stopped' in ui.scene_changed_since(late), 'a stopped run\'s request must never run in the scene open now'
ui.received({'result': {'command': late}})
assert 'stopped' in ui.STATE['ack']['error'] and not any(o.name.startswith('Suzanne') for o in second.objects)
ui.STATE['ack'] = None
deadline = time.monotonic() + 10
while process.poll() is None and time.monotonic() < deadline:
    time.sleep(.1)
assert process.poll() is not None and ui.reported_run_id() is None
print('[editor-fixes] 2b. switching scenes in one file stopped the run; its late request refused', flush=True)

# ── 2c. A copied scene gets its own identity ─────────────────────────────────
window.scene = first
original_id = first['blendrelay_workspace_id']
bpy.ops.scene.new(type='FULL_COPY')
copy = bpy.context.scene
assert copy != first and copy.get('blendrelay_workspace_id') == original_id, 'Blender copies the identity'
assert general.separate_copied_scenes() == [copy]
assert first['blendrelay_workspace_id'] == original_id and copy['blendrelay_workspace_id'] != original_id
# Recovered from the index by file and scene, not by file alone.
for scene in (first, second, copy):
    general.workspace_root(root, scene)
known = {scene.name: scene.pop('blendrelay_workspace_id') for scene in (first, second, copy)}
assert all(general.known_workspace_id(scene, root) == known[scene.name] for scene in (first, second, copy))
assert len(set(known.values())) == 3
for scene in (first, second, copy):
    general.workspace_id(scene, root)
print('[editor-fixes] 2c. copied scene got its own identity; index keyed by file and scene', flush=True)

# ── 2d. A run that finishes as another scene opens ──────────────────────────
window.scene = first
first_id = general.workspace_id(first, root)


def finished_run(scene_id, verify):
    done = subprocess.Popen([sys.executable, '-c', 'pass'])
    done.wait()
    ui.STATE.update(agent_process=done, active_agent_run_id='run-d', agent_workspace_id=scene_id, agent_backend='CODEX',
                    agent_file=bpy.data.filepath,
                    agent_output=None, agent_log=None, agent_verify_after=verify, agent_successful_edits=1,
                    agent_job_errors=[], agent_expected_edit=False, agent_original_request='add a lamp')


window.scene = second
general.workspace_id(second, root)
versions_second = len(general.versions(str(root)))
repair_passes = []
real_start = ui.start_agent
ui.start_agent = lambda *args, **kwargs: repair_passes.append(kwargs)
try:
    finished_run(first_id, verify=True)
    ui.check_agent()
finally:
    ui.start_agent = real_start
assert not repair_passes, 'a repair pass started in the scene opened since'
assert ui.STATE['agent_process'] is None and 'another scene' in ui.STATE['status'], ui.STATE['status']
assert len(general.versions(str(root))) == versions_second, 'a checkpoint was made in the other scene'
window.scene = first
versions_first = len(general.versions(str(root)))
finished_run(first_id, verify=False)
ui.check_agent()
assert len(general.versions(str(root))) == versions_first + 1, 'in its own scene the run still saves its checkpoint'
print('[editor-fixes] 2d. finished run: nothing done in the other scene; checkpoint in its own', flush=True)

# ── 2e. The run's own file reopened after the agent exits, before its turn is finished ──
open_file(path_a)
ai_editor._sync_chat(bpy.context.scene)
ai_editor.clear_activity()
ui.feed('add a lamp', 'user')
ai_editor._sync_chat(bpy.context.scene)  # The chat becomes scene A's with its first message.
assert ai_editor.shown_chat() == scene_a


def finish(run_id, verify, revert, in_job=False):
    """Finish a run in a.blend, optionally reverting the file first; returns repair passes and new versions."""
    passes = []
    before = len(general.versions(str(root)))
    finished_run(scene_a, verify)
    ui.STATE['active_agent_run_id'] = run_id
    if revert:
        ui.STATE['in_job'] = in_job
        try:
            bpy.ops.wm.revert_mainfile()
        finally:
            ui.STATE['in_job'] = False
        general.workspace_id(bpy.context.scene, root)  # As the add-on's next poll does.
        ai_editor._sync_chat(bpy.context.scene)
    ui.start_agent = lambda *args, **kwargs: passes.append(kwargs)
    try:
        ui.check_agent()
    finally:
        ui.start_agent = real_start
    assert ui.STATE['agent_process'] is None and ui.STATE['reopened_run'] is None
    return passes, len(general.versions(str(root))) - before


def deliver(run_id, name):
    """A request queued for scene A, delivered now; returns the error it got ('' when it ran)."""
    job = dict(operation_id=f'queued-{name}', instance_id=ui.STATE['instance'], action='execute',
               workspace_id=scene_a, agent_run_id=run_id,
               arguments={'code': f'import bpy\nbpy.ops.mesh.primitive_cone_add()\nbpy.context.object.name = {name!r}'})
    ui.received({'result': {'command': job}})
    acks.append(ui.STATE['ack'])
    assert 'ack_id' not in acks[-1], 'older runtimes do not accept acknowledgement IDs'
    ui.STATE['ack'] = None
    return acks[-1]['error'] or ''


acks = []


note = 'changes it made since the file was last saved are gone'
for verify in (True, False):
    run_id = f'run-reverted-{verify}'
    notes = sum(note in item.get('text', '') for item in ai_editor.activity())
    passes, made = finish(run_id, verify, revert=True)
    assert not passes and made == 0, (verify, passes, made)
    assert 'opened again' in ui.STATE['status'], ui.STATE['status']
    assert sum(note in item.get('text', '') for item in ai_editor.activity()) == notes + 1, ai_editor.activity()[-3:]
    # The run's turn is finished; an edit it had queued arrives only now, and is refused.
    meshes = mesh_names()
    error = deliver(run_id, f'Late{verify}')
    assert 'opened again' in error and mesh_names() == meshes, (error, mesh_names())
    # Marked, so the runtime lets the ID be asked again: nothing was changed.
    assert acks[-1]['result'] == {'refused': True}, acks[-1]
    assert run_id not in ui.STATE['stopped_runs']
print('[editor-fixes] 2e. Revert as the agent exits: no repair pass, no checkpoint, a note in the chat, '
      'its queued edit refused', flush=True)
# A request without a run (another MCP client while no task runs) still runs.
assert deliver(None, 'Free') == '' and 'Free' in mesh_names(), mesh_names()
assert not (acks[-1]['result'] or {}).get('refused'), 'a job carried out is never marked refused'
# An ordinary finish still checks and saves, and a marker left by another run does not count.
ui.STATE['reopened_run'] = 'another-run'
passes, made = finish('run-plain-1', True, revert=False)
assert len(passes) == 1 and passes[0].get('verification_pass'), passes
shown_before = len(ai_editor.activity())
passes, made = finish('run-plain-2', False, revert=False)
assert made == 1 and not any(note in item.get('text', '') for item in ai_editor.activity()[shown_before:])
assert not {'run-plain-1', 'run-plain-2'} & ui.STATE['reopened_runs']
# A file the run's own request opened (a restore) is still the run's, and its requests still run.
passes, made = finish('run-restored', False, revert=True, in_job=True)
assert made == 1 and 'opened again' not in ui.STATE['status'], ui.STATE['status']
assert 'run-restored' not in ui.STATE['reopened_runs'] and deliver('run-restored', 'AfterRestore') == ''
assert 'AfterRestore' in mesh_names(), mesh_names()
print('[editor-fixes] 2e. an ordinary finish and a restore of the run\'s own still check and save', flush=True)

# ── 2f. An error while finishing a run never stops the bridge's timer ───────────
real_here, real_check = ui.run_is_here, ui.check_codex
def broken(*args):
    raise TypeError('this scene is linked and cannot be edited')
before = len(general.versions(str(root)))
finished_run(scene_a, verify=True)
passes = []
ui.run_is_here, ui.start_agent = broken, (lambda *args, **kwargs: passes.append(kwargs))
try:
    ui.check_agent()  # Not knowing the scene, it does nothing in it, and the run is still finished.
finally:
    ui.run_is_here, ui.start_agent = real_here, real_start
assert ui.STATE['agent_process'] is None and not passes and len(general.versions(str(root))) == before
ui.check_codex = broken
connection, ui.STATE['connection'], ui.STATE['last_poll'] = ui.STATE['connection'], None, time.monotonic()
try:
    assert ui.timer() == .05, 'the timer must keep running'
finally:
    ui.check_codex, ui.STATE['connection'] = real_check, connection
print('[editor-fixes] 2f. an error while finishing a run is reported; the timer goes on', flush=True)

# ── 3. A turn still open when the scene changes ends in its own chat ──────────
open_file(path_a)
ai_editor._sync_chat(bpy.context.scene)
ai_editor.clear_activity()
ui.feed('build a house', 'user')
ui.feed('Placing the walls', 'text')
ai_editor._sync_chat(bpy.context.scene)
open_file(path_b)
ai_editor._sync_chat(bpy.context.scene)
chat_a = chat_store.current(root.resolve() / 'workspaces' / scene_a / 'chats')
assert chat_a and chat_a['items'][-1]['kind'] == 'footer' and 'Interrupted' in chat_a['items'][-1]['text'], chat_a
assert not any(item.get('text') == 'Placing the walls' for item in ai_editor.activity()), 'A\'s turn shown in B'
print('[editor-fixes] 3. open turn closed in scene A\'s chat:', chat_a['items'][-1]['text'], flush=True)

# ── 4. Undo saves to the user's file; a file that cannot be written leaves a working copy ──
open_file(path_a)
before = general.checkpoint(str(root), 'Before AI: monkey')
bpy.ops.mesh.primitive_monkey_add()
bpy.ops.wm.save_mainfile()
assert mesh_names() == ['Cube', 'Suzanne']
outcome = general.restore(str(root), before['version_id'], save_to_original=True)
assert Path(bpy.data.filepath) == path_a.resolve(), bpy.data.filepath
assert outcome['saved_to'] and not outcome['working_copy'] and not general.is_working_copy()
assert mesh_names() == ['Cube'], mesh_names()
assert path_a.with_suffix('.blend1').is_file(), 'Blender keeps the version before as .blend1'
bpy.ops.mesh.primitive_cone_add()
bpy.ops.wm.save_mainfile()  # Ctrl+S
open_file(path_a)
assert mesh_names() == ['Cone', 'Cube'], 'Ctrl+S after Undo must save the user\'s own file'
print('[editor-fixes] 4a. Undo saved to', Path(outcome['saved_to']).name, flush=True)

before = general.checkpoint(str(root), 'Before AI: torus')
bpy.ops.mesh.primitive_torus_add()
bpy.ops.wm.save_mainfile()
os.chmod(path_a, stat.S_IREAD)
try:
    outcome = general.restore(str(root), before['version_id'], save_to_original=True)
finally:
    os.chmod(path_a, stat.S_IREAD | stat.S_IWRITE)
assert not outcome['saved_to'] and outcome['working_copy'] and general.is_working_copy(), outcome
assert Path(outcome['original']) == path_a.resolve()
assert general.working_copy_origin() == str(path_a.resolve()), 'the panel offers to replace this file'
print('[editor-fixes] 4b. read-only file: working copy,', outcome['message'][:60], flush=True)
saved_before = path_a.read_bytes()
outcome = general.restore(str(root), before['version_id'], save_to_original=True)
assert not outcome['saved_to'] and general.is_working_copy(), 'from a working copy, Undo opens another one'
assert path_a.read_bytes() == saved_before, 'only Replace may change the file a working copy came from'

# ── 4c. Restore Version opens a working copy; the saved file stays as it is ──
open_file(path_a)
assert general.restore_target(str(root), before['version_id']) == str(path_a.resolve()), 'Undo names this file'
saved_before = path_a.read_bytes()
bpy.ops.mesh.primitive_ico_sphere_add()
assert 'FINISHED' in bpy.ops.blendrelay.restore_version(version_id=before['version_id'])
assert general.is_working_copy() and path_a.read_bytes() == saved_before, 'Restore Version must not touch the file'
assert general.working_copy_origin() == str(path_a.resolve()), 'the panel offers to replace this file'
copy_of_a = Path(bpy.data.filepath)
print('[editor-fixes] 4c. Restore Version opened a working copy; a.blend unchanged', flush=True)

# ── 4c+. Each working copy offers its own file, also when reopened later ─────
open_file(path_b)
assert 'FINISHED' in bpy.ops.blendrelay.restore_version(version_id=general.checkpoint(str(root), 'Before AI: b')['version_id'])
assert general.working_copy_origin() == str(path_b.resolve())
open_file(copy_of_a)  # a.blend's copy again, after b.blend's restore.
assert general.working_copy_origin() == str(path_a.resolve()), "a reopened copy offered another project's file"
copy_of_a.with_suffix('.origin.json').unlink()
assert general.working_copy_origin() == '', 'a copy with no record must offer plain Save As'
print('[editor-fixes] 4c+. each working copy offers its own file; without a record, Save As', flush=True)

# ── 4d. Undo in a file with several scenes keeps a working copy ─────────────
open_file(path_b)
window = bpy.context.window_manager.windows[0]
if 'Layout B' not in bpy.data.scenes:
    bpy.data.scenes.new('Layout B')
window.scene = bpy.data.scenes['Scene']
bpy.ops.wm.save_mainfile()
assert len(bpy.data.scenes) > 1 and general.other_scenes()
turn = general.checkpoint(str(root), 'Before AI: chair')
window.scene = bpy.data.scenes['Layout B']
bpy.ops.object.empty_add()
bpy.context.active_object.name = 'Saved in Layout B'
window.scene = bpy.data.scenes['Scene']
bpy.ops.wm.save_mainfile()
assert 'FINISHED' in bpy.ops.blendrelay.undo_turn(version_id=turn['version_id'])
assert general.is_working_copy(), 'Undo must not save the whole-file checkpoint over a file with other scenes'
open_file(path_b)
assert 'Saved in Layout B' in bpy.data.objects, 'work saved in another scene was lost from the file'
print('[editor-fixes] 4d. Undo with several scenes: working copy; b.blend keeps the other scene\'s work', flush=True)

# ── 4e. Two Undos in a row never reach the saved project ─────────────────────
# Two checkpoints from before scene B existed; the first Undo opens a one-scene copy, and
# the second must not take that copy's single scene as leave to save over the project.
path_p, _ = new_scene('project.blend', ['cube'])
first_turn = general.checkpoint(str(root), 'Before AI: table')
bpy.ops.mesh.primitive_cylinder_add()
second_turn = general.checkpoint(str(root), 'Before AI: lamp')
scene_b = bpy.data.scenes.new('Scene B')
bpy.context.window_manager.windows[0].scene = scene_b
bpy.ops.object.empty_add()
bpy.context.active_object.name = 'Only in Scene B'
bpy.context.window_manager.windows[0].scene = bpy.data.scenes['Scene']
bpy.ops.wm.save_mainfile()
for turn in (second_turn, first_turn):
    assert 'FINISHED' in bpy.ops.blendrelay.undo_turn(version_id=turn['version_id'])
    assert general.is_working_copy(), 'Undo stays in a working copy'
assert len(bpy.data.scenes) == 1 and general.undo_saves_to(str(root), first_turn['version_id']) == ''
open_file(path_p)
assert 'Scene B' in bpy.data.scenes and 'Only in Scene B' in bpy.data.objects, 'the second Undo overwrote the project'
print('[editor-fixes] 4e. two Undos in a row: both working copies; project.blend keeps Scene B', flush=True)

# ── 4f. Versions of one project saved with Save As ───────────────────────────
def wait_gone(process):
    deadline = time.monotonic() + 10
    while process.poll() is None and time.monotonic() < deadline:
        time.sleep(.1)
    assert process.poll() is not None, 'the agent process was not stopped'


path_v2, version_id = new_scene('v2.blend', ['cube'])
bpy.ops.wm.save_mainfile()                     # v2 holds the identity.
bpy.ops.mesh.primitive_monkey_add()
path_v1 = folder / 'v1.blend'
bpy.ops.wm.save_as_mainfile(filepath=str(path_v1), copy=True)   # Another version: same identity.
bpy.data.objects.remove(bpy.data.objects['Suzanne'])
bpy.ops.wm.save_mainfile()
open_file(path_v1)
assert bpy.context.scene['blendrelay_workspace_id'] == version_id and 'Suzanne' in bpy.data.objects
open_file(path_v2)
process = fake_run(version_id, 'run-v')
ui.STATE['agent_file'] = bpy.data.filepath
open_file(path_v1)                             # From Open Recent, say.
assert ui.STATE['agent_process'] is None and 'run-v' in ui.STATE['stopped_runs'], 'opening v1 must stop v2\'s run'
late = dict(operation_id='late-v', instance_id=ui.STATE['instance'], action='execute', agent_run_id='run-v',
            workspace_id=version_id, arguments={'code': 'import bpy\nbpy.ops.mesh.primitive_cone_add()'})
assert ui.scene_changed_since(late), 'v2\'s request must not run in v1'
wait_gone(process)

open_file(path_v2)
process = fake_run(version_id, 'run-w')
ui.STATE['agent_file'] = bpy.data.filepath
path_v3 = folder / 'v3.blend'
bpy.ops.wm.save_as_mainfile(filepath=str(path_v3))      # Save As while the agent works.
assert not ui.stop_run_if_scene_changed() and ui.same_file(ui.STATE['agent_file'], str(path_v3))
own = general.checkpoint(str(root), 'Before AI: chair')
ui.STATE['in_job'] = True                              # The run's own restore_scene_version request.
try:
    general.restore(str(root), own['version_id'])
finally:
    ui.STATE['in_job'] = False
assert general.is_working_copy() and ui.STATE['agent_process'] is process, 'the run\'s own restore stopped it'
assert not ui.stop_run_if_scene_changed()
ui.stop_agent_run('test finished')
wait_gone(process)

open_file(path_v2)
turn = general.checkpoint(str(root), 'Before AI: table')
open_file(path_v1)
assert general.undo_saves_to(str(root), turn['version_id']) == '', 'v2\'s checkpoint names v2, not v1'
saved_v1 = path_v1.read_bytes()
assert 'FINISHED' in bpy.ops.blendrelay.undo_turn(version_id=turn['version_id'])
assert general.is_working_copy() and path_v1.read_bytes() == saved_v1, 'Undo saved v2\'s checkpoint over v1'
print('[editor-fixes] 4f. Save As versions: the other one stops the run; Undo never crosses them', flush=True)

# ── 4g. A stopped run's late requests and the next run ───────────────────────
ui.STATE['active_agent_run_id'] = 'run-next'
assert ui.job_of_this_run({'agent_run_id': 'run-next'}) and ui.job_of_this_run({})
assert not ui.job_of_this_run({'agent_run_id': 'run-v'}), 'a stopped run\'s request counted for the next run'
ui.STATE['active_agent_run_id'] = None
stopping = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
ui.STATE['stopping_run'] = ('run-old', stopping, time.monotonic() + 20)
try:
    ui.start_agent(bpy.context, prompt_override='add a lamp')
    raise AssertionError('a new task started while the stopped one was still running')
except RuntimeError as error:
    assert 'still stopping' in str(error), error
finally:
    stopping.kill()
    stopping.wait()
assert ui.reported_run_id() is None
print('[editor-fixes] 4g. new task waits for a stopping one; late requests do not count for it', flush=True)

# ── 4h. Older files with a shared identity; a folder named restored_scenes ───
bpy.ops.wm.read_factory_settings(use_empty=True)
main = bpy.context.scene
main.name = 'Main'
alternate = bpy.data.scenes.new('Alt')       # Sorted first, as bpy.data.scenes is.
shared = 'f' * 32
for scene in (main, alternate):
    scene['blendrelay_workspace_id'] = shared   # As copied by a release before scene names were kept.
(root / 'workspaces' / shared).mkdir(parents=True, exist_ok=True)
(root / 'workspaces' / shared / 'workspace.json').write_text(json.dumps({'workspace_id': shared, 'scene_name': 'Main'}))
assert general.known_workspace_id(main, root) == shared, 'the scene the data folder knows keeps its identity'
assert alternate['blendrelay_workspace_id'] != shared
mine = folder / 'restored_scenes' / 'mine.blend'
mine.parent.mkdir()
bpy.ops.wm.save_as_mainfile(filepath=str(mine))
assert not general.is_working_copy(), 'a user\'s own folder named restored_scenes'
print('[editor-fixes] 4h. shared identity stays with Main; user folder is not a working copy', flush=True)

# ── 4i. Restore Version during a task ────────────────────────────────────────
open_file(path_v2)
version = general.checkpoint(str(root), 'Before AI: shelf')
process = fake_run(general.workspace_id(bpy.context.scene, root), 'run-r')
ui.STATE['agent_file'] = bpy.data.filepath
try:
    outcome = bpy.ops.blendrelay.restore_version(version_id=version['version_id'])
except RuntimeError as error:   # The warning is raised as an error from a script.
    outcome = {'CANCELLED'}
assert 'CANCELLED' in outcome and ui.STATE['agent_process'] is process, outcome
assert not general.is_working_copy() and ui.same_file(bpy.data.filepath, str(path_v2))
ui.stop_agent_run('test finished')
wait_gone(process)
# A line read just as the run stops never lands in the chat: the check is made inside its lock.
shown = len(ai_editor.activity())
ai_editor.add_activity('late line', 'text', current=lambda: False)
assert len(ai_editor.activity()) == shown
print('[editor-fixes] 4i. Restore Version refused while a task runs; the task goes on', flush=True)

# ── 5. Header buttons that do not fit go into the More menu ──────────────────
items = [('new', 90), ('history', 60), ('settings', 65), ('console', 65)]
assert ai_editor.header_buttons(items, 400, 4, 50) == (['new', 'history', 'settings', 'console'], [])
assert ai_editor.header_buttons(items, 290, 4, 50) == (['new', 'history', 'settings'], ['console'])
assert ai_editor.header_buttons(items, 220, 4, 50) == (['new', 'history'], ['settings', 'console'])
assert ai_editor.header_buttons(items, 100, 4, 50) == (['new'], ['history', 'settings', 'console'])
assert hasattr(bpy.types, 'BLENDRELAY_MT_header_more')
print('[editor-fixes] 5. header overflow keeps History reachable', flush=True)
steps = [dict(key='cli', state='ok'), dict(key='mcp', state='fail'), dict(key='login', state='wait')]
row_h, pad = 50, 14
shown, intro = ai_editor.setup_rows_that_fit(steps, 1000, row_h, pad, 1)
assert shown == steps and intro == 62, 'a tall chat shows every step and the subtitle'
shown, intro = ai_editor.setup_rows_that_fit(steps, 34 + 16 + 50 + 5, row_h, pad, 1)
assert [row['key'] for row in shown] == ['mcp'] and intro == 34, 'a short chat shows the step to do: ' + str(shown)
shown, intro = ai_editor.setup_rows_that_fit(steps, 34 + 16 + 100 + 5, row_h, pad, 1)
assert [row['key'] for row in shown] == ['mcp', 'login'], shown
assert ai_editor.setup_rows_that_fit(steps, 60, row_h, pad, 1)[0] == []
print('[editor-fixes] 5. a short chat keeps the setup step that needs doing', flush=True)

# ── 6. A camera preview with no 3D Viewport ──────────────────────────────────
for window in bpy.context.window_manager.windows:
    for area in window.screen.areas:
        if area.type == 'VIEW_3D':
            area.type = 'TEXT_EDITOR'  # A layout with no 3D Viewport anywhere.
assert not any(area.type == 'VIEW_3D' for window in bpy.context.window_manager.windows
               for area in window.screen.areas)
bpy.ops.mesh.primitive_cube_add()  # Something to look at.
bpy.ops.object.camera_add(location=(0, -8, 2), rotation=(1.35, 0, 0))
bpy.context.scene.camera = bpy.context.active_object
bpy.ops.object.light_add(type='SUN')
shot = general.screenshot(str(root), max_dimension=256, view='camera')
assert Path(shot['image_path']).is_file() and shot['view'] == 'camera', shot
print('[editor-fixes] 6. camera preview without a viewport:', Path(shot['image_path']).name, flush=True)

# ── 7. Six views with a cropped render region, within the size asked for ─────
render = bpy.context.scene.render
render.use_border = render.use_crop_to_border = True
render.border_min_x, render.border_max_x, render.border_min_y, render.border_max_y = .2, .6, .3, .7
for asked in (128, 512, 900):
    around = general.screenshot(str(root), max_dimension=asked, view='around')
    picture = bpy.data.images.load(around['image_path'], check_existing=False)
    width, height = picture.size
    bpy.data.images.remove(picture)
    assert max(width, height) <= asked and (width, height) == general.around_sheet_size(asked), (asked, width, height)
    print(f'[editor-fixes] 7. six views asked {asked}: {width} x {height}', flush=True)
import types
saved_numpy = sys.modules.get('numpy')
try:
    # No NumPy at all, and an incomplete copy (as an add-on can leave in the shared modules folder).
    for stand_in in (None, types.ModuleType('numpy')):
        sys.modules['numpy'] = stand_in
        around = general.screenshot(str(root), max_dimension=256, view='around')
        assert Path(around['image_path']).is_file() and around['brightness'] is not None, around
finally:
    sys.modules['numpy'] = saved_numpy
print('[editor-fixes] 7. six views work without NumPy and with a broken NumPy', flush=True)
bpy.context.scene.render.engine = 'CYCLES'
around = general.screenshot(str(root), max_dimension=256, view='around')
assert Path(around['image_path']).is_file() and bpy.context.scene.render.engine == 'CYCLES', around
print('[editor-fixes] 7. six views of a Cycles scene; its engine is put back', flush=True)

# ── 8. The chat's limit, tool rows per run, pasted pictures ──────────────────
ai_editor.clear_activity()
limit = ai_editor.ITEM_LIMIT
ai_editor.ITEM_LIMIT = 40
try:
    for number in range(6):
        ui.feed(f'request {number}', 'user')
        for call in range(10):
            ui.feed('execute_blender_python', 'tool', ref=f'{number}:{call}')
        ui.feed(f'done {number}', 'final')
        ui.feed('', 'end')
    items = ai_editor.activity()
    assert len(items) <= 40, len(items)
    assert [item['text'] for item in items if item['kind'] == 'user'] == [f'request {n}' for n in range(6)], items
    assert sum(item['kind'] == 'footer' for item in items) == 6 and items[0]['kind'] == 'user'
finally:
    ai_editor.ITEM_LIMIT = limit
codex_call = dict(id='item_0', type='mcp_tool_call', server='blendrelay', tool='inspect_scene', arguments={}, status='in_progress')
ai_editor.clear_activity()
ui.feed('make a tree', 'user')
for run_id, call in (('run-1', codex_call), ('run-2', dict(codex_call, tool='capture_viewport'))):
    reader = agent_stream.Reader('Codex')     # Each codex exec numbers its items from item_0.
    for event in ({'type': 'item.started', 'item': call},
                  {'type': 'item.completed', 'item': dict(call, status='failed', error={'message': 'x'})}
                  if run_id == 'run-2' else {'type': 'item.completed', 'item': dict(call, status='completed')}):
        ui.log_agent_stream(json.dumps(event) + '\n', 'Codex', io.StringIO(), reader, run=run_id)
tools = [(item['text'], item['ok']) for item in ai_editor.activity() if item['kind'] == 'tool']
assert tools == [('inspect_scene', True), ('capture_viewport', False)], tools
pasted = root / 'pasted_images'
pasted.mkdir(exist_ok=True)
(pasted / 'pasted-old.png').write_bytes(b'png')
chat_folder = root / 'workspaces' / ('e' * 32) / 'chats'
chat_folder.mkdir(parents=True)
(chat_folder / 'chat.json').write_text(json.dumps({'items': [{'kind': 'user', 'images': [str(pasted / 'pasted-old.png')]}]}))
assert ui.pasted_in_chats(root) == {'pasted-old.png'}
print('[editor-fixes] 8. chat trimmed without losing a turn; runs keep their own tool rows; pictures kept', flush=True)
assert render.use_border and render.use_crop_to_border and abs(render.border_max_x - .6) < 1e-6, 'render region not put back'

print('BLENDRELAY_EDITOR_FIXES_PASSED', flush=True)
