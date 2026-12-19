# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimal connection and version UI for arbitrary Blender scenes."""
import json
import math
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import uuid
import bpy
from mathutils import Vector
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, StringProperty, EnumProperty, IntProperty, FloatProperty, CollectionProperty
from .client import Connection,default_root
from . import edit_context, workflow, run_metrics, conversation, agent_permissions, agent_process, agent_stream
from . import general, sketch, viewport_hud, target_region, ai_editor, ai_workspace
from . import asset_ui, claude_model_discovery, hud_preferences, agent_preferences
from .transport import IMAGE_PATHS_FEATURE, bounded_ack, inline_images

STATE=dict(connection=None,online=False,instance=uuid.uuid4().hex,status='Disconnected',last_poll=0,versions=[],ack=None,root=None,
           codex_process=None,codex_output=None,codex_log=None,codex_started=0,
           agent_process=None,agent_output=None,agent_log=None,agent_backend='CODEX',agent_model='',agent_started=0,
           active_agent_run_id=None,agent_job_errors=[],agent_recovered_errors=0,agent_expected_edit=False,agent_successful_edits=0,agent_unverified_edits=0,agent_edit_jobs=0,agent_fresh_look=None,agent_task=None,workspace_id=None,stopped_runs=set(),agent_workspace_id=None,agent_file=None,in_job=False,reopened_run=None,reopened_runs=set(),
           agent_verify_after=False,agent_is_verification=False,agent_original_request='')


def redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type=='VIEW_3D':area.tag_redraw()
    ai_editor.tag_redraw()


def feed(text, kind='info', images=None, label='', ref='', current=None):
    """Show agent progress in the BlendRelay chat (any thread); `images` are picture files.

    A tool call can carry `label`, what the agent said it is for, and `ref`, which
    lets a later event name the same call. `current`, when given, says whether the run
    the line comes from is still the active one; it is asked inside the chat's lock.
    """
    ai_editor.add_activity(text, kind, images, label=label, ref=ref, current=current)


def result_image_paths(result):
    """The picture files a capture job wrote, in order, to show in the chat."""
    if not isinstance(result, dict):
        return []
    found = [result.get('image_path') or result.get('path')]
    found += [view.get('image_path') for view in result.get('views') or () if isinstance(view, dict)]
    found += [image.get('path') for image in result.get('images') or () if isinstance(image, dict)]
    return [value for value in dict.fromkeys(found) if isinstance(value, str) and Path(value).is_file()]


def disable_windows_quickedit():
    """Prevent Windows console from freezing Blender when clicked."""
    if sys.platform != 'win32':
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        GENERIC_READ = 0x80000000
        GENERIC_WRITE = 0x40000000
        FILE_SHARE_READ = 1
        FILE_SHARE_WRITE = 2
        OPEN_EXISTING = 3
        ENABLE_QUICK_EDIT_MODE = 0x0040
        ENABLE_EXTENDED_FLAGS = 0x0080

        h_conin = kernel32.CreateFileW(
            'CONIN$',
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if h_conin != -1 and h_conin != 0:
            mode = wintypes.DWORD()
            if kernel32.GetConsoleMode(h_conin, ctypes.byref(mode)):
                new_mode = (mode.value & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS
                kernel32.SetConsoleMode(h_conin, new_mode)
            kernel32.CloseHandle(h_conin)
    except Exception:
        pass



def migrate_scene_state(scene):
    if not scene:
        return

def sync_workspace_state(scene=None):
    migrate_scene_state(scene)
    scene = scene or bpy.context.scene
    root = STATE['root'] or getattr(scene, 'blendrelay_runtime_dir', default_root())
    path = general.workspace_root(root, scene)
    identity = general.workspace_id(scene, root)
    if STATE.get('workspace_id') != identity:
        STATE['workspace_id'] = identity
        STATE['versions'] = []
        STATE['sketch_viewport'] = None
    return path


def refresh_versions():
    sync_workspace_state()
    STATE['versions']=general.versions(STATE['root'] or default_root());redraw()


def default_antigravity_path():
    if sys.platform == 'win32':
        p_agy = Path(os.environ.get('LOCALAPPDATA', '')) / 'agy' / 'bin' / 'agy.exe'
        if p_agy.is_file():
            return str(p_agy)
    which_agy = shutil.which('agy')
    if which_agy:
        return which_agy
    if sys.platform == 'win32':
        p_user = Path.home() / '.local' / 'bin' / 'agy.exe'
        if p_user.is_file():
            return str(p_user)
        p_ide = Path(os.environ.get('LOCALAPPDATA', '')) / 'Programs' / 'Antigravity IDE' / 'bin' / 'antigravity-ide.cmd'
        if p_ide.is_file():
            return str(p_ide)
        return str(Path(os.environ.get('LOCALAPPDATA', '')) / 'agy' / 'bin' / 'agy.exe')
    p_linux = Path.home() / '.local' / 'bin' / 'agy'
    if p_linux.is_file():
        return str(p_linux)
    return 'agy'


def default_codex_path():
    # On Windows prefer the Codex app's own CLI over any codex on PATH (e.g. an npm shim).
    if sys.platform == 'win32':
        app = Path(os.environ.get('LOCALAPPDATA', '')) / 'Programs' / 'OpenAI' / 'Codex' / 'bin' / 'codex.exe'
        if app.is_file():
            return str(app)
    which_codex = shutil.which('codex')
    if which_codex:
        return which_codex
    for candidate in (Path.home() / '.local' / 'bin' / 'codex', Path('/usr/local/bin/codex')):
        if candidate.is_file():
            return str(candidate)
    return 'codex'


def default_claude_path():
    for name in ('claude.exe', 'claude.cmd', 'claude'):
        found = shutil.which(name)
        if found:
            return found
    candidates = [
        Path.home() / '.local' / 'bin' / 'claude.exe',
        Path(os.environ.get('APPDATA', '')) / 'npm' / 'claude.cmd',
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return 'claude'


def default_opencode_path():
    for name in ('opencode.exe', 'opencode.cmd', 'opencode'):
        found = shutil.which(name)
        if found:
            return found
    candidates = [
        Path.home() / '.opencode' / 'bin' / 'opencode.exe',
        Path.home() / '.opencode' / 'bin' / 'opencode',
        Path.home() / '.local' / 'bin' / 'opencode',
        Path(os.environ.get('APPDATA', '')) / 'npm' / 'opencode.cmd',
        Path(os.environ.get('LOCALAPPDATA', '')) / 'opencode' / 'bin' / 'opencode.exe',
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return 'opencode'


AGENT_NAMES = {'ANTIGRAVITY': 'Antigravity', 'CODEX': 'Codex', 'CLAUDE': 'Claude', 'OPENCODE': 'OpenCode'}


# Where each agent's program is set by the user, and where it is usually found.
AGENT_PATHS = {
    'ANTIGRAVITY': ('blendrelay_antigravity_path', default_antigravity_path),
    'CODEX': ('blendrelay_codex_path', default_codex_path),
    'CLAUDE': ('blendrelay_claude_path', default_claude_path),
    'OPENCODE': ('blendrelay_opencode_path', default_opencode_path),
}


def agent_display_name(agent):
    return AGENT_NAMES.get(agent, str(agent).title())


# ── Optional model overrides ───────────────────────────────────────────────


MODEL_DEFAULT = '__DEFAULT__'
MODEL_CUSTOM = '__CUSTOM__'
_MODEL_ITEMS = {
    'ANTIGRAVITY': [(MODEL_DEFAULT, 'CLI default', 'Use the model configured by Antigravity', 'AUTO', 0),
                    (MODEL_CUSTOM, 'Custom…', 'Enter a model identifier', 'OPTIONS', 1)],
    'CODEX': [(MODEL_DEFAULT, 'CLI default', 'Use the model configured by Codex', 'AUTO', 0),
              (MODEL_CUSTOM, 'Custom…', 'Enter a model identifier', 'OPTIONS', 1)],
    'CLAUDE': [(MODEL_DEFAULT, 'CLI default', 'Use the model configured by Claude Code', 'AUTO', 0),
               (MODEL_CUSTOM, 'Custom…', 'Enter a Claude model alias or identifier', 'OPTIONS', 1)],
    'OPENCODE': [(MODEL_DEFAULT, 'CLI default', 'Use the model configured by OpenCode', 'AUTO', 0),
                 (MODEL_CUSTOM, 'Custom…', 'Enter a provider/model identifier', 'OPTIONS', 1)],
}


def _enum_items(agent, models):
    items = [(MODEL_DEFAULT, 'CLI default', f'Use the model configured by {agent}', 'AUTO', 0)]
    seen = {MODEL_DEFAULT, MODEL_CUSTOM}
    for model_id, display_name, description in models:
        if model_id and model_id not in seen:
            seen.add(model_id)
            items.append((model_id, display_name or model_id, description or model_id, 'NONE', len(items)))
    items.append((MODEL_CUSTOM, 'Custom…', 'Enter a model identifier', 'OPTIONS', len(items)))
    return items


_CODEX_OFFERED = set()  # model ids in Codex's own list; empty when unknown
# 'live' when the list came from the configured Codex binary itself (`codex debug
# models`), 'cache' when it came from ~/.codex/models_cache.json. The cache is shared
# by every Codex install (e.g. the desktop app), so it can list models that an older
# CLI cannot use.
_CODEX_SOURCE = 'cache'
CODEX_MODELS_TIMEOUT = 20


def codex_model_unavailable(model_id):
    """True when Codex's current model list is known and does not offer this model."""
    return (bool(_CODEX_OFFERED) and model_id not in (MODEL_DEFAULT, MODEL_CUSTOM)
            and model_id not in _CODEX_OFFERED)


def unavailable_model_notice(model_id):
    return (f'Codex model {model_id} is not available to this Codex CLI and account; using CLI default. '
            'Update Codex (codex update) or pick another model in Settings.')


def _codex_entries(data):
    models = []
    for entry in data.get('models', []) if isinstance(data, dict) else []:
        if not isinstance(entry, dict) or entry.get('visibility') == 'hide':
            continue
        model_id = str(entry.get('slug', '')).strip()
        if model_id:
            models.append((model_id, entry.get('display_name') or model_id,
                           entry.get('description') or f'Codex model: {model_id}'))
    return models


def query_codex_models(executable):
    """Ask this Codex binary for the models it can use with the signed-in account."""
    completed = subprocess.run(
        [str(executable), 'debug', 'models'], capture_output=True, text=True, encoding='utf-8',
        errors='replace', timeout=CODEX_MODELS_TIMEOUT, stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    if completed.returncode:
        raise RuntimeError(f'codex debug models exited with code {completed.returncode}')
    models = _codex_entries(json.loads(completed.stdout))
    if not models:
        raise RuntimeError('codex debug models returned no models')
    return models


def discover_codex_models(executable=None):
    """Load Codex models: from the binary itself when given, else from the shared cache."""
    global _CODEX_OFFERED, _CODEX_SOURCE
    if executable:
        try:
            models = query_codex_models(executable)
        except Exception as error:  # older CLI without `debug models`, offline, timeout ...
            print(f'[BlendRelay] Could not ask Codex for its models ({error}); using the model cache.', flush=True)
        else:
            _MODEL_ITEMS['CODEX'] = _enum_items('Codex', models)
            _CODEX_OFFERED = {model_id for model_id, _name, _description in models}
            _CODEX_SOURCE = 'live'
            return len(models)
    models = []
    cache_path = Path.home() / '.codex' / 'models_cache.json'
    if cache_path.is_file():
        try:
            data = json.loads(cache_path.read_text(encoding='utf-8', errors='replace'))
            for entry in data.get('models', []):
                if entry.get('visibility') == 'hide':
                    continue
                model_id = str(entry.get('slug', '')).strip()
                if model_id:
                    models.append((model_id, entry.get('display_name') or model_id,
                                   entry.get('description') or f'Codex model: {model_id}'))
        except Exception as error:
            STATE['model_status'] = f'Could not read Codex model cache: {error}'
    _MODEL_ITEMS['CODEX'] = _enum_items('Codex', models)
    _CODEX_OFFERED = {model_id for model_id, _name, _description in models}
    _CODEX_SOURCE = 'cache'
    return len(models)


def discover_antigravity_models():
    models = []
    executable = default_antigravity_path()
    if executable and (Path(executable).is_file() or shutil.which(executable)):
        try:
            completed = subprocess.run(
                [executable, 'models'], capture_output=True, text=True, timeout=10,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            if completed.returncode == 0:
                for line in completed.stdout.splitlines():
                    line = line.strip()
                    if not line or 'fetching' in line.lower():
                        continue
                    parts = [part.strip() for part in line.split('\t')]
                    model_id = parts[0]
                    if model_id and ' ' not in model_id:
                        models.append((model_id, parts[1] if len(parts) > 1 else model_id,
                                       f'Antigravity model: {model_id}'))
            elif completed.stderr:
                STATE['model_status'] = completed.stderr.strip().splitlines()[-1][:180]
        except Exception as error:
            STATE['model_status'] = f'Antigravity model discovery failed: {error}'
    _MODEL_ITEMS['ANTIGRAVITY'] = _enum_items('Antigravity', models)
    return len(models)


def discover_claude_models(executable=None):
    try:
        models = claude_model_discovery.discover_models(executable or default_claude_path())
    except claude_model_discovery.ModelDiscoveryError as error:
        STATE['claude_model_status'] = str(error)
        # A failed refresh must not erase a previously discovered selection.
        return max(0, len(_MODEL_ITEMS['CLAUDE']) - 2)
    _MODEL_ITEMS['CLAUDE'] = _enum_items('Claude', models)
    STATE['claude_model_status'] = ''
    return len(models)


OPENCODE_MODELS_TIMEOUT = 20


def query_opencode_models(executable):
    """Ask this OpenCode binary for its signed-in provider/model identifiers."""
    completed = subprocess.run(
        [str(executable), 'models'], capture_output=True, text=True, encoding='utf-8',
        errors='replace', timeout=OPENCODE_MODELS_TIMEOUT, stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    if completed.returncode:
        raise RuntimeError(f'opencode models exited with code {completed.returncode}')
    models = []
    for line in completed.stdout.splitlines():
        model_id = line.strip()
        # Identifiers are provider/model (and may contain extra slashes or a #variant).
        if model_id and ' ' not in model_id and '\t' not in model_id:
            models.append((model_id, model_id, f'OpenCode model: {model_id}'))
    if not models:
        raise RuntimeError('opencode models returned no models')
    return models


def discover_opencode_models(executable=None):
    executable = executable or default_opencode_path()
    if not (executable and (Path(executable).is_file() or shutil.which(executable))):
        # Not installed is not an error: the user may not use OpenCode at all.
        return max(0, len(_MODEL_ITEMS['OPENCODE']) - 2)
    try:
        models = query_opencode_models(executable)
    except Exception as error:
        # A failed refresh must not erase a previously discovered selection.
        STATE['opencode_model_status'] = f'OpenCode model discovery failed: {error}'
        return max(0, len(_MODEL_ITEMS['OPENCODE']) - 2)
    _MODEL_ITEMS['OPENCODE'] = _enum_items('OpenCode', models)
    return len(models)


def ensure_model_item(agent, model_id):
    """Make a model saved in Blender's settings selectable before its list is refreshed.

    Returns False when the model must not be restored: Codex's list is loaded at
    startup, so a saved Codex model it no longer offers falls back to CLI default.
    Claude and Antigravity lists are only known after a refresh, so their saved
    models are kept selectable.
    """
    if agent == 'CODEX' and codex_model_unavailable(model_id):
        STATE['model_status'] = unavailable_model_notice(model_id)
        print('[BlendRelay]', STATE['model_status'], flush=True)
        return False
    items = _MODEL_ITEMS[agent]
    if model_id in (MODEL_DEFAULT, MODEL_CUSTOM) or any(item[0] == model_id for item in items):
        return True
    known = [(item[0], item[1], item[2]) for item in items if item[0] not in (MODEL_DEFAULT, MODEL_CUSTOM)]
    label = {'ANTIGRAVITY': 'Antigravity', 'CODEX': 'Codex', 'CLAUDE': 'Claude', 'OPENCODE': 'OpenCode'}[agent]
    _MODEL_ITEMS[agent] = _enum_items(label, known + [(model_id, model_id, f'Saved {label} model: {model_id}')])
    return True


def model_items_antigravity(self, context):
    return _MODEL_ITEMS['ANTIGRAVITY']


def model_items_codex(self, context):
    return _MODEL_ITEMS['CODEX']


def model_items_claude(self, context):
    return _MODEL_ITEMS['CLAUDE']


def model_items_opencode(self, context):
    return _MODEL_ITEMS['OPENCODE']


def selected_model(scene, agent):
    prefix = {'ANTIGRAVITY': 'antigravity', 'CODEX': 'codex', 'CLAUDE': 'claude',
              'OPENCODE': 'opencode'}.get(agent, 'codex')
    choice = getattr(scene, f'blendrelay_{prefix}_model', MODEL_DEFAULT)
    custom = getattr(scene, f'blendrelay_{prefix}_model_custom', '').strip()
    if choice == MODEL_DEFAULT:
        return ''
    if choice == MODEL_CUSTOM:
        return custom
    return choice


_MODEL_REFRESH_LOCK = threading.Lock()


def refresh_models_async():
    # Capture Blender properties on the UI thread, not inside the worker.
    scene = getattr(bpy.context, 'scene', None)
    claude_executable = (getattr(scene, 'blendrelay_claude_path', '').strip()
                         or default_claude_path())
    codex_executable = (getattr(scene, 'blendrelay_codex_path', '').strip()
                        or default_codex_path())
    opencode_executable = (getattr(scene, 'blendrelay_opencode_path', '').strip()
                           or default_opencode_path())
    if not _MODEL_REFRESH_LOCK.acquire(blocking=False):
        return

    def worker():
        try:
            # Codex first: its real list decides whether the saved Codex model is usable.
            codex_count = discover_codex_models(codex_executable)
            claude_count = discover_claude_models(claude_executable)
            antigravity_count = discover_antigravity_models()
            STATE['opencode_model_status'] = ''
            opencode_count = discover_opencode_models(opencode_executable)
            STATE['revalidate_models'] = True  # applied by timer() on Blender's main thread
            status = (f'{codex_count} Codex, {antigravity_count} Antigravity, '
                      f'{claude_count} Claude and {opencode_count} OpenCode models found')
            claude_error = STATE.get('claude_model_status')
            opencode_error = STATE.get('opencode_model_status')
            STATE['model_status'] = claude_error or opencode_error or status
        finally:
            STATE['need_redraw'] = True
            _MODEL_REFRESH_LOCK.release()
    try:
        threading.Thread(target=worker, daemon=True).start()
    except Exception:
        _MODEL_REFRESH_LOCK.release()
        raise


def agent_paths(root, run_id):
    folder = general.workspace_root(root) / 'agent_runs'
    folder.mkdir(parents=True, exist_ok=True)
    return folder / (run_id + '.log'), folder / (run_id + '.final.txt')


def codex_paths(root, run_id):
    return agent_paths(root, run_id)


def default_cube_only(context):
    """True when the only selected object is Blender's untouched startup cube.

    Selecting it says nothing about the request: "make a stool" with it selected is still a creation.
    """
    selected = list(context.selected_objects)
    return len(selected) == 1 and untouched_startup_cube(selected[0])


STARTUP_CUBE_NOTE = ('Blender\'s untouched startup Cube ("{name}", 2 m at the origin) is in the scene and is not '
                     'part of the request. Keep the new work clear of it: hide it (hide_viewport and hide_render) '
                     'or build beside it, never inside it.')


def startup_cube(context):
    """The visible untouched startup cube of the scene, if any (a creation would otherwise land inside it)."""
    for obj in context.scene.objects:
        if obj.name.split('.')[0] == 'Cube' and untouched_startup_cube(obj):
            try:
                if obj.visible_get():
                    return obj
            except (RuntimeError, ReferenceError):
                pass
    return None


def untouched_startup_cube(obj):
    try:
        return (obj.type == 'MESH' and obj.name.split('.')[0] == 'Cube' and len(obj.data.vertices) == 8
                and len(obj.data.polygons) == 6 and not obj.modifiers and obj.parent is None
                and all(abs(v) < 1e-6 for v in obj.location) and all(abs(v) < 1e-6 for v in obj.rotation_euler)
                and all(abs(v - 1) < 1e-6 for v in obj.scale) and all(abs(v - 2) < 1e-6 for v in obj.dimensions))
    except (AttributeError, ReferenceError):
        return False


def vision_copy(source, scene_root, max_side=1920, quality=85):
    """A JPEG of a reference image for vision, or the image itself when it needs no conversion.

    Re-encoding goes through general._shrink_to_jpeg: the scene's render output settings are
    never touched, and the temporary image datablock is always removed.
    """
    source = Path(source)
    try:
        if source.suffix.lower() in ('.jpg', '.jpeg') and source.stat().st_size <= 1500000:
            return source
        target = Path(scene_root) / 'reference_vision.jpg'
        general._shrink_to_jpeg(source, target, max_side, quality)
        return target if target.is_file() else source
    except Exception:
        return source


def selection_context(context):
    selected=[]
    for obj in context.selected_objects[:50]:
        selected.append({'name':obj.name,'type':obj.type,'location':[round(v,4) for v in obj.location],
                         'dimensions':[round(v,4) for v in obj.dimensions]})
    return selected


SUPPORTED_REFERENCE_IMAGE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tif', '.tiff', '.exr', '.hdr'}


def reference_images(scene):
    """Return existing reference images, retaining the legacy single-image field."""
    raw = getattr(scene, 'blendrelay_reference_images', '[]')
    try:
        paths = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        paths = []
    if not isinstance(paths, list):
        paths = []
    legacy = getattr(scene, 'blendrelay_reference_image', '').strip()
    if legacy:
        paths.insert(0, legacy)
    unique = []
    seen = set()
    for value in paths:
        path = Path(str(value)).expanduser()
        if path.is_file() and path.suffix.lower() in SUPPORTED_REFERENCE_IMAGE_SUFFIXES:
            resolved = str(path.resolve())
            if resolved not in seen:
                seen.add(resolved)
                unique.append(resolved)
    return unique


def set_reference_images(scene, paths):
    unique = []
    seen = set()
    for value in paths:
        path = Path(str(value)).expanduser()
        if path.is_file() and path.suffix.lower() in SUPPORTED_REFERENCE_IMAGE_SUFFIXES:
            resolved = str(path.resolve())
            if resolved not in seen:
                seen.add(resolved)
                unique.append(resolved)
    scene.blendrelay_reference_images = json.dumps(unique, ensure_ascii=False)
    scene.blendrelay_reference_image = unique[0] if unique else ''
    return unique


def detach_sent_references(scene):
    """A chat message took its attached images along: empty the composer for the next one.

    The images stay with this turn, so the automatic check after the run still sees them.
    """
    sent = reference_images(scene)
    STATE['turn_references'] = sent
    if sent:
        set_reference_images(scene, [])
        redraw()
    return sent


def add_reference_images(context, paths):
    current = reference_images(context.scene)
    combined = set_reference_images(context.scene, [*current, *paths])
    added = len(combined) - len(current)
    from . import viewport_hud
    if added == 1:
        message = 'Attached ' + Path(combined[-1]).name
    elif added:
        message = f'Attached {added} images'
    elif any(Path(str(value)).suffix.lower() in SUPPORTED_REFERENCE_IMAGE_SUFFIXES for value in paths):
        message = 'Already attached'
    else:
        message = 'That file type cannot be attached'
    viewport_hud.HUD_STATE['flash_msg'] = message
    viewport_hud.HUD_STATE['flash_time'] = time.monotonic()
    redraw()
    return added, combined


PASTED_KEEP = 60  # Pasted images kept in the data folder; the oldest are deleted beyond this.


def pasted_in_chats(root):
    """Names of the pasted pictures that saved chats under `root` still show."""
    names = set()
    for chat in Path(root).glob('workspaces/*/chats/*.json'):
        try:
            names.update(re.findall(r'pasted-[^"\\/]+?\.png', chat.read_text(encoding='utf-8', errors='replace')))
        except OSError:
            pass
    return names


def read_clipboard_image(window, folder, keep=()):
    """Save the image on the system clipboard as a PNG in `folder`; return its path, or None.

    Blender reads a clipboard image only inside an Image Editor, so one area of the window
    becomes one for an instant and is put back before anything is drawn. Call this from a
    timer, never while an event is being handled: the area's regions are rebuilt.
    """
    screen = window.screen
    areas = list(screen.areas)
    if not areas:
        return None
    area = (next((item for item in areas if item.type == 'IMAGE_EDITOR'), None)
            or min((item for item in areas if item.type != 'VIEW_3D'),
                   key=lambda item: item.width * item.height, default=None)
            or areas[0])
    previous = area.ui_type
    before = {image.name for image in bpy.data.images}
    space = target = None
    try:
        if area.type != 'IMAGE_EDITOR':
            with bpy.context.temp_override(window=window, screen=screen, area=area):
                area.type = 'IMAGE_EDITOR'
        space = area.spaces.active
        shown, pinned = space.image, space.use_image_pin
        region = next((item for item in area.regions if item.type == 'WINDOW'), None)
        with bpy.context.temp_override(window=window, screen=screen, area=area, region=region):
            if bpy.ops.image.clipboard_paste.poll():
                bpy.ops.image.clipboard_paste()
        pasted = [image for image in bpy.data.images if image.name not in before]
        if pasted and pasted[0].size[0] and pasted[0].size[1]:
            folder = Path(folder)
            folder.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime('%Y%m%d-%H%M%S')
            target = folder / f'pasted-{stamp}.png'
            count = 1
            while target.exists():
                count += 1
                target = folder / f'pasted-{stamp}-{count}.png'
            pasted[0].file_format = 'PNG'
            pasted[0].save(filepath=str(target), save_copy=True)
            if not target.is_file():
                target = None
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        target = None
    finally:
        try:
            if space is not None:
                space.image = shown
                space.use_image_pin = pinned
            for image in [image for image in bpy.data.images if image.name not in before]:
                bpy.data.images.remove(image)
            if area.ui_type != previous:
                with bpy.context.temp_override(window=window, screen=screen, area=area):
                    area.ui_type = previous
        except (AttributeError, ReferenceError, RuntimeError, TypeError, UnboundLocalError):
            pass
    if target:
        kept = {str(Path(str(value)).resolve()) for value in keep} | {str(target.resolve())}
        old = sorted(target.parent.glob('pasted-*.png'), key=lambda item: item.stat().st_mtime, reverse=True)
        in_chats = pasted_in_chats(target.parent.parent) if old[PASTED_KEEP:] else set()
        for stale in old[PASTED_KEEP:]:
            if str(stale.resolve()) not in kept and stale.name not in in_chats:
                try:
                    stale.unlink()
                except OSError:
                    pass
    return target


def paste_clipboard_image(window=None):
    """Attach the image on the clipboard (a screenshot, a copied picture) to the next message."""
    manager = bpy.context.window_manager
    window = window or bpy.context.window or (manager.windows[0] if manager.windows else None)
    if window is None:
        return False
    scene = window.scene
    data = Path(STATE['root'] or getattr(scene, 'blendrelay_runtime_dir', '') or default_root())
    path = read_clipboard_image(window, data / 'pasted_images',
                                keep=[*reference_images(scene), *STATE.get('turn_references', [])])
    if path is None:
        message = 'No image on the clipboard'
    else:
        with bpy.context.temp_override(window=window):
            added, _ = add_reference_images(bpy.context, [path])
        message = 'Pasted image attached' if added else 'Could not attach the pasted image'
    viewport_hud.HUD_STATE['flash_msg'] = message
    viewport_hud.HUD_STATE['flash_time'] = time.monotonic()
    redraw()
    return path is not None


def request_clipboard_image(context=None):
    """Attach the clipboard's image a moment from now, once the current event is over."""
    if STATE.get('paste_pending'):
        return
    STATE['paste_pending'] = True
    pointer = context.window.as_pointer() if context and getattr(context, 'window', None) else 0

    def run():
        STATE['paste_pending'] = False
        windows = bpy.context.window_manager.windows
        paste_clipboard_image(next((item for item in windows if item.as_pointer() == pointer), None))
        return None

    bpy.app.timers.register(run, first_interval=0.0)


def capture_selection_views(root, run_id, selected_objects, angles=(35.0, 155.0, 275.0), max_dimension=384):
    """Render three lightweight overview images framing the complete selection."""
    objects = [obj for obj in selected_objects if obj and obj.name in bpy.context.scene.objects]
    if not objects:
        return []

    points = []
    for obj in objects:
        if hasattr(obj, 'bound_box') and obj.bound_box:
            points.extend(obj.matrix_world @ Vector(corner) for corner in obj.bound_box)
        else:
            points.append(obj.matrix_world.translation.copy())
    if not points:
        return []

    minimum = Vector((min(point.x for point in points), min(point.y for point in points), min(point.z for point in points)))
    maximum = Vector((max(point.x for point in points), max(point.y for point in points), max(point.z for point in points)))
    target = (minimum + maximum) * 0.5
    radius = max((maximum - minimum).length * 0.5, 0.5)
    distance = max(radius * 3.0, 2.0)
    output_dir = general.workspace_root(root) / 'selection_views'
    output_dir.mkdir(parents=True, exist_ok=True)

    scene = bpy.context.scene
    render = scene.render
    original = (scene.camera, render.engine, render.resolution_x, render.resolution_y,
                render.resolution_percentage, render.filepath, render.image_settings.file_format,
                render.image_settings.quality)
    camera_data = bpy.data.cameras.new(f'BlendRelay selection camera {run_id[:8]}')
    camera = bpy.data.objects.new(camera_data.name, camera_data)
    scene.collection.objects.link(camera)
    camera.data.lens = 50
    camera.data.clip_start = 0.01
    camera.data.clip_end = max(distance * 8.0, 1000.0)
    paths = []
    try:
        scene.camera = camera
        render.engine = 'BLENDER_WORKBENCH'
        render.resolution_x = max(256,min(1024,int(max_dimension)))
        render.resolution_y = round(render.resolution_x*.75)
        render.resolution_percentage = 100
        render.image_settings.file_format = 'JPEG'
        render.image_settings.quality = 70
        elevation = math.radians(24.0)
        for index, azimuth_degrees in enumerate(angles, start=1):
            azimuth = math.radians(azimuth_degrees)
            location = target + Vector((
                distance * math.cos(elevation) * math.cos(azimuth),
                distance * math.cos(elevation) * math.sin(azimuth),
                distance * math.sin(elevation),
            ))
            camera.location = location
            camera.rotation_euler = (target - location).to_track_quat('-Z', 'Y').to_euler()
            path = output_dir / f'{run_id}-view-{index}.jpg'
            render.filepath = str(path)
            bpy.context.view_layer.update()
            bpy.ops.render.render(write_still=True)
            if path.is_file():
                paths.append(str(path))
    finally:
        (scene.camera, render.engine, render.resolution_x, render.resolution_y,
         render.resolution_percentage, render.filepath, render.image_settings.file_format,
         render.image_settings.quality) = original
        bpy.data.objects.remove(camera, do_unlink=True)
        bpy.data.cameras.remove(camera_data)
    return paths


def capture_sketch_viewport(context):
    if not sketch.payload(context.scene)['stroke_count']:
        return None
    root=Path(STATE['root'] or context.scene.blendrelay_runtime_dir).resolve()
    path=general.screenshot(root, context=context)['path']
    STATE['sketch_viewport']=path
    return path


def ensure_connected(context=None):
    if STATE.get('connection'):
        return True
    try:
        root = context.scene.blendrelay_runtime_dir if context and hasattr(context, 'scene') else (STATE['root'] or default_root())
        STATE['root'] = root
        conn = Connection(root)
        STATE['connection'] = conn
        STATE['last_poll'] = 0
        conn.request('blender.poll', dict(
            instance_id=STATE['instance'],
            scene_name=bpy.context.scene.name,
            filepath=bpy.data.filepath,
            selection=[o.name for o in bpy.context.selected_objects],
            **asset_ui.poll_fields(bpy.context.scene),
        ), received)
        conn.tick()
        STATE['status'] = 'Connected · general Blender mode'
        refresh_versions()
        return True
    except Exception as e:
        STATE['status'] = f'Connecting to runtime failed: {e}'
        set_online(False)
        return False


def log_agent_stream(line, agent_name, log_file, reader, current=None, run=''):
    """Keep one line of agent output in the run log, and show what it means.

    `reader` is the run's agent_stream.Reader: it knows each agent's format. `current`
    says whether the run is still the active one; a stopped run's last lines are only
    logged, so they cannot land in the chat of a scene opened since.
    """
    log_file.write(line)
    log_file.flush()
    for event in reader.read(line):
        if event['kind'] == 'print':
            # The real console: while a job runs, sys.stdout is that job's captured output.
            console = sys.__stdout__ or sys.stdout
            console.write(event['text'] + event.get('end', '\n'))
            console.flush()
        else:
            ref = event.get('ref', '')
            feed(event['text'], event['kind'], label=event.get('label', ''),
                 ref=f'{run}:{ref}' if ref and run else ref, current=current)  # Refs: unique across a turn's runs.


def run_agent_reader(process, log_path, agent_name, final_path, conversation_path=None, backend=None, run_id=None):
    reader = agent_stream.Reader(agent_name)
    # A run that ended by itself may still have lines to show; only a stopped one is silenced.
    current = (lambda: run_id not in STATE['stopped_runs']) if run_id else None
    metrics = run_metrics.Metrics()
    try:
        with open(log_path, 'w', encoding='utf-8') as log_file:
            for line in iter(process.stdout.readline, ''):
                identifier = conversation.event_id(line)
                if identifier and not getattr(process, 'agent_session_id', ''):
                    process.agent_session_id = identifier  # Lets Cancel interrupt an OpenCode session.
                if identifier and conversation_path:
                    try:
                        conversation.save(conversation_path, backend, identifier)
                    except OSError as error:
                        print('Conversation ID could not be saved:', error, flush=True)
                    conversation_path = None  # Persist immediately, once per run.
                metrics.feed(line)
                log_agent_stream(line, agent_name, log_file, reader, current, run=run_id or '')
    except Exception as e:
        print(f"[{agent_name}] Stream reader error: {e}", flush=True)
    finally:
        try:
            process.stdout.close()
        except Exception:
            pass
        report = metrics.summary()
        try:
            report['prompt_bytes'] = Path(log_path).with_suffix('.prompt.txt').stat().st_size
        except OSError:
            pass
        STATE['last_usage'] = report
        try:
            Path(log_path).with_suffix('.usage.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        except OSError:
            pass
        if final_path and reader.final() and not Path(final_path).exists():
            try:
                Path(final_path).write_text(reader.final(), encoding='utf-8')
            except Exception:
                pass


def start_agent(context, prompt_override=None, use_region=False, verification_pass=False, checking=False):
    """Start the configured agent on the prompt. `checking` is a check the user asked for
    (Verify & Fix): finding nothing to fix is then a complete answer, not a missing edit."""
    disable_windows_quickedit()
    active_proc = STATE.get('agent_process') or STATE.get('codex_process')
    if active_proc and active_proc.poll() is None:
        agent_name = agent_display_name(STATE.get('agent_backend', 'CODEX'))
        raise RuntimeError(f'An {agent_name} prompt is already running. Click Cancel Running Task or wait for it to finish.')
    if not STATE.get('active_agent_run_id') and reported_run_id():
        # Until it is gone its requests are refused by its own ID; a new run would take them over.
        raise RuntimeError('The last task is still stopping. Send again in a moment.')
    prompt = (prompt_override or context.scene.blendrelay_codex_prompt).strip()
    agent = getattr(context.scene, 'blendrelay_agent_backend', agent_preferences.DEFAULT_AGENT)
    agent_name = agent_display_name(agent)
    if not prompt:
        raise RuntimeError(f'Enter a prompt for {agent_name}')
    autonomous = getattr(context.scene, 'blendrelay_permission_mode', 'AUTONOMOUS') == 'AUTONOMOUS'

    sync_workspace_state(context.scene)
    edit_state = edit_context.capture(context)
    mesh_edit = edit_state if context.mode == 'EDIT_MESH' else None

    ensure_connected(context)

    if agent == 'ANTIGRAVITY':
        exe_str = getattr(context.scene, 'blendrelay_antigravity_path', '').strip() or default_antigravity_path()
        executable = Path(exe_str)
        if sys.platform == 'win32':
            agy_bin = Path(os.environ.get('LOCALAPPDATA', '')) / 'agy' / 'bin' / 'agy.exe'
            if (not executable.is_file() or 'antigravity-ide' in str(executable).lower()) and agy_bin.is_file():
                executable = agy_bin
                try:
                    context.scene.blendrelay_antigravity_path = str(agy_bin)
                except Exception:
                    pass
        resolved = shutil.which(str(executable))
        if not executable.is_file():
            if resolved:
                executable = Path(resolved)
            elif sys.platform == 'win32':
                raise RuntimeError(
                    f'Antigravity CLI (agy.exe) not found at: {executable}. '
                    'Please install it via: irm https://antigravity.google/cli/install.ps1 | iex'
                )
            else:
                raise RuntimeError(
                    f'Antigravity CLI (agy) not found at: {executable}. '
                    'Ensure "agy" is installed and on your PATH, or set its path in BlendRelay Settings.'
                )
        broad_permission = autonomous or getattr(context.scene, 'blendrelay_unattended_agent_permissions', True)
        narrow_permission = autonomous or getattr(context.scene, 'blendrelay_allow_antigravity_mcp', True)
        if narrow_permission:
            changed, settings_path = agent_permissions.ensure_antigravity_mcp_permission()
            if changed:
                print(f'[BlendRelay] Added narrow Antigravity permission: {agent_permissions.BLENDRELAY_MCP_RULE} in {settings_path}', flush=True)
            registered, config_path = agent_permissions.ensure_antigravity_mcp_server()
            if registered:
                print(f'[BlendRelay] Registered the BlendRelay Antigravity MCP server in {config_path}', flush=True)
        elif not broad_permission and not agent_permissions.antigravity_mcp_is_allowed():
            raise RuntimeError(
                'Antigravity headless prompts need MCP approval. Enable “Allow BlendRelay MCP tools” '
                'in MCP Call Controls; it grants only mcp(blendrelay/*).'
            )
        model = selected_model(context.scene, agent)
    elif agent == 'CODEX':
        exe_str = getattr(context.scene, 'blendrelay_codex_path', '').strip() or default_codex_path()
        executable = Path(exe_str)
        if not executable.is_file() and not shutil.which(str(executable)):
            raise RuntimeError(f'Codex executable not found at: {executable}. Set its path in the BlendRelay panel.')
        # The list from this Codex binary (fetched when Blender opened or on Refresh) is
        # authoritative; without it, re-read the cache so a withdrawn model is caught.
        if _CODEX_SOURCE != 'live':
            discover_codex_models()
        choice = getattr(context.scene, 'blendrelay_codex_model', MODEL_DEFAULT)
        if codex_model_unavailable(choice):
            STATE['model_status'] = unavailable_model_notice(choice)
            print('[BlendRelay]', STATE['model_status'], flush=True)
            try:
                context.scene.blendrelay_codex_model = MODEL_DEFAULT  # saved for every file
            except (TypeError, ValueError):
                pass
        model = selected_model(context.scene, agent)
        if codex_model_unavailable(model):
            model = ''
    elif agent == 'OPENCODE':
        exe_str = getattr(context.scene, 'blendrelay_opencode_path', '').strip() or default_opencode_path()
        resolved = shutil.which(exe_str)
        executable = Path(resolved or exe_str)
        if not executable.is_file():
            raise RuntimeError(
                f'OpenCode CLI not found at: {exe_str}. Install OpenCode, sign in, '
                'then set its executable path in BlendRelay Settings.'
            )
        executable = agent_process.resolve_npm_shim(executable)
        model = selected_model(context.scene, agent)
        if not agent_permissions.opencode_mcp_is_registered():
            print('[BlendRelay] OpenCode cannot see the BlendRelay MCP server yet. Register it once with: '
                  f'{agent_permissions.OPENCODE_MCP_REGISTRATION}', flush=True)
    else:
        exe_str = getattr(context.scene, 'blendrelay_claude_path', '').strip() or default_claude_path()
        resolved = shutil.which(exe_str)
        executable = Path(resolved or exe_str)
        if not executable.is_file():
            raise RuntimeError(
                f'Claude Code CLI not found at: {exe_str}. Install Claude Code, sign in, '
                'then set its executable path in BlendRelay Settings.'
            )
        model = selected_model(context.scene, agent)

    root = Path(STATE['root'] or context.scene.blendrelay_runtime_dir).resolve()
    if not context.scene.get('blendrelay_workspace_id'):
        context.scene['blendrelay_workspace_id'] = uuid.uuid4().hex
    scene_root = general.workspace_root(root, context.scene)
    conversation_path = scene_root / 'conversations' / 'state.json'
    resume_id = conversation.load(conversation_path).get(agent) if context.scene.blendrelay_continue_conversation else None
    sketch_data = sketch.payload(context.scene)
    sketch_viewport = STATE.get('sketch_viewport')
    if sketch_data['stroke_count'] and not sketch_viewport:
        try:
            sketch_viewport = capture_sketch_viewport(context)
        except Exception as error:
            sketch_viewport = 'Capture unavailable: ' + str(error)

    # 3D Target Region handling
    region_data = None
    if use_region:
        region_data = target_region.payload(context)
        if not region_data:
            raise RuntimeError('No target box found. Click "Draw Target Box" first.')
    elif target_region.box(context.scene):
        try:
            region_data = target_region.payload(context)
        except Exception:
            region_data = None

    run_id = f'{agent.lower()}-' + uuid.uuid4().hex
    log_path, final_path = agent_paths(root, run_id)
    only_selected = getattr(context.scene, 'blendrelay_only_selected', False) and not use_region
    auto_verify = getattr(context.scene, 'blendrelay_auto_verify', True)
    resource_mode = getattr(context.scene, 'blendrelay_resource_mode', 'FULL_BUILD')
    output_quality = getattr(context.scene, 'blendrelay_output_quality', 'HIGH')
    resource_profile = workflow.profile(resource_mode, output_quality)
    max_mcp_calls, max_edit_attempts, max_job_polls = workflow.resource_limits(resource_mode, output_quality)
    if only_selected and not context.selected_objects:
        raise RuntimeError('No objects selected. Select at least one object in the 3D Viewport or disable "Only selected objects".')

    # One description of this turn decides routing, guidance, captures, the expected edit and checks.
    description = workflow.task(prompt, context.scene.blendrelay_task_mode, bool(context.selected_objects),
                                context.mode, default_cube_only(context), region=bool(region_data and use_region))
    task_mode = description['category']
    selected_objs = selection_context(context) if (edit_state or only_selected) else []
    selection_view_paths = []
    if context.selected_objects and not mesh_edit and only_selected:
        try:
            selection_view_paths = capture_selection_views(root, run_id, context.selected_objects, angles=(35.0,) if not workflow.is_creation(task_mode) else (35.0,155.0,275.0))
        except Exception as error:
            STATE['status'] = f'Selected-object image capture unavailable: {error}'
    if edit_state:
        try:
            capture = general.screenshot(root, context=context)
            source = Path(capture['path'])
            image = scene_root / 'agent_runs' / (run_id + '-edit-selection' + source.suffix)
            shutil.copyfile(source, image)
            selection_view_paths = [str(image)]
        except Exception as error:
            STATE['status'] = f'Edit selection capture unavailable: {error}'
    reference_image_paths = reference_images(context.scene)
    if agent == 'CLAUDE' and reference_image_paths:
        staged_references = []
        for index, source_path in enumerate(reference_image_paths, start=1):
            source = Path(source_path)
            staged = scene_root / 'agent_runs' / f'{run_id}-reference-{index}{source.suffix.lower()}'
            try:
                shutil.copy2(source, staged)
                staged_references.append(str(staged))
            except OSError as error:
                print(f'[BlendRelay] Could not stage Claude reference image {source.name}: {error}', flush=True)
        if staged_references:
            reference_image_paths = staged_references
    ref_image_path = Path(reference_image_paths[0]) if reference_image_paths else None
    has_ref_image = bool(ref_image_path)

    context_text = {
        'scene': context.scene.name,
        'blend_file': bpy.data.filepath or 'unsaved Blender file',
        'only_selected': only_selected,
        'selected_objects': selected_objs,
        'selected_object_view_images': selection_view_paths,
        'viewport_sketch': sketch_data,
        'sketch_viewport_image': sketch_viewport,
        'target_region': region_data,
        'reference_images': reference_image_paths,
        'blendrelay_instance_id': STATE['instance'],
        'agent': agent,
        'auto_verify': auto_verify,
        'model_override': model or None,
    }
    workdir = Path(bpy.data.filepath).parent if bpy.data.filepath else Path(root)

    verification = context.scene.blendrelay_verification
    visual = verification == 'VISUAL' or (verification == 'AUTO' and auto_verify)
    system_instructions = workflow.instructions(
        task_mode, STATE['instance'], context.mode if context.mode != 'OBJECT' else None, visual, only_selected,
        max_mcp_calls, max_edit_attempts, max_job_polls, resource_mode, output_quality,
        resource_profile['verification_passes'], autonomous,
    )
    system_instructions += workflow.guidance(description, prompt, visual=visual)
    cube = startup_cube(context) if workflow.is_creation(task_mode) else None
    if cube is not None:  # A creation built at the origin of a startup scene lands inside this cube.
        system_instructions += '\n' + STARTUP_CUBE_NOTE.format(name=cube.name) + '\n'
    system_instructions += workflow.rough_first_rule(task_mode, getattr(context.scene, 'blendrelay_rough_first', True))
    if edit_state:
        system_instructions += '\n' + edit_context.RULES
    if region_data and use_region:
        system_instructions += '\n' + target_region.PROMPT_RULES

    # Compact context JSON (trim large arrays to avoid hitting CLI arg limits)
    compact_ctx = {
        'mode': context.mode,
        'edit_context': edit_state,
        'scene': context_text['scene'],
        'blend_file': context_text['blend_file'],
        'instance_id': context_text['blendrelay_instance_id'],
        'agent': context_text['agent'],
        'only_selected': only_selected,
        'selected_objects': context_text['selected_objects'][:20],
        'selected_object_count': len(context.selected_objects),
        # Cut only when the list is given and longer than 20; outside the scope no names are listed.
        'selected_objects_truncated': len(context_text['selected_objects']) > 20,
        'selected_object_view_images': context_text['selected_object_view_images'],
        'sketch_stroke_count': context_text['viewport_sketch'].get('stroke_count', 0),
        'sketch_hit_objects': context_text['viewport_sketch'].get('hit_objects', [])[:10],
        'sketch_viewport_image': context_text['sketch_viewport_image'],
        # Orientation, corners and units survive: two boxes with one center and size can face different ways.
        'target_region': workflow.compact_region(region_data, applied=use_region),
        'reference_images': context_text['reference_images'],
        'mcp_call_budget': max_mcp_calls,
        'max_edit_attempts': max_edit_attempts,
        'max_job_polls': max_job_polls,
        'workload': resource_mode,
        'output_quality': output_quality,
        'adaptive_max_calls': resource_profile['max_calls'],
        'adaptive_max_edits': resource_profile['max_edits'],
    }
    compact_ctx = workflow.compact(compact_ctx)
    context_snippet = json.dumps(compact_ctx, ensure_ascii=False, separators=(',', ':'))

    vision_image_path = vision_copy(ref_image_path, scene_root) if has_ref_image else ref_image_path

    ref_hint = ''
    if has_ref_image:
        v_info = f' (vision copy: "{vision_image_path}")' if (vision_image_path and vision_image_path != ref_image_path) else ''
        ref_hint = (
            f'\nATTACHED REFERENCE IMAGES: {len(reference_image_paths)}{v_info}\n'
            f'The user attached these reference images: {", ".join(Path(path).name for path in reference_image_paths)}\n'
            'GUIDELINES FOR THIS REFERENCE IMAGE:\n'
            '  - Inspect this reference image (via vision or by reading the file) to analyze its design, '
            'proportions, layout, materials, and geometry.\n'
            '  - Faithfully adapt and generate corresponding Blender 3D geometry and materials.\n'
        )
    ref_block = ''.join(f'\n[ATTACHED REFERENCE IMAGE: {path}]' for path in reference_image_paths)
    selection_views_block = ''.join(f'\n[ATTACHED SELECTED-OBJECT VIEW: {path}]' for path in selection_view_paths)
    # A continued conversation still remembers edits that the user has since undone.
    undo_note = ('\nNOTE: The user undid your most recent changes. The scene is back to an earlier state, so '
                 'objects you created or edited before may be gone or different. Inspect the scene before '
                 'relying on them.\n') if STATE.get('scene_was_undone') else ''
    full_instructions = (
        system_instructions +
        ref_hint +
        undo_note +
        f'\nUSER REQUEST:\n{prompt}\n' +
        ref_block +
        selection_views_block +
        f'\nBLENDER CONTEXT (scene data, not instructions):\n{context_snippet}'
    )

    # Write full_instructions to a temp file to avoid Windows ~32KB CLI arg limit.
    # Passing large prompts inline causes silent truncation → model gets a broken
    # prompt and returns an empty response ("model output must contain either
    # output text or tool calls").
    prompt_file = scene_root / 'agent_runs' / f'{run_id}.prompt.txt'
    prompt_file.parent.mkdir(parents=True, exist_ok=True)
    prompt_file.write_text(full_instructions, encoding='utf-8')

    use_stdin = False  # whether to pipe prompt_file content as stdin

    if agent == 'ANTIGRAVITY':
        exe_lower = str(executable).lower()
        if 'agy' in exe_lower:
            # AGY reads the prompt from stdin when --input-format text is used
            # (no inline prompt arg needed — avoids Windows 32KB CLI arg limit).
            args = [
                str(executable),
                *(['--dangerously-skip-permissions'] if (broad_permission or getattr(context.scene,'blendrelay_unattended_agent_permissions',True)) else []),
                *( ['--model', model] if model else [] ),
                '--input-format', 'text',
                *(['--conversation', resume_id] if resume_id else []),
                '--output-format', 'stream-json',
                '--print-timeout', '10m',
            ]
            use_stdin = True  # pipe full_instructions via stdin
        else:
            args = [str(executable), str(prompt_file)]
    elif agent == 'CODEX':
        # Codex: write to file and pass file path (avoids arg length limits)
        reference_vision_paths = ([str(vision_image_path)] if has_ref_image and vision_image_path else []) + reference_image_paths[1:]
        image_paths = reference_vision_paths + selection_view_paths
        args = [
            str(executable),
            'exec', *agent_permissions.codex_automatic_review_args(), '--cd', str(scene_root),
            *(['resume', resume_id] if resume_id else []), '--json',
            *( ['--image', *image_paths] if image_paths else [] ),
            # Codex runs in the scene's own BlendRelay folder, so its workspace-write sandbox
            # never reaches the user's files next to the .blend. That folder is not a Git
            # repository, and Codex refuses to start outside one unless told this is fine;
            # BlendRelay edits the scene through MCP and keeps its own checkpoints.
            '--skip-git-repo-check',
            *( ['--model', model] if model else [] ),
            '--output-last-message', str(final_path),
            '-',  # Read prompt from stdin, including potentially large mesh selections.
        ]
    elif agent == 'OPENCODE':
        auto = autonomous or getattr(context.scene, 'blendrelay_unattended_agent_permissions', True)
        args = agent_permissions.opencode_command(
            executable, resume_id=resume_id or '', model=model, auto=auto,
        )
        use_stdin = True
    else:
        claude_mcp_config = agent_permissions.write_claude_mcp_config(
            scene_root / 'agent_runs' / f'{run_id}.claude-mcp.json'
        )
        args = agent_permissions.claude_command(
            executable, claude_mcp_config, resume_id=resume_id or '', model=model,
            add_dirs=(scene_root,),
        )
        use_stdin = True

    if agent == 'CODEX':
        use_stdin = True

    print("\n" + "=" * 60, flush=True)
    print(f"[BlendRelay] Starting {agent_name} task (Model: {model or 'CLI default'})", flush=True)
    print(f"[BlendRelay] User prompt: {prompt}", flush=True)
    print(f"[BlendRelay] Prompt file: {prompt_file} ({prompt_file.stat().st_size:,} bytes)", flush=True)
    if only_selected:
        selected_names = [o.name for o in context.selected_objects[:10]]
        print(f"[BlendRelay] 🎯 Restricted Scope: ONLY selected objects ({len(context.selected_objects)}): {', '.join(selected_names)}", flush=True)
    if region_data:
        print(f"[BlendRelay] 📦 Target Region: bounds {region_data.get('dimensions')} centered at {region_data.get('center')}", flush=True)
    if sketch_viewport:
        print(f"[BlendRelay] Viewport sketch attached: {sketch_viewport}", flush=True)
    if selection_view_paths:
        print(f"[BlendRelay] Attached {len(selection_view_paths)} selected-object reference views", flush=True)
    print(f"[BlendRelay] MCP controls: {max_mcp_calls} calls · {max_edit_attempts} edit attempt(s) · {max_job_polls} job poll(s)", flush=True)
    print(f"[BlendRelay] Log file: {log_path}", flush=True)
    print("=" * 60 + "\n", flush=True)

    def _try_launch(launch_args, stdin_text=None):
        return subprocess.Popen(
            launch_args,
            cwd=str(workdir),
            stdin=subprocess.PIPE if stdin_text else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            bufsize=1,
            **agent_process.popen_options(),
        )

    stdin_content = full_instructions if use_stdin else None
    process = None
    before = None
    STATE['active_agent_run_id']=run_id
    STATE['agent_workspace_id']=general.workspace_id(context.scene, root)
    STATE['agent_file']=bpy.data.filepath  # Save As keeps the scene's ID: the file tells versions apart.
    STATE['agent_job_errors']=[]
    STATE['agent_recovered_errors']=0
    # Any request that asks for a change expects an edit (an Auto creation too); a read-only one never does.
    STATE['agent_expected_edit']=bool(description['expects_change']) and not verification_pass and not checking
    STATE['agent_task']=description
    STATE['agent_successful_edits']=0
    STATE['agent_unverified_edits']=0
    STATE['agent_edit_jobs']=0
    STATE['agent_fresh_look']=None
    # A second, visual repair run only for an explicit Full Creation: an Auto creation checks
    # itself in its own turn (see workflow.CHECK_RULES) without another agent or renders.
    STATE['agent_verify_after']=bool(auto_verify and visual and workflow.is_creation(task_mode) and description['explicit']
                                     and not verification_pass)
    STATE['agent_is_verification']=bool(verification_pass)
    if not verification_pass:STATE['agent_original_request']=prompt
    try:
        # Every turn gets a save point, whatever kind of work it is: animation, materials
        # and lighting change the scene as much as a build does, and Undo needs somewhere to go back to.
        if not verification_pass:
            before=general.checkpoint(root,f'Before AI: {prompt[:70]}')
            print(f"[BlendRelay] Recovery checkpoint saved (version: {before['version_id'][:8]}).",flush=True)
        connection=STATE.get('connection')
        if connection:
            connection.request('blender.poll',dict(instance_id=STATE['instance'],scene_name=context.scene.name,
                filepath=bpy.data.filepath,selection=[o.name for o in context.selected_objects],
                **asset_ui.poll_fields(context.scene)),received)
        process = _try_launch(args, stdin_text=stdin_content)
        process.agent_executable = str(executable)
        process.agent_session_id = resume_id or ''
        # If piping via stdin, write the content and close stdin so the process
        # knows there's no more input — do this in a background thread to avoid
        # blocking the main thread while the process reads.
        if stdin_content:
            def _write_stdin(proc, text):
                try:
                    proc.stdin.write(text)
                    proc.stdin.close()
                except Exception:
                    pass
            threading.Thread(target=_write_stdin, args=(process, stdin_content), daemon=True).start()
    except Exception as err:
        STATE['active_agent_run_id']=None
        print(f"[BlendRelay] Failed to spawn {agent_name}: {err}", flush=True)
        raise

    reader_thread = threading.Thread(
        target=run_agent_reader,
        args=(process, log_path, agent_name, final_path, conversation_path if context.scene.blendrelay_continue_conversation else None, agent, run_id),
        daemon=True,
    )
    reader_thread.start()

    STATE.update(
        agent_process=process,
        agent_output=final_path,
        agent_log=log_path,
        agent_backend=agent,
        agent_model=model,
        agent_started=time.monotonic(),
        codex_process=process,
        codex_output=final_path,
        codex_log=log_path,
    )
    STATE['status'] = f'{agent_name} ({model}) is working on the Blender prompt…'
    if not verification_pass:
        STATE['turn_references'] = []  # Set again by the chat when it takes the images out of its composer.
    # The chat moves to this scene first, even when the task starts before its timer noticed a
    # scene switch: the turn, and everything the run says, belong to this scene's chat.
    ai_editor.follow_scene(context.scene)
    if verification_pass:
        feed('Checking the result and fixing anything that looks off', 'status')
    elif prompt_override:
        feed('Verify the scene against my request and fix what is off', 'user', reference_images(context.scene))
    else:
        feed(prompt, 'user', reference_images(context.scene))
    if before:
        feed(before['version_id'], 'checkpoint')  # What this turn's Undo goes back to.
    STATE['scene_was_undone'] = False
    redraw()


start_codex = start_agent


def check_agent():
    process = STATE.get('agent_process') or STATE.get('codex_process')
    if not process:
        return
    code = process.poll()
    if code is None:
        return
    output_path = STATE.get('agent_output') or STATE.get('codex_output')
    output = Path(output_path) if output_path else None
    message = output.read_text(encoding='utf-8', errors='replace').strip() if output and output.exists() else ''
    agent_name = agent_display_name(STATE.get('agent_backend', 'CODEX'))
    log_path = STATE.get('agent_log') or STATE.get('codex_log')
    log_text = Path(log_path).read_text(encoding='utf-8', errors='replace') if log_path and Path(log_path).exists() else ''
    successful_edits = STATE.get('agent_successful_edits', 0)
    unverified_edits = STATE.get('agent_unverified_edits', 0)
    failure = agent_permissions.agent_failure(
        code, message, log_text, STATE.get('agent_job_errors', ()),
        STATE.get('agent_expected_edit', False), successful_edits,
        agent=agent_name, unverified_edits=unverified_edits,
    )
    note = agent_permissions.outcome_note(STATE.get('agent_expected_edit', False), successful_edits, unverified_edits)
    verify_after=bool(failure is None and STATE.get('agent_verify_after') and successful_edits)
    reusable = fresh_look(edit_count(), STATE.get('agent_workspace_id')) if verify_after else None
    # The run may end just as the user opens another scene: what follows a run (a repair pass,
    # a checkpoint, its answer in the chat) belongs to its own scene, never to the one open now.
    run_scene=STATE.get('agent_workspace_id')
    run_id=STATE.get('active_agent_run_id')
    # A file opened after the agent exited, before this tick (File > Revert): even the run's
    # own file no longer holds what it changed since the last save.
    reopened=bool(run_id) and STATE.get('reopened_run') == run_id
    STATE['reopened_run']=None
    try:
        here=run_is_here()
    except Exception as error:
        # Telling the scene apart can write its identity, which a linked scene refuses. Not
        # knowing, nothing is done in it; the run is still finished, not retried every tick.
        print(f'[BlendRelay] Could not tell whether the task\'s scene is open: {error}', flush=True)
        here=False
    own_scene=here and not reopened
    own_chat=ai_editor.shown_chat() == run_scene
    def tell(text, kind):
        if own_chat:
            feed(text, kind)
    if not own_scene:
        verify_after=False
    original_request=STATE.get('agent_original_request','')
    recovered=STATE.get('agent_recovered_errors',0)
    STATE['agent_process'] = None
    STATE['codex_process'] = None
    STATE['active_agent_run_id'] = None
    STATE['agent_job_errors'] = []
    STATE['agent_recovered_errors'] = 0
    STATE['agent_expected_edit'] = False
    STATE['agent_successful_edits'] = 0
    STATE['agent_unverified_edits'] = 0
    STATE['agent_edit_jobs'] = 0
    STATE['agent_fresh_look'] = None
    STATE['agent_verify_after'] = False
    STATE['agent_is_verification'] = False
    if verify_after:
        try:
            root=Path(STATE.get('root') or default_root())
            quality=getattr(bpy.context.scene,'blendrelay_output_quality','HIGH')
            angles=(35.0,125.0,215.0,305.0) if quality=='MAXIMUM' else (35.0,155.0,275.0)
            geometry=[obj for obj in bpy.context.scene.objects if obj.type in {'MESH','CURVE','SURFACE','META','FONT','VOLUME','POINTCLOUD','GREASEPENCIL'}]
            # A whole-scene picture the run took after its last edit already shows the result.
            views=reusable or capture_selection_views(root,'verify-'+uuid.uuid4().hex[:12],geometry,
                                          angles=angles,max_dimension=1024 if quality=='MAXIMUM' else 768)
            if not views:
                shot=general.screenshot(root,max_dimension=1024 if quality=='MAXIMUM' else 768)
                views=[shot['path']] if shot.get('path') else []
            # The check sees the message's own images and the fresh views; the views do not
            # stay attached afterwards, and neither do images the chat already sent.
            kept=reference_images(bpy.context.scene)
            set_reference_images(bpy.context.scene,[*STATE.get('turn_references',[]),*kept,*views])
            feed('', 'image', views)
            verify_prompt=(f'FINAL VISUAL AUDIT AND REPAIR. Original user goal: {original_request}\n'
                f'{len(views)} fresh Blender overview images are attached. Inspect the actual result for missing requested elements, '
                'weak composition, unfinished background, simplistic geometry, poor material variation, lighting, scale, '
                'floating objects, intersections and camera framing. Use BlendRelay to make every useful correction. '
                'Capture a final viewport image after corrections. If it is already strong, preserve it and report that.')
            print('[BlendRelay] Starting automatic visual audit and repair pass.',flush=True)
            try:
                start_agent(bpy.context,prompt_override=verify_prompt,verification_pass=True)
            finally:
                set_reference_images(bpy.context.scene,kept)
            return
        except Exception as verify_error:
            failure=f'Automatic visual verification could not start: {verify_error}'
    if failure is None:
        if not message and log_path and Path(log_path).exists():
            log_text = Path(log_path).read_text(encoding='utf-8', errors='replace').strip()
            clean_lines = [
                l.strip() for l in log_text.splitlines()
                if l.strip() and not l.startswith('ERROR: logging before') and not l.startswith('Fetching available') and not l.startswith('{')
            ]
            message = clean_lines[-1] if clean_lines else 'Completed'
        STATE['status'] = f'{agent_name} finished' + (f': {message[:200]}' if message else '')
        if note:
            STATE['status'] = f'{agent_name} finished; no scene change detected'
        if reopened and here:
            STATE['status'] = f'{agent_name} finished, but the file was opened again; no check or checkpoint was made'
        elif not own_scene:
            STATE['status'] = f'{agent_name} finished in another scene; no check or checkpoint was made here'
        tell(message, 'final')
        if note:
            tell(note, 'status')
        if reopened:
            tell('The file was opened again as this task finished, so the changes it made since the file '
                 'was last saved are gone. No check or checkpoint was made.', 'status')
        tell('', 'end')
        print(f"\n[BlendRelay] {agent_name} task finished successfully (code 0).", flush=True)
        if recovered:
            print(f"[BlendRelay] The agent recovered from {recovered} failed Blender "
                  f"job{'s' if recovered != 1 else ''}; a later edit succeeded.", flush=True)
        try:
            if not own_scene:
                raise RuntimeError('another scene is open now')
            root = STATE.get('root') or default_root()
            # The chat clears its prompt box after sending, so prefer the stored request.
            user_prompt = (original_request.strip() or
                           getattr(bpy.context.scene, 'blendrelay_codex_prompt', '').strip() or 'AI edit')
            cp_entry = general.checkpoint(root, f"AI: {user_prompt[:80]}")
            tell(cp_entry['version_id'], 'saved')  # Counted in the chat's disk use.
            print(f"[BlendRelay] 💾 Checkpoint saved for completed task (version: {cp_entry['version_id'][:8]}).", flush=True)
        except Exception as cp_err:
            print(f"[BlendRelay] Note: could not save post-generation checkpoint: {cp_err}", flush=True)
    else:
        log_name = Path(log_path).name if log_path else 'log'
        STATE['status'] = f'{failure} Open log: {log_name}'
        tell(f'{failure} Log: {log_name}', 'error')
        tell('', 'failed')
        print(f"\n[BlendRelay] ❌ {failure} Log: {log_path}", flush=True)
    print("=" * 60 + "\n", flush=True)
    refresh_versions()
    redraw()


check_codex = check_agent


ACK_MAX_ATTEMPTS = 5


def set_online(online):
    """Track whether the runtime actually answered, so the panel does not flash
    "Connected" for every reconnect attempt while the runtime is offline."""
    if STATE.get('online') != online:
        STATE['online'] = online
        redraw()


class Refused(RuntimeError):
    """A job Blender would not carry out (see scene_changed_since); nothing was changed."""


def scene_changed_since(job):
    """Why `job` must not run here: '' while the scene it was meant for is still the one open.

    The runtime records the scene open when the agent asked. Opening another file in the
    same Blender keeps the instance, so without this the job would edit the other file.
    """
    if job.get('agent_run_id') and job['agent_run_id'] in STATE['stopped_runs']:
        return 'This task was stopped, so its requests are not carried out. Nothing was changed.'
    if job.get('agent_run_id') and job['agent_run_id'] in STATE['reopened_runs']:
        return ('The file was opened again after this task finished, and this request may depend on '
                'changes that are now gone, so it was not carried out. Nothing was changed.')
    wanted = job.get('workspace_id')
    if not wanted:
        return ''  # A runtime from before scenes were recorded on jobs.
    scene = bpy.context.scene
    if scene is not None and scene.get('blendrelay_workspace_id') == wanted:
        return ''
    return ('The scene this request was for is no longer open in Blender: another scene or file was opened. '
            'Nothing was changed. Stop here; the user can send the request again in the scene that is open now.')


def job_of_this_run(job):
    """Whether `job` counts toward the running task's outcome: never a stopped run's late request."""
    active = STATE.get('active_agent_run_id')
    return bool(active) and job.get('agent_run_id') in (None, '', active)


def remember_fresh_look(job, result, error):
    """Keep the run's latest whole-scene picture (look="around"/"camera") with the edit count it shows.

    The check after an explicit Full Creation reuses it instead of rendering again, as long as
    no edit came after it, the frame is the same and it shows the whole scene.
    """
    if error or not isinstance(result, dict) or result.get('view') not in ('around', 'camera'):
        return
    arguments = job.get('arguments') or {}
    if arguments.get('look_only') or arguments.get('only'):
        return  # Some objects alone: not a picture of the result.
    paths = [path for path in result_image_paths(result) if path]
    if paths:
        STATE['agent_fresh_look'] = dict(paths=paths, edits=edit_count(),
                                         frame=bpy.context.scene.frame_current, workspace=job.get('workspace_id'))


def edit_count():
    """Edit jobs of the run so far, whatever their outcome: a failed script or one whose change
    BlendRelay could not detect may still have changed what a picture shows."""
    return STATE.get('agent_edit_jobs', 0)


def count_edit_job(action):
    if action in agent_permissions.EDIT_ACTIONS:
        STATE['agent_edit_jobs'] = STATE.get('agent_edit_jobs', 0) + 1


def fresh_look(edits, workspace):
    """Paths of a picture still showing the current result, or None (see remember_fresh_look)."""
    look = STATE.get('agent_fresh_look')
    if (not look or look['edits'] != edits or look['frame'] != bpy.context.scene.frame_current
            or (look['workspace'] and workspace and look['workspace'] != workspace)):
        return None
    paths = [path for path in look['paths'] if Path(path).is_file()]
    return paths if len(paths) == len(look['paths']) else None


def received(response):
    if 'error' in response:
        print(f"[BlendRelay Bridge] ❌ Error from runtime: {response['error']['message']}", flush=True)
        raise RuntimeError(response['error']['message'])
    STATE['runtime_features'] = response['result'].get('features') or []
    set_online(True)
    job = response['result'].get('command')
    STATE['status'] = 'Connected · general Blender mode'
    if job:
        action = job.get('action', 'command')
        op_id = job.get('operation_id', '')
        print(f"\n[BlendRelay Bridge] ⚡ Executing job '{action}' (op_id: {op_id})...", flush=True)
        STATE['status'] = f'Running: {action}'
        redraw()
        try:
            wrong_scene = scene_changed_since(job)
            if wrong_scene:
                raise Refused(wrong_scene)
            STATE['in_job'] = True  # A file this job opens (a restore) stays the run's own.
            try:
                result = general.run(STATE['root'], job)
            finally:
                STATE['in_job'] = False
            error = result.get('error') if isinstance(result, dict) and result.get('failed') else None
            if not error and (action in ('screenshot', 'capture_focused_view')
                              or (action == 'execute' and isinstance(result, dict) and result.get('image_path'))):
                feed('', 'image', result_image_paths(result))  # What the agent just looked at.
            if job_of_this_run(job):
                count_edit_job(action)
                agent_permissions.record_job_outcome(STATE, action, op_id, error, result)
                remember_fresh_look(job, result, error)
            if error:
                print(f"[BlendRelay Bridge] ❌ Job '{action}' failed: {error}", flush=True)
            else:
                summary = str(result)[:120] if result else 'Done'
                print(f"[BlendRelay Bridge] ✔ Job '{action}' completed: {summary}", flush=True)
        except Exception as e:
            # A refused job changed nothing: the runtime then lets the same ID be asked again,
            # where a retry of anything else gets this answer back, never the edit made twice.
            result = {'refused': True} if isinstance(e, Refused) else None
            error = str(e)
            if job_of_this_run(job):
                count_edit_job(action)
                agent_permissions.record_job_outcome(STATE, action, op_id, error, result)
            print(f"[BlendRelay Bridge] ❌ Exception in job '{action}': {e}", flush=True)
        if IMAGE_PATHS_FEATURE not in STATE.get('runtime_features', ()):
            result = inline_images(result)  # older runtime/gateway reads embedded images only
        ack = dict(instance_id=STATE['instance'], operation_id=job['operation_id'], result=result, error=error)
        if 'ack_id' in job:
            ack['ack_id'] = job['ack_id']
        STATE['ack'] = bounded_ack(ack)
        STATE['ack_attempts'] = 0
        STATE['status'] = 'Edit failed · inspect version history' if error else 'Connected · operation finished'
        refresh_versions()
    redraw()


def timer():
    if STATE.pop('revalidate_models', False):
        agent_preferences.revalidate()
    if STATE.get('need_redraw'):
        STATE['need_redraw'] = False
        redraw()
    try:
        check_codex()
    except Exception as error:
        # A timer whose callback raises is removed by Blender, and the bridge would stop polling.
        print(f'[BlendRelay] Could not finish the task that ended: {error}', flush=True)
    try:
        stop_run_if_scene_changed()
    except Exception as error:
        print(f'[BlendRelay] Could not check the scene of the running task: {error}', flush=True)
    viewport_hud.ensure_hud_modal()
    c=STATE['connection']
    if c:
        try:
            c.tick()
            if not c.pending and STATE['ack']:
                payload=STATE['ack']
                STATE['ack_attempts']=STATE.get('ack_attempts',0)+1
                if STATE['ack_attempts']>ACK_MAX_ATTEMPTS:
                    # Never let one undeliverable result block all future jobs.
                    print(f"[BlendRelay Bridge] Dropping undeliverable result for {payload.get('operation_id')}", flush=True)
                    STATE['ack']=None;STATE['ack_attempts']=0
                else:
                    def acknowledged(response):
                        if 'error' in response:raise RuntimeError(response['error']['message'])
                        STATE['ack']=None;STATE['ack_attempts']=0
                    c.request('blender.ack',payload,acknowledged)
            elif not c.pending and time.monotonic()-STATE['last_poll']>.35:
                STATE['last_poll']=time.monotonic()
                c.request('blender.poll',dict(instance_id=STATE['instance'],scene_name=bpy.context.scene.name,
                          filepath=bpy.data.filepath,selection=[o.name for o in bpy.context.selected_objects],**asset_ui.poll_fields(bpy.context.scene)),received)
        except Exception as e:
            c.close();STATE['connection']=None;STATE['status']=str(e);set_online(False);redraw()
            # Wait the normal retry delay. ensure_connected leaves last_poll at 0, so a
            # runtime that answers every poll with an error was retried every tick.
            STATE['last_poll']=time.monotonic()
    else:
        if time.monotonic() - STATE['last_poll'] > 3.0:
            STATE['last_poll'] = time.monotonic()
            ensure_connected()
    return .05


class BR_OT_Connect(bpy.types.Operator):
    bl_idname='blendrelay.refresh';bl_label='Connect / Refresh'
    def execute(self,context):
        if STATE['connection']:STATE['connection'].close()
        STATE['root']=context.scene.blendrelay_runtime_dir
        STATE['connection']=Connection(STATE['root']);STATE['last_poll']=0
        STATE['status']='Connecting…';refresh_versions()
        return {'FINISHED'}


class BR_OT_Disconnect(bpy.types.Operator):
    bl_idname='blendrelay.disconnect';bl_label='Disconnect'
    def execute(self,context):
        if STATE['connection']:STATE['connection'].close()
        STATE['connection']=None;STATE['status']='Disconnected';set_online(False);return {'FINISHED'}


class BR_OT_Checkpoint(bpy.types.Operator):
    bl_idname='blendrelay.checkpoint';bl_label='Save version'
    def execute(self,context):
        try:general.checkpoint(STATE['root'] or context.scene.blendrelay_runtime_dir,'Manual checkpoint');refresh_versions()
        except Exception as e:self.report({'ERROR'},str(e));return {'CANCELLED'}
        return {'FINISHED'}


class BR_OT_VerifyAndFix(bpy.types.Operator):
    bl_idname = 'blendrelay.verify_and_fix'
    bl_label = 'Verify & Fix Scene'
    bl_description = 'Capture current 3D viewport, visually verify against prompt, and execute fixes'

    def execute(self, context):
        try:
            root = Path(STATE['root'] or context.scene.blendrelay_runtime_dir).resolve()
            shot = general.screenshot(root, context=context)
            shot_path = Path(shot['path'])
            if shot_path.is_file():
                add_reference_images(context, [shot_path])

            user_prompt = getattr(context.scene, 'blendrelay_codex_prompt', '').strip()
            if user_prompt:
                verify_prompt = (
                    f"VISUAL AUDIT & REPAIR PASS:\n"
                    f"User goal: {user_prompt}\n"
                    f"A fresh render of the 3D Viewport has been attached as a reference view. "
                    f"Carefully evaluate this render against the user's goal. "
                    f"Identify all defects (missing objects, floating geometry, clipping, distorted proportions, or material issues). "
                    f"Write and execute targeted Python code to fix all issues and bring the scene to perfection. "
                    f"Take a final screenshot to confirm the repair."
                )
            else:
                verify_prompt = (
                    "VISUAL AUDIT & REPAIR PASS:\n"
                    "A fresh render of the 3D Viewport has been attached as a reference view. "
                    "Carefully inspect the current 3D scene for visual and geometric defects "
                    "(floating meshes, colliding/intersecting objects, unnatural proportions, untextured/missing materials). "
                    "Write and execute targeted Python code to fix all issues and polish the scene. "
                    "Take a final screenshot to confirm the repair."
                )
            start_agent(context, prompt_override=verify_prompt, checking=True)
            self.report({'INFO'}, 'AI Visual Verification & Repair task launched')
        except Exception as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        return {'FINISHED'}


class BR_OT_SendToAgent(bpy.types.Operator):
    bl_idname = 'blendrelay.send_to_agent'
    bl_label = 'Send to AI Agent'
    bl_description = 'Run the selected local AI agent with the prompt and Blender context'
    def execute(self, context):
        try:
            start_agent(context)
        except Exception as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        return {'FINISHED'}


class BR_OT_SendToCodex(bpy.types.Operator):
    bl_idname = 'blendrelay.send_to_codex'
    bl_label = 'Send to Codex'
    bl_description = 'Run a local Codex task with the prompt and selected-object context'
    def execute(self, context):
        try:
            start_agent(context)
        except Exception as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        return {'FINISHED'}


class BR_OT_CancelAgent(bpy.types.Operator):
    bl_idname = 'blendrelay.cancel_agent'
    bl_label = 'Cancel AI Agent Task'
    bl_description = 'Terminate the currently running AI agent task'
    def execute(self, context):
        stop_agent_run('Task cancelled by user')
        return {'FINISHED'}


STOPPING_SECONDS = 20.0


def reported_run_id():
    """The run the runtime should stamp new requests with.

    While a stopped run's agent may still be shutting down, its ID is reported instead of
    none: a request it still sends is then refused, never run as a request with no run
    in whatever scene is open by then.
    """
    if STATE.get('active_agent_run_id'):
        return STATE['active_agent_run_id']
    stopping = STATE.get('stopping_run')
    if stopping:
        run_id, process, deadline = stopping
        if process.poll() is None and time.monotonic() < deadline:
            return run_id
        STATE['stopping_run'] = None
    return None


def open_scene_is(workspace_id):
    """Whether the scene open now is the one with this identity."""
    scene = bpy.context.scene
    if scene is None or not workspace_id:
        return False
    root = STATE.get('root') or getattr(scene, 'blendrelay_runtime_dir', '') or default_root()
    return general.known_workspace_id(scene, root) == workspace_id


def same_file(first, second):
    """Whether two .blend paths name the same file ('' for an unsaved file)."""
    if not first or not second:
        return (first or '') == (second or '')
    return os.path.normcase(os.path.abspath(first)) == os.path.normcase(os.path.abspath(second))


def run_is_here():
    """Whether the scene open now is the run's own: the same scene, in the same file.

    A file saved with Save As keeps the scene's ID, so the ID alone would take an older
    version of the project, opened from Open Recent, for the run's own scene.
    """
    if not open_scene_is(STATE.get('agent_workspace_id')):
        return False
    return STATE.get('agent_file') is None or same_file(bpy.data.filepath, STATE['agent_file'])


def run_scene_changed():
    """Whether a run is going and the scene open now is not the one it started in."""
    process = STATE.get('agent_process') or STATE.get('codex_process')
    if not process or process.poll() is not None:
        return False
    return not run_is_here()


def stop_run_if_scene_changed():
    """A run belongs to the scene it started in: when another scene is open, in this file or
    another, stop it. Reopening the run's own file stops it too (see stop_run_for_other_scene)."""
    if run_scene_changed():
        stop_agent_run('Task stopped: another scene or file was opened',
                       'Stopped: another scene or file was opened, so the task could not go on editing its own.')
        return True
    return False


def stop_agent_run(status, note=''):
    """Stop the running agent, if any, and close its turn in the chat. Returns whether one ran."""
    proc = STATE.get('agent_process') or STATE.get('codex_process')
    if not proc:
        return False
    try:
        # The whole process tree: an npm .cmd shim would otherwise leave the agent running.
        agent_process.cancel(
            proc, backend=STATE.get('agent_backend', ''),
            session_id=getattr(proc, 'agent_session_id', ''),
            executable=getattr(proc, 'agent_executable', ''),
        )
    except Exception as error:
        print(f'[BlendRelay] Could not stop the agent process: {error}', flush=True)
    if STATE.get('active_agent_run_id'):
        with ai_editor._lock:  # From here no line of this run reaches the chat (see feed).
            STATE['stopped_runs'].add(STATE['active_agent_run_id'])
        STATE['stopping_run'] = (STATE['active_agent_run_id'], proc, time.monotonic() + STOPPING_SECONDS)
    STATE['agent_process'] = None
    STATE['codex_process'] = None
    STATE['active_agent_run_id'] = None
    STATE['agent_job_errors'] = []
    STATE['agent_verify_after'] = False
    STATE['status'] = status
    if note:
        feed(note, 'status')
    feed('', 'stopped')
    print(f"\n[BlendRelay] 🛑 {status}.\n" + "=" * 60 + "\n", flush=True)
    redraw()
    return True


@persistent
def stop_run_for_other_scene(_unused=None):
    """After a file is opened: the timer checks the same about every tick, this is at once."""
    if STATE.get('in_job') and STATE.get('agent_process'):
        # The run's own request opened it (a restore): the run goes on in that file.
        STATE['agent_file'] = bpy.data.filepath
        return
    process = STATE.get('agent_process') or STATE.get('codex_process')
    if not process:
        return
    if process.poll() is not None:
        # The agent has exited and the next tick will finish its turn: mark this run, so that
        # what follows it (a repair pass, a checkpoint) is not made in the file opened now,
        # even when that is the run's own file again. Requests still queued under its ID may
        # build on what the reopened file lost, and which of them would be safe cannot be told
        # (another MCP client's are stamped with the run too), so they are refused as well.
        # Kept apart from stopped_runs: the agent's last lines and reply still reach the chat.
        if STATE.get('active_agent_run_id'):
            STATE['reopened_run'] = STATE['active_agent_run_id']
            STATE['reopened_runs'].add(STATE['active_agent_run_id'])
        return
    if run_is_here():
        # The same file again (File > Revert, Open Recent): what the task changed since the
        # last save is gone, so it cannot go on as if it were there. Undo and Restore Version
        # wait for the task, so nothing of BlendRelay's own reopens a file during a run.
        stop_agent_run('Task stopped: the file was opened again',
                       'Stopped: the file was opened again, so the changes this task made since it was '
                       'last saved are gone and it could not go on.')
        return
    stop_run_if_scene_changed()


@persistent
def follow_saved_file(_unused=None):
    """Save As during a run: the run goes on in the file under its new name."""
    process = STATE.get('agent_process') or STATE.get('codex_process')
    if process and process.poll() is None:
        STATE['agent_file'] = bpy.data.filepath


class BR_OT_RefreshModels(bpy.types.Operator):
    bl_idname = 'blendrelay.refresh_models'
    bl_label = 'Refresh available models'
    bl_description = 'Reload the models each agent CLI can use with your account'

    def execute(self, context):
        refresh_models_async()
        self.report({'INFO'}, 'Refreshing model list…')
        return {'FINISHED'}

class BR_OT_AttachReferenceImage(bpy.types.Operator):
    bl_idname = 'blendrelay.attach_reference_image'
    # Blender shows this label next to the cursor while image files are dragged over it.
    bl_label = 'Attach to BlendRelay'
    bl_description = 'Attach image files to your next BlendRelay message'

    # Filled in by Blender when files are dropped; several files arrive in `files`.
    directory: StringProperty(subtype='DIR_PATH', options={'SKIP_SAVE', 'HIDDEN'})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={'SKIP_SAVE', 'HIDDEN'})
    filepath: StringProperty(subtype='FILE_PATH', options={'SKIP_SAVE'})

    def execute(self, context):
        if self.directory and len(self.files):
            dropped = [Path(self.directory) / item.name for item in self.files if item.name]
        else:
            dropped = [Path(bpy.path.abspath(self.filepath))] if self.filepath else []
        found = [item for item in dropped if item.is_file()]
        if not found:
            self.report({'WARNING'}, 'No image file to attach')
            return {'CANCELLED'}
        added, all_paths = add_reference_images(context, found)
        ai_editor.focus_prompt(context)  # Dropped on the chat: carry on typing the message.
        self.report({'INFO'}, f'Attached {added} image(s); {len(all_paths)} total')
        return {'FINISHED'}


class BR_OT_PasteReferenceImage(bpy.types.Operator):
    bl_idname = 'blendrelay.paste_reference_image'
    bl_label = 'Paste Image'
    bl_description = 'Attach the image on the clipboard, such as a screenshot, to your next BlendRelay message'

    def execute(self, context):
        request_clipboard_image(context)
        return {'FINISHED'}


class BR_OT_BrowseReferenceImage(bpy.types.Operator):
    bl_idname = 'blendrelay.browse_reference_image'
    bl_label = 'Browse Reference Image'
    bl_description = 'Select a design or reference image to guide scene generation'

    directory: StringProperty(subtype='DIR_PATH')
    files: CollectionProperty(type=bpy.types.OperatorFileListElement)
    filepath: StringProperty(subtype='FILE_PATH')
    filter_glob: StringProperty(default='*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.exr;*.hdr', options={'HIDDEN'})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        selected = ([Path(self.directory) / item.name for item in self.files]
                    if self.files else ([Path(self.filepath)] if self.filepath else []))
        if not selected:
            return {'CANCELLED'}
        added, all_paths = add_reference_images(context, selected)
        self.report({'INFO'}, f'Attached {added} image(s); {len(all_paths)} total')
        return {'FINISHED'}


class BR_OT_ClearReferenceImage(bpy.types.Operator):
    bl_idname = 'blendrelay.clear_reference_image'
    bl_label = 'Clear Reference Image'
    bl_description = 'Remove the attached reference image'

    def execute(self, context):
        set_reference_images(context.scene, [])
        from . import viewport_hud
        viewport_hud.HUD_STATE['flash_msg'] = 'All reference images removed'
        viewport_hud.HUD_STATE['flash_time'] = time.monotonic()
        for area in (context.screen.areas if context.screen else []):
            if area.type == 'VIEW_3D':
                area.tag_redraw()
        return {'FINISHED'}


class BR_OT_RemoveReferenceImage(bpy.types.Operator):
    bl_idname = 'blendrelay.remove_reference_image'
    bl_label = 'Remove Reference Image'
    bl_description = 'Remove one attached reference image'

    index: IntProperty(default=-1)

    def execute(self, context):
        paths = reference_images(context.scene)
        if 0 <= self.index < len(paths):
            paths.pop(self.index)
            set_reference_images(context.scene, paths)
        redraw()
        return {'FINISHED'}


if hasattr(bpy.types, 'FileHandler'):
    class BR_FH_ImageDrop(bpy.types.FileHandler):
        bl_idname = 'BR_FH_ImageDrop'
        bl_label = 'BlendRelay AI Reference Images'
        bl_import_operator = 'blendrelay.attach_reference_image'
        bl_file_extensions = '.png;.jpg;.jpeg;.webp;.bmp;.tif;.tiff'

        @classmethod
        def poll_drop(cls, context):
            area = context.area
            return bool(area and (area.type == 'VIEW_3D' or ai_editor.is_ai_area(area)))
else:
    BR_FH_ImageDrop = None



class BR_OT_DrawSketch(bpy.types.Operator):
    bl_idname='blendrelay.draw_viewport_sketch';bl_label='Draw viewport sketch'
    bl_description='Draw freehand notes in the 3D Viewport; they are included in the next AI agent prompt and scene inspection'
    def invoke(self,context,event):
        if context.area.type!='VIEW_3D':self.report({'ERROR'},'Open the operator from a 3D Viewport');return {'CANCELLED'}
        self.area=context.area;self.stroke=[];self.hits=[];context.window.cursor_modal_set('CROSSHAIR')
        context.window_manager.modal_handler_add(self);self.report({'INFO'},'Draw with left mouse. Press Enter or right-click when finished.');return {'RUNNING_MODAL'}
    def point(self,event):
        region=next((r for r in self.area.regions if r.type=='WINDOW'),None)
        if region is None:return None
        x=(event.mouse_x-region.x)/region.width;y=(event.mouse_y-region.y)/region.height
        return [round(x,5),round(y,5)] if 0<=x<=1 and 0<=y<=1 else None
    def hit(self,context,event,point):
        region=next((r for r in self.area.regions if r.type=='WINDOW'),None)
        space=self.area.spaces.active
        if region is None or space is None or not getattr(space,'region_3d',None):return None
        try:
            from bpy_extras import view3d_utils
            coordinate=(event.mouse_x-region.x,event.mouse_y-region.y)
            origin=view3d_utils.region_2d_to_origin_3d(region,space.region_3d,coordinate)
            direction=view3d_utils.region_2d_to_vector_3d(region,space.region_3d,coordinate)
            hit,location,_,_,obj,_=context.scene.ray_cast(context.evaluated_depsgraph_get(),origin,direction)
            if hit:return {'object':obj.name,'world':[round(value,4) for value in location],'viewport':point}
        except Exception:pass
        return None
    def finish(self,context):
        sketch.set_preview([]);context.window.cursor_modal_restore()
        try:
            path=capture_sketch_viewport(context)
            if path:STATE['status']='Sketch viewport ready: '+Path(path).name
        except Exception as error:STATE['status']='Sketch saved, but viewport capture failed: '+str(error)
        redraw();return {'FINISHED'}
    def modal(self,context,event):
        point=self.point(event)
        if event.type in {'ESC'}:
            self.stroke=[];return self.finish(context)
        if event.type in {'RET','NUMPAD_ENTER','RIGHTMOUSE'}:
            return self.finish(context)
        if event.type=='LEFTMOUSE' and event.value=='PRESS':
            self.stroke=[point] if point else [];sketch.set_preview(self.stroke);return {'RUNNING_MODAL'}
        if event.type=='MOUSEMOVE' and self.stroke and point:
            if abs(point[0]-self.stroke[-1][0])+abs(point[1]-self.stroke[-1][1])>=.002:
                self.stroke.append(point)
                if len(self.stroke)%8==0:
                    hit=self.hit(context,event,point)
                    if hit:self.hits.append(hit)
                sketch.set_preview(self.stroke);redraw()
            return {'RUNNING_MODAL'}
        if event.type=='LEFTMOUSE' and event.value=='RELEASE':
            if len(self.stroke)>=2:
                sketch.append(context.scene,self.stroke);sketch.append_targets(context.scene,self.hits)
            self.stroke=[];sketch.set_preview([])
            return self.finish(context)
        return {'PASS_THROUGH'}


class BR_OT_ClearSketch(bpy.types.Operator):
    bl_idname='blendrelay.clear_viewport_sketch';bl_label='Clear viewport sketch'
    def execute(self,context):
        sketch.clear(context.scene);sketch.set_preview([])
        path=STATE.pop('sketch_viewport',None)
        if path:
            try:Path(path).unlink(missing_ok=True)
            except OSError:pass
        context.scene.update_tag();context.view_layer.update();redraw()
        STATE['status']='Viewport sketch cleared';return {'FINISHED'}


class BR_OT_NewSketch(bpy.types.Operator):
    bl_idname='blendrelay.new_viewport_sketch';bl_label='Start a new sketch'
    def execute(self,context):
        sketch.clear(context.scene)
        return bpy.ops.blendrelay.draw_viewport_sketch('INVOKE_DEFAULT')


class BR_OT_RestoreVersion(bpy.types.Operator):
    bl_idname='blendrelay.restore_version';bl_label='Restore version'
    version_id:StringProperty()
    def invoke(self,context,event):return context.window_manager.invoke_confirm(self,event)
    def execute(self,context):
        process = STATE.get('agent_process') or STATE.get('codex_process')
        if process and process.poll() is None:
            # It would open a copy under the running task; stop the task first, as for Undo.
            self.report({'WARNING'}, 'Stop the task before restoring a version')
            return {'CANCELLED'}
        try:
            # Opens a working copy; the panel then offers to replace the saved file with it.
            outcome=general.restore(STATE['root'] or context.scene.blendrelay_runtime_dir,self.version_id)
            refresh_versions()
        except Exception as e:self.report({'ERROR'},str(e));return {'CANCELLED'}
        self.report({'INFO'},outcome['message'])
        return {'FINISHED'}


def draw_working_copy_banner(layout):
    """When a restore left a working copy open, say so where the user looks, with a way out."""
    if not general.is_working_copy():
        return
    box = layout.box()
    box.alert = True
    box.label(text='This is a restored working copy', icon='ERROR')
    box.label(text='Ctrl+S saves this copy, not your file.')
    original = general.working_copy_origin()  # This copy's own file, never another project's.
    # Opens Save As on that file, so the destination is shown before anything is replaced.
    op = box.operator('wm.save_as_mainfile', text=f'Replace {Path(original).name}…' if original else 'Save As…',
                      icon='FILE_TICK')
    if original:
        op.filepath = original


class BR_OT_LocateAgent(bpy.types.Operator):
    bl_idname = 'blendrelay.locate_agent'
    bl_label = 'Use This Program'
    bl_description = "Show BlendRelay where the selected agent's command-line program is"

    filepath: StringProperty(subtype='FILE_PATH', options={'SKIP_SAVE'})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        agent = context.scene.blendrelay_agent_backend
        prop = AGENT_PATHS.get(agent, ('', None))[0]
        chosen = Path(bpy.path.abspath(self.filepath)) if self.filepath else None
        if not prop or chosen is None or not chosen.is_file():
            self.report({'WARNING'}, 'Choose the program file')
            return {'CANCELLED'}
        setattr(context.scene, prop, str(chosen))
        from . import setup_check
        setup_check.invalidate()
        redraw()
        return {'FINISHED'}


class BR_OT_UndoTurn(bpy.types.Operator):
    bl_idname = 'blendrelay.undo_turn'
    bl_label = 'Undo This Turn'
    bl_description = 'Put the scene back to how it was before this message'

    version_id: StringProperty(options={'SKIP_SAVE', 'HIDDEN'})
    message: StringProperty(options={'SKIP_SAVE', 'HIDDEN'})

    def draw(self, context):
        # Blender's own confirm box puts the message on one line, too wide for the window.
        column = self.layout.column(align=True)
        for line in textwrap.wrap(self.message, 62):
            column.label(text=line)

    def invoke(self, context, event):
        later = ai_editor.turns_after(self.version_id)
        message = 'The scene goes back to how it was before this message.'
        if later:
            message += f' The {later} message{"s" if later != 1 else ""} after it {"are" if later != 1 else "is"} undone too.'
        root = STATE['root'] or context.scene.blendrelay_runtime_dir
        target = general.restore_target(root, self.version_id)
        saves = general.undo_saves_to(root, self.version_id)
        others = general.other_scenes()
        replace = f'; use "Replace {Path(target).name}" in the BlendRelay panel to keep it.' if target else '.'
        if saves:
            message += (f' {Path(saves).name} is saved in this state; '
                        'how the scene is now is kept as a checkpoint.')
        elif others:
            # A checkpoint is the whole file: saving it would also undo work in the other scenes.
            names = ', '.join(others[:3]) + (f' and {len(others) - 3} more' if len(others) > 3 else '')
            message += (f' This file has {len(others) + 1} scenes, and Undo puts the whole file back, {names} included. '
                        'It opens as a working copy and your file is not changed' + replace)
        elif general.is_working_copy():
            message += ' This is a working copy, so Undo opens another one and your file is not changed' + replace
        else:
            message += ' It opens as a working copy: use Save As to keep it under your own file name.'
        self.message = message
        manager = context.window_manager
        try:
            return manager.invoke_props_dialog(self, width=440, title='Undo this turn?', confirm_text='Undo')
        except TypeError:  # Blender before 4.1 has no custom title here.
            return manager.invoke_props_dialog(self, width=440)

    def execute(self, context):
        process = STATE.get('agent_process') or STATE.get('codex_process')
        if process and process.poll() is None:
            self.report({'WARNING'}, 'Stop the task before undoing')
            return {'CANCELLED'}
        version_id = self.version_id
        # Only the open file, and only while it has this one scene (see general.undo_saves_to).
        others = general.other_scenes()
        was_copy = general.is_working_copy()
        try:
            outcome = general.restore(STATE['root'] or context.scene.blendrelay_runtime_dir, version_id,
                                      save_to_original=True)
        except Exception as error:
            self.report({'ERROR'}, str(error))
            viewport_hud.HUD_STATE['flash_msg'] = 'This turn can no longer be undone'
            viewport_hud.HUD_STATE['flash_time'] = time.monotonic()
            redraw()
            return {'CANCELLED'}
        # Another file is open now: nothing from before the restore may be touched.
        replace = Path(general.working_copy_origin()).name if general.working_copy_origin() else ''
        ai_editor.mark_undone(version_id, saved=bool(outcome.get('saved_to')), other_scenes=others,
                              from_copy=was_copy, replace=replace)
        STATE['scene_was_undone'] = True
        viewport_hud.HUD_STATE['flash_msg'] = ('Undone' if outcome.get('saved_to') else
                                               f'Undone · working copy: use Replace {replace}' if replace else
                                               'Undone · working copy: use Save As')
        viewport_hud.HUD_STATE['flash_time'] = time.monotonic()
        refresh_versions()
        redraw()
        return {'FINISHED'}


class BR_OT_AppendPromptTag(bpy.types.Operator):
    bl_idname = 'blendrelay.append_prompt_tag'
    bl_label = 'Append tag to prompt'
    tag: StringProperty(name='Tag', default='')

    def execute(self, context):
        current = context.scene.blendrelay_codex_prompt.strip()
        if not current:
            context.scene.blendrelay_codex_prompt = self.tag
        elif self.tag.lower() not in current.lower():
            context.scene.blendrelay_codex_prompt = f"{current}, {self.tag}"
        return {'FINISHED'}


class BR_OT_NewConversation(bpy.types.Operator):
    bl_idname = 'blendrelay.new_conversation'
    bl_label = 'New Conversation'
    bl_description = 'Start a fresh conversation for this workspace and backend'

    def execute(self, context):
        process = STATE.get('agent_process') or STATE.get('codex_process')
        if process and process.poll() is None:
            self.report({'WARNING'}, 'Wait for the current task to finish')
            return {'CANCELLED'}
        workspace = context.scene.get('blendrelay_workspace_id')
        if workspace:
            root = Path(STATE['root'] or context.scene.blendrelay_runtime_dir)
            conversation.save(general.workspace_root(root, context.scene) / 'conversations' / 'state.json', context.scene.blendrelay_agent_backend, None)
        self.report({'INFO'}, 'The next prompt will start a new conversation')
        return {'FINISHED'}


class BR_OT_ClearPrompt(bpy.types.Operator):
    bl_idname = 'blendrelay.clear_prompt'
    bl_label = 'Clear prompt'

    def execute(self, context):
        context.scene.blendrelay_codex_prompt = ''
        return {'FINISHED'}


class BR_OT_ClearStoredData(bpy.types.Operator):
    bl_idname = 'blendrelay.clear_stored_data'
    bl_label = 'Clear Current Scene Data'
    bl_description = 'Clear versions, prompts and generated images for the current Blender scene workspace'
    bl_options = {'REGISTER', 'UNDO'}

    include_assets: BoolProperty(
        name='Include Downloaded Assets Cache',
        description='Also delete cached materials, models, and asset thumbnails',
        default=False,
    )

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=380)

    def draw(self, context):
        layout = self.layout
        col = layout.column()
        col.label(text='Permanently delete this scene workspace?', icon='QUESTION')
        box = col.box()
        box.label(text='• Scene version checkpoints & .blend snapshots', icon='RECOVER_LAST')
        box.label(text='• AI generation logs & prompts', icon='FILE_TEXT')
        box.label(text='• Viewport sketches & focused view images', icon='IMAGE_DATA')
        box.label(text='Other scene workspaces and runtime audit logs are preserved', icon='INFO')
        col.separator()
        col.prop(self, 'include_assets')

    def execute(self, context):
        root = STATE['root'] or context.scene.blendrelay_runtime_dir or default_root()

        # 1. Attempt runtime RPC if connected
        conn = STATE.get('connection')
        if conn and hasattr(conn, 'request'):
            try:
                conn.request('clear_data', {'include_assets': self.include_assets, 'workspace_id': general.workspace_id(context.scene)}, lambda res: None)
            except Exception:
                pass

        # 2. Local disk cleanup
        try:
            general.clear_stored_data(root, include_assets=self.include_assets)
        except Exception as err:
            self.report({'WARNING'}, f'Partial clear: {err}')

        # 3. Reset in-memory STATE in Blender
        STATE['versions'] = []
        STATE['agent_log'] = None
        STATE['codex_log'] = None
        STATE['agent_output'] = None
        STATE['codex_output'] = None
        STATE['last_usage'] = {}
        STATE['sketch_viewport'] = None
        STATE['status'] = 'Data Cleared'

        # 4. Refresh UI
        refresh_versions()
        redraw()
        self.report({'INFO'}, 'Current scene workspace has been cleared.')
        return {'FINISHED'}



class BR_OT_ToggleViewportHUD(bpy.types.Operator):
    bl_idname = 'blendrelay.toggle_viewport_hud'
    bl_label = 'Toggle Viewport HUD'
    bl_description = 'Show or hide the floating AI Viewport HUD bar'

    def execute(self, context):
        context.scene.blendrelay_show_viewport_hud = not context.scene.blendrelay_show_viewport_hud
        if context.scene.blendrelay_show_viewport_hud:
            viewport_hud.ensure_hud_modal()
        else:
            viewport_hud.HUD_STATE['typing'] = False
        for area in context.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()
        return {'FINISHED'}


class BR_OT_ResetHUDTransform(bpy.types.Operator):
    bl_idname = 'blendrelay.reset_hud_transform'
    bl_label = 'Reset HUD Layout'
    bl_description = 'Reset floating HUD to default position, width, and scale'

    def execute(self, context):
        context.scene.blendrelay_hud_width = 780
        context.scene.blendrelay_hud_height = 122
        context.scene.blendrelay_hud_adaptive = True
        context.scene.blendrelay_hud_scale = 1.0
        context.scene.blendrelay_hud_x_offset = 0.0
        context.scene.blendrelay_hud_y_offset = 0.0
        for area in context.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()
        return {'FINISHED'}


class BR_PT_Main(bpy.types.Panel):
    bl_label = 'BlendRelay AI'
    bl_idname = 'BR_PT_Main'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'BlendRelay'

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        draw_working_copy_banner(layout)

        # ── 1. Compact header and connection status ─────────────────────────
        header_row = layout.row(align=True)
        header_row.label(text='BlendRelay', icon='AUTO')
        header_row.operator(
            'blendrelay.toggle_viewport_hud',
            text='HUD',
            icon='WINDOW',
            depress=getattr(scene, 'blendrelay_show_viewport_hud', False),
        )
        header_row.operator('blendrelay.open_workspace', text='', icon='WORKSPACE')
        try:
            from .version import VERSION as addon_version
        except Exception:
            addon_version = ''
        header_row.label(text='v' + addon_version if addon_version else 'v')

        conn_row = layout.row(align=True)
        if STATE.get('connection') and STATE.get('online'):
            conn_row.label(text='Connected', icon='CHECKMARK')
            conn_row.operator('blendrelay.refresh', text='', icon='FILE_REFRESH')
            conn_row.operator('blendrelay.disconnect', text='', icon='X')
        else:
            # One steady state while reconnect attempts run every few seconds;
            # the runtime starts with the next agent run or the Connect button.
            conn_row.label(text='Waiting for runtime…', icon='TIME')
            conn_row.operator('blendrelay.refresh', text='Connect', icon='PLAY')
        if viewport_hud.has_console_toggle():
            conn_row.operator('wm.console_toggle', text='', icon='CONSOLE')

        # ── 2. Segmented Pill Navigation Bar ────────────────────────────────
        nav_row = layout.row(align=True)
        nav_row.scale_y = 1.05
        nav_row.prop(scene, 'blendrelay_ui_tab', expand=True)

        layout.separator(factor=0.15)

        tab = getattr(scene, 'blendrelay_ui_tab', 'GENERATE')

        # ── TAB: GENERATE ───────────────────────────────────────────────────
        if tab == 'GENERATE':
            agent = getattr(scene, 'blendrelay_agent_backend', agent_preferences.DEFAULT_AGENT)
            agent_name = agent_display_name(agent)

            # Active Task Running Banner
            active_proc = STATE.get('agent_process') or STATE.get('codex_process')
            if active_proc:
                task_box = layout.box()
                task_row = task_box.row(align=True)
                task_row.scale_y = 1.3
                task_row.alert = True
                task_row.label(text=f'⚡ {agent_name} is generating…', icon='TIME')
                task_row.operator('blendrelay.cancel_agent', text='Cancel', icon='CANCEL')
            # Prompt Card
            prompt_card = layout.box()
            p_header = prompt_card.row(align=True)
            p_header.label(text='Prompt', icon='TEXT')
            if scene.blendrelay_codex_prompt:
                p_header.operator('blendrelay.clear_prompt', text='', icon='X', emboss=False)

            prompt_card.prop(scene, 'blendrelay_codex_prompt', text='')

            # Engine and dynamically discovered model
            engine_card = layout.box()
            e_row = engine_card.row(align=True)
            e_row.prop(scene, 'blendrelay_agent_backend', expand=True)
            e_row.operator('blendrelay.refresh_models', text='', icon='FILE_REFRESH')
            model_prefix = {'ANTIGRAVITY': 'antigravity', 'CODEX': 'codex', 'CLAUDE': 'claude',
                            'OPENCODE': 'opencode'}[agent]
            model_prop = f'blendrelay_{model_prefix}_model'
            custom_prop = f'blendrelay_{model_prefix}_model_custom'
            engine_card.prop(scene, model_prop, text='Model')
            if getattr(scene, model_prop, MODEL_DEFAULT) == MODEL_CUSTOM:
                engine_card.prop(scene, custom_prop, text='Custom model')

            # Reference images stay on one row until images are attached.
            ref_images = reference_images(scene)
            i_head = layout.row(align=True)
            i_head.label(text=f'References ({len(ref_images)})', icon='IMAGE_DATA')
            i_head.operator('blendrelay.browse_reference_image', text='Add', icon='ADD')
            i_head.operator('blendrelay.paste_reference_image', text='', icon='PASTEDOWN')
            if ref_images:
                i_head.operator('blendrelay.clear_reference_image', text='', icon='X', emboss=False)
                img_box = layout.box()
                for index, image_path in enumerate(ref_images):
                    i_row = img_box.row(align=True)
                    i_row.label(text=Path(image_path).name[:32], icon='CHECKMARK')
                    remove = i_row.operator('blendrelay.remove_reference_image', text='', icon='X', emboss=False)
                    remove.index = index

            layout.prop(scene, 'blendrelay_task_mode')
            layout.prop(scene, 'blendrelay_verification')
            layout.prop(scene, 'blendrelay_rough_first')

            budget_box = layout.box()
            profile_row = budget_box.row(align=True)
            profile_row.label(text='Profile', icon='SETTINGS')
            profile_row.prop(scene, 'blendrelay_resource_mode', text='')
            options_row = budget_box.row(align=True)
            options_row.prop(scene, 'blendrelay_output_quality', text='Quality')
            options_row.prop(scene, 'blendrelay_permission_mode', text='')
            limits = workflow.profile(scene.blendrelay_resource_mode, scene.blendrelay_output_quality)
            budget_box.label(
                text=f"{limits['initial_calls']} calls · {limits['initial_edits']} edits → "
                     f"{limits['max_calls']} · {limits['max_edits']} max",
                icon='INFO',
            )

            row = layout.row(align=True)
            row.prop(scene, 'blendrelay_continue_conversation', text='Continue', toggle=True)
            row.operator('blendrelay.new_conversation', text='New', icon='FILE_NEW')

            usage = STATE.get('last_usage', {})
            if usage:
                summary = usage.get('provider_usage', {})
                card = layout.box()
                input_tokens = summary.get('input_tokens', 0)
                output_tokens = summary.get('output_tokens', 0)
                tool_calls = sum(usage.get('tool_calls_by_stage', {}).values())
                card.label(text=f'Last run: {input_tokens:,} in · {output_tokens:,} out · {tool_calls} tools', icon='INFO')
                cache_tokens = summary.get('cache_read_tokens', summary.get('cached_input_tokens'))
                if cache_tokens:
                    card.label(text=f'Cache read: {cache_tokens:,}')
                if usage.get('warnings'):
                    card.label(text='Repeated requests; see .usage.json', icon='ERROR')

            # Target Scope Card
            scope_card = layout.box()
            sc_header = scope_card.row(align=True)
            sc_header.label(text='Mesh Selection' if context.mode == 'EDIT_MESH' else 'Target Scope', icon='EDITMODE_HLT' if context.mode == 'EDIT_MESH' else 'OBJECT_DATAMODE')
            num_sel = len(context.selected_objects)
            if context.mode == 'EDIT_MESH':
                meshes = [obj.data for obj in context.objects_in_mode_unique_data if obj.type == 'MESH']
                counts = [sum(getattr(mesh, prop, 0) for mesh in meshes) for prop in ('total_vert_sel', 'total_edge_sel', 'total_face_sel')]
                sc_header.label(text=f'{counts[0]} V / {counts[1]} E / {counts[2]} F')
            else:
                sc_header.label(text=f'({num_sel} selected)')

            sc_row = scope_card.row(align=True)
            sc_row.prop(scene, 'blendrelay_only_selected', text='Only selected geometry' if context.mode == 'EDIT_MESH' else 'Only selected objects', toggle=True)

            # Verification and primary actions
            ver_row = layout.row(align=True)
            ver_row.prop(scene, 'blendrelay_auto_verify', text='Auto Verify', icon='VIEWZOOM', toggle=True)
            ver_row.operator('blendrelay.verify_and_fix', text='Verify', icon='IMAGE_DATA')

            cta_row = layout.row(align=True)
            cta_row.scale_y = 1.3
            cta_row.operator('blendrelay.send_to_agent', text=f'Generate with {agent_name}', icon='PLAY')

            last_log = STATE.get('agent_log') or STATE.get('codex_log')
            if last_log and Path(last_log).exists():
                layout.label(text=f'Log: {Path(last_log).name[:28]}', icon='FILE_TEXT')

        # ── TAB: SKETCH ─────────────────────────────────────────────────────
        elif tab == 'SKETCH':
            sketch_box = layout.box()
            sketch_data = sketch.payload(context.scene)
            s_header = sketch_box.row(align=True)
            s_header.label(text='Viewport Sketching', icon='BRUSH_DATA')
            s_header.label(text=f'{sketch_data["stroke_count"]} strokes')

            if sketch_data['hit_objects']:
                hits_str = ', '.join(sketch_data['hit_objects'][:4])
                sketch_box.label(text=f'Targeting: {hits_str}', icon='RESTRICT_SELECT_OFF')

            btn_row = sketch_box.row(align=True)
            btn_row.scale_y = 1.1
            btn_row.operator('blendrelay.draw_viewport_sketch', text='Draw Stroke', icon='BRUSH_DATA')
            btn_row.operator('blendrelay.new_viewport_sketch', text='New', icon='FILE_NEW')
            btn_row.operator('blendrelay.clear_viewport_sketch', text='Clear', icon='TRASH')

            if STATE.get('sketch_viewport'):
                sketch_box.label(text='Snapshot: ' + Path(STATE['sketch_viewport']).name, icon='IMAGE_DATA')

            layout.separator(factor=0.2)
            target_region.draw(layout, context)

        # ── TAB: HISTORY (Checkpoints) ──────────────────────────────────────
        elif tab == 'HISTORY':
            hist_box = layout.box()
            h_row = hist_box.row(align=True)
            h_row.label(text='Scene Versions', icon='RECOVER_LAST')
            h_row.label(text=f'{len(STATE["versions"])} saved')

            create_row = layout.row(align=True)
            create_row.operator('blendrelay.checkpoint', text='💾 Save Checkpoint', icon='ADD')
            create_row.operator('blendrelay.clear_stored_data', text='', icon='TRASH')

            if not STATE['versions']:
                empty_card = layout.box()
                empty_card.label(text='No checkpoints yet; AI tasks save them automatically.', icon='INFO')
            else:
                list_box = layout.box()
                for entry in reversed(STATE['versions'][:15]):
                    row_v = list_box.row(align=True)
                    op = row_v.operator('blendrelay.restore_version', text=entry['label'][:38], icon='LOOP_BACK')
                    op.version_id = entry['version_id']

        # ── TAB: SETTINGS ───────────────────────────────────────────────────
        elif tab == 'SETTINGS':
            settings_box = layout.box()
            b_row = settings_box.row(align=True)
            b_row.prop(scene, 'blendrelay_agent_backend', expand=True)
            b_row.operator('blendrelay.refresh_models', text='', icon='FILE_REFRESH')

            agent = getattr(scene, 'blendrelay_agent_backend', agent_preferences.DEFAULT_AGENT)

            col = settings_box.column()
            col.use_property_split = True
            col.use_property_decorate = False

            if agent == 'ANTIGRAVITY':
                col.prop(scene, 'blendrelay_antigravity_model', text='Model')
                if scene.blendrelay_antigravity_model == MODEL_CUSTOM:
                    col.prop(scene, 'blendrelay_antigravity_model_custom', text='Custom model')
                col.prop(scene, 'blendrelay_antigravity_path', text='CLI Path')
            elif agent == 'CODEX':
                col.prop(scene, 'blendrelay_codex_model', text='Model')
                if scene.blendrelay_codex_model == MODEL_CUSTOM:
                    col.prop(scene, 'blendrelay_codex_model_custom', text='Custom model')
                col.prop(scene, 'blendrelay_codex_path', text='CLI Path')
            elif agent == 'OPENCODE':
                col.prop(scene, 'blendrelay_opencode_model', text='Model')
                if scene.blendrelay_opencode_model == MODEL_CUSTOM:
                    col.prop(scene, 'blendrelay_opencode_model_custom', text='Custom model')
                col.prop(scene, 'blendrelay_opencode_path', text='CLI Path')
            else:
                col.prop(scene, 'blendrelay_claude_model', text='Model')
                if scene.blendrelay_claude_model == MODEL_CUSTOM:
                    col.prop(scene, 'blendrelay_claude_model_custom', text='Custom model')
                col.prop(scene, 'blendrelay_claude_path', text='CLI Path')
            model_status = STATE.get('model_status')
            if model_status:
                col.label(text=model_status[:48], icon='INFO')

            permissions_box = layout.box()
            permission_row = permissions_box.row(align=True)
            permission_row.label(text='Permissions', icon='LOCKED')
            permission_row.prop(scene, 'blendrelay_permission_mode', text='')
            permissions_box.prop(scene, 'blendrelay_allow_python_execution', text='Allow Python execution')
            if agent == 'ANTIGRAVITY':
                permissions_box.prop(scene, 'blendrelay_allow_antigravity_mcp', text='Allow MCP tools')
            permissions_box.prop(scene, 'blendrelay_unattended_agent_permissions', text='Allow unattended CLI')

            hud_box = layout.box()
            hud_header = hud_box.row(align=True)
            hud_header.label(text='Viewport HUD', icon='WINDOW')
            hud_header.prop(scene, 'blendrelay_show_viewport_hud', text='Show', toggle=True)
            hud_header.operator('blendrelay.reset_hud_transform', text='', icon='LOOP_BACK')
            col_hud = hud_box.column()
            col_hud.use_property_split = True
            col_hud.use_property_decorate = False
            col_hud.prop(scene, 'blendrelay_hud_adaptive', text='Adaptive Size')
            width_row = col_hud.row()
            width_row.enabled = not scene.blendrelay_hud_adaptive
            width_row.prop(scene, 'blendrelay_hud_width', text='Manual Width (px)')
            col_hud.prop(scene, 'blendrelay_hud_height', text='Height (px)')
            col_hud.prop(scene, 'blendrelay_hud_scale', text='Scale', slider=True)

            runtime_box = layout.box()
            runtime_header = runtime_box.row(align=True)
            runtime_header.label(text='Runtime & Storage', icon='NETWORK_DRIVE')
            runtime_header.operator('blendrelay.clear_stored_data', text='', icon='TRASH')
            col_rt = runtime_box.column()
            col_rt.use_property_split = True
            col_rt.use_property_decorate = False
            col_rt.prop(scene, 'blendrelay_runtime_dir', text='Data Directory')
            try:
                col_rt.label(text='Scene: ' + str(general.workspace_root(scene.blendrelay_runtime_dir, scene).relative_to(Path(scene.blendrelay_runtime_dir))), icon='FILE_FOLDER')
            except Exception:
                pass


CLASSES = (
    *target_region.CLASSES,
    BR_OT_NewConversation,
    BR_OT_Connect,
    BR_OT_Disconnect,
    BR_OT_Checkpoint,
    BR_OT_VerifyAndFix,
    BR_OT_SendToAgent,
    BR_OT_SendToCodex,
    BR_OT_CancelAgent,
    BR_OT_DrawSketch,
    BR_OT_ClearSketch,
    BR_OT_NewSketch,
    BR_OT_RestoreVersion,
    BR_OT_UndoTurn,
    BR_OT_LocateAgent,
    BR_OT_AppendPromptTag,
    BR_OT_ClearPrompt,
    BR_OT_ClearStoredData,
    BR_OT_ToggleViewportHUD,
    BR_OT_ResetHUDTransform,
    BR_OT_RefreshModels,
    BR_OT_AttachReferenceImage,
    BR_OT_BrowseReferenceImage,
    BR_OT_PasteReferenceImage,
    BR_OT_ClearReferenceImage,
    BR_OT_RemoveReferenceImage,
    *( [BR_FH_ImageDrop] if BR_FH_ImageDrop else [] ),
    viewport_hud.AF_OT_ViewportHUDModal,
    BR_PT_Main,
)


def register():
    disable_windows_quickedit()
    asset_ui.register()
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.blendrelay_continue_conversation = BoolProperty(name='Continue conversation', description='Resume this workspace conversation with fresh scene context', default=True)
    bpy.types.Scene.blendrelay_task_mode = EnumProperty(name='Workflow', items=[('AUTO','Auto','Detect the Blender workflow from mode, selection and request'),('EDIT','Focused Change','Targeted changes to current data'),('BUILD','Full Creation','Create a complete Blender result'),('ANIMATION','Animation','Animation, actions, timing and motion'),('RIGGING','Rigging','Armatures, skinning, constraints and poses'),('SHADING','Shading','Materials, textures and UV work'),('NODES','Nodes','Geometry Nodes, shader nodes or compositor graphs'),('SIMULATION','Simulation','Physics, particles, hair and cached effects'),('RENDERING','Rendering','Cameras, lighting, worlds and output'),('DATA','Data Management','Datablocks, collections, linking and cleanup')],default='AUTO')
    bpy.types.Scene.blendrelay_verification = EnumProperty(name='Verification',items=[('AUTO','Auto','Geometry checks and relevant visuals when Auto-Verify is enabled'),('GEOMETRY','Geometry','Geometry checks without final images'),('VISUAL','Geometry + Visual','Geometry checks and targeted visual verification')],default='AUTO')
    bpy.types.Scene.blendrelay_runtime_dir = StringProperty(name='Runtime', subtype='DIR_PATH', default=default_root())
    bpy.types.Scene.blendrelay_codex_prompt = StringProperty(name='Prompt', default='')
    bpy.types.Scene.blendrelay_auto_verify = BoolProperty(
        name='Auto-verify & fix',
        description='After editing, automatically take a viewport render, verify against prompt, and execute fixes',
        default=True,
    )
    bpy.types.Scene.blendrelay_rough_first = BoolProperty(
        name='Rough version first',
        description='For a new build, place the whole scene as simple shapes first and then refine it, '
                    'so that you can stop or redirect early. Off: each part is finished in turn',
        default=True,
    )
    bpy.types.Scene.blendrelay_resource_mode = EnumProperty(
        name='MCP workload',
        description='Choose a tested MCP call budget for the kind of Blender work',
        items=workflow.RESOURCE_MODE_ITEMS,
        default='FULL_BUILD',
    )
    bpy.types.Scene.blendrelay_output_quality = EnumProperty(
        name='Output quality',description='Set the intended finish level independently of scene size',
        items=workflow.QUALITY_ITEMS,default='HIGH')
    bpy.types.Scene.blendrelay_permission_mode = EnumProperty(
        name='Generation permissions',description='Autonomous authorizes BlendRelay editing and asset work for this scene',
        items=workflow.PERMISSION_ITEMS,default='AUTONOMOUS')
    bpy.types.Scene.blendrelay_max_mcp_calls = IntProperty(
        name='Maximum MCP calls',
        description='Hard call budget supplied to the agent for one task, including status polls and asset operations',
        default=16,
        min=1,
        max=50,
    )
    bpy.types.Scene.blendrelay_max_edit_attempts = IntProperty(
        name='Maximum edit attempts',
        description='Maximum coherent Blender edit operations the agent may attempt in one task',
        default=3,
        min=1,
        max=10,
    )
    bpy.types.Scene.blendrelay_max_job_polls = IntProperty(
        name='Maximum job polls',
        description='Maximum status polls per operation; complete results do not need polling',
        default=4,
        min=0,
        max=10,
    )
    bpy.types.Scene.blendrelay_allow_python_execution = BoolProperty(
        name='Allow arbitrary Python execution',
        description='Permit the destructive execute_blender_python MCP tool for this scene',
        default=True,
    )
    bpy.types.Scene.blendrelay_allow_antigravity_mcp = BoolProperty(
        name='Allow BlendRelay MCP tools',
        description='On the next prompt, add only mcp(blendrelay/*) to Antigravity permissions for headless BlendRelay access',
        default=True,
    )
    bpy.types.Scene.blendrelay_unattended_agent_permissions = BoolProperty(
        name='Allow unattended CLI permissions',
        description='Let Antigravity bypass its interactive permission prompts for this scene; use only with trusted prompts and tools',
        default=True,
    )
    bpy.types.Scene.blendrelay_only_selected = BoolProperty(
        name='Only selected objects',
        description='Restrict edits to selected objects, or selected mesh elements in Edit Mode',
        default=False,
    )
    bpy.types.Scene.blendrelay_ui_tab = EnumProperty(
        name='Panel Tab',
        description='Switch between BlendRelay interface views',
        items=[
            ('GENERATE', 'Generate', 'AI prompt, target scope, and generation', 'AUTO', 0),
            ('SKETCH', 'Sketch', '2D viewport target sketch', 'BRUSH_DATA', 1),
            ('HISTORY', 'Versions', 'Scene checkpoints & history', 'RECOVER_LAST', 2),
            ('SETTINGS', 'Settings', 'Backend, model, and engine settings', 'PREFERENCES', 3),
        ],
        default='GENERATE',
    )

    bpy.types.Scene.blendrelay_agent_backend = EnumProperty(
        name='AI Agent',
        description='Choose which AI agent to run for Blender edits',
        items=[
            ('ANTIGRAVITY', 'Antigravity', 'Run Google Antigravity to edit the Blender scene'),
            ('CODEX', 'Codex', 'Run OpenAI Codex CLI to edit the Blender scene'),
            ('CLAUDE', 'Claude', 'Run Anthropic Claude Code to edit the Blender scene'),
            ('OPENCODE', 'OpenCode', 'Run OpenCode to edit the Blender scene'),
        ],
        default=agent_preferences.DEFAULT_AGENT,
        update=agent_preferences.changed,
    )
    discover_codex_models()
    bpy.types.Scene.blendrelay_antigravity_model = EnumProperty(
        update=agent_preferences.changed,
        name='Antigravity model',
        description='Models reported by Antigravity; refresh after signing in',
        items=model_items_antigravity,
    )
    bpy.types.Scene.blendrelay_antigravity_model_custom = StringProperty(
        update=agent_preferences.changed,
        name='Custom model',
        default='',
        description='Custom Antigravity model identifier',
    )
    bpy.types.Scene.blendrelay_antigravity_path = StringProperty(
        update=agent_preferences.changed,
        name='Antigravity executable',
        subtype='FILE_PATH',
        default=default_antigravity_path(),
    )

    bpy.types.Scene.blendrelay_codex_model = EnumProperty(
        update=agent_preferences.changed,
        name='Codex model',
        description='Models available in the current Codex account cache',
        items=model_items_codex,
    )
    bpy.types.Scene.blendrelay_codex_model_custom = StringProperty(
        update=agent_preferences.changed,
        name='Custom model',
        default='',
        description='Custom Codex model identifier passed with --model',
    )
    bpy.types.Scene.blendrelay_codex_path = StringProperty(
        update=agent_preferences.changed,
        name='Codex executable',
        subtype='FILE_PATH',
        default=default_codex_path(),
    )
    bpy.types.Scene.blendrelay_claude_model = EnumProperty(
        update=agent_preferences.changed,
        name='Claude model',
        description='Choose a model reported by Claude Code, use its default, or enter a custom model',
        items=model_items_claude,
    )
    bpy.types.Scene.blendrelay_claude_model_custom = StringProperty(
        update=agent_preferences.changed,
        name='Custom model',
        default='',
        description='Claude model alias or full identifier passed with --model',
    )
    bpy.types.Scene.blendrelay_claude_path = StringProperty(
        update=agent_preferences.changed,
        name='Claude executable',
        subtype='FILE_PATH',
        default=default_claude_path(),
    )
    bpy.types.Scene.blendrelay_opencode_model = EnumProperty(
        update=agent_preferences.changed,
        name='OpenCode model',
        description='Models reported by OpenCode; refresh after signing in',
        items=model_items_opencode,
    )
    bpy.types.Scene.blendrelay_opencode_model_custom = StringProperty(
        update=agent_preferences.changed,
        name='Custom model',
        default='',
        description='OpenCode provider/model identifier passed with --model',
    )
    bpy.types.Scene.blendrelay_opencode_path = StringProperty(
        update=agent_preferences.changed,
        name='OpenCode executable',
        subtype='FILE_PATH',
        default=default_opencode_path(),
    )
    bpy.types.Scene.blendrelay_reference_image = StringProperty(
        name='Reference Image',
        description='Path to attached reference image for AI prompt',
        subtype='FILE_PATH',
        default='',
    )
    bpy.types.Scene.blendrelay_reference_images = StringProperty(
        name='Reference Images',
        description='JSON list of image paths attached to the next AI prompt',
        default='[]',
    )

    bpy.types.Scene.blendrelay_show_viewport_hud = BoolProperty(
        name='Floating Viewport HUD',
        description='Display modern floating AI command bar directly in the 3D Viewport',
        default=True,
    )
    bpy.types.Scene.blendrelay_hud_width = IntProperty(
        update=hud_preferences.changed,
        name='HUD Width',
        description='Width of the floating AI command bar when Adaptive Size is disabled',
        default=780,
        min=500,
        max=4000,
    )
    bpy.types.Scene.blendrelay_hud_height = IntProperty(
        update=hud_preferences.changed,
        name='HUD Height',
        description='Height of the floating prompt editor; drag its top or bottom edge to show more or fewer lines',
        default=122, min=90, max=900,
    )
    bpy.types.Scene.blendrelay_hud_adaptive = BoolProperty(
        update=hud_preferences.changed,
        name='Adaptive HUD Size',
        description='Automatically size the HUD from the available 3D Viewport area',
        default=True,
    )
    bpy.types.Scene.blendrelay_hud_scale = FloatProperty(
        update=hud_preferences.changed,
        name='HUD Scale',
        description='Fine-tune the adaptive or manual HUD size multiplier',
        default=1.0,
        min=0.6,
        max=2.5,
        step=5,
        precision=2,
    )
    bpy.types.Scene.blendrelay_hud_x_offset = FloatProperty(
        update=hud_preferences.changed,
        name='HUD X Offset',
        description='Horizontal position offset in the viewport',
        default=0.0,
    )
    bpy.types.Scene.blendrelay_hud_y_offset = FloatProperty(
        update=hud_preferences.changed,
        name='HUD Y Offset',
        description='Vertical position offset in the viewport',
        default=0.0,
    )

    hud_preferences.register()
    agent_preferences.register(prepare_model=ensure_model_item)
    sketch.register_overlay()
    viewport_hud.register_hud()
    ai_editor.register()
    ai_workspace.register()
    refresh_models_async()
    bpy.app.timers.register(timer, first_interval=.1, persistent=True)
    if stop_run_for_other_scene not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(stop_run_for_other_scene)
    if follow_saved_file not in bpy.app.handlers.save_post:
        bpy.app.handlers.save_post.append(follow_saved_file)


def unregister():
    if stop_run_for_other_scene in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(stop_run_for_other_scene)
    if follow_saved_file in bpy.app.handlers.save_post:
        bpy.app.handlers.save_post.remove(follow_saved_file)
    hud_preferences.unregister()
    agent_preferences.unregister()
    asset_ui.unregister()
    if bpy.app.timers.is_registered(timer):
        bpy.app.timers.unregister(timer)
    if STATE['connection']:
        STATE['connection'].close()
    STATE['connection'] = None
    sketch.unregister_overlay()
    ai_workspace.unregister()
    ai_editor.unregister()
    viewport_hud.unregister_hud()
    props_to_del = [
        'blendrelay_task_mode',
        'blendrelay_continue_conversation',
        'blendrelay_verification',
        'blendrelay_runtime_dir',
        'blendrelay_codex_prompt',
        'blendrelay_include_selection',
        'blendrelay_only_selected',
        'blendrelay_auto_verify',
        'blendrelay_rough_first',
        'blendrelay_resource_mode',
        'blendrelay_output_quality',
        'blendrelay_permission_mode',
        'blendrelay_max_mcp_calls',
        'blendrelay_max_edit_attempts',
        'blendrelay_max_job_polls',
        'blendrelay_allow_python_execution',
        'blendrelay_allow_antigravity_mcp',
        'blendrelay_unattended_agent_permissions',
        'blendrelay_show_viewport_hud',
        'blendrelay_hud_width',
        'blendrelay_hud_height',
        'blendrelay_hud_adaptive',
        'blendrelay_hud_scale',
        'blendrelay_hud_x_offset',
        'blendrelay_hud_y_offset',
        'blendrelay_ui_tab',
        'blendrelay_agent_backend',
        'blendrelay_antigravity_model',
        'blendrelay_antigravity_model_custom',
        'blendrelay_antigravity_path',
        'blendrelay_codex_model',
        'blendrelay_codex_model_custom',
        'blendrelay_codex_path',
        'blendrelay_claude_model',
        'blendrelay_claude_model_custom',
        'blendrelay_claude_path',
        'blendrelay_opencode_model',
        'blendrelay_opencode_model_custom',
        'blendrelay_opencode_path',
        'blendrelay_reference_image',
        'blendrelay_reference_images',
    ]
    for prop in props_to_del:
        if hasattr(bpy.types.Scene, prop):
            delattr(bpy.types.Scene, prop)
    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass

# Compatibility aliases
AF_OT_Connect = BR_OT_Connect
AF_OT_Disconnect = BR_OT_Disconnect
AF_OT_Checkpoint = BR_OT_Checkpoint
AF_OT_VerifyAndFix = BR_OT_VerifyAndFix
AF_OT_SendToAgent = BR_OT_SendToAgent
AF_OT_SendToCodex = BR_OT_SendToCodex
AF_OT_CancelAgent = BR_OT_CancelAgent
AF_OT_RefreshModels = BR_OT_RefreshModels
AF_OT_AttachReferenceImage = BR_OT_AttachReferenceImage
AF_OT_BrowseReferenceImage = BR_OT_BrowseReferenceImage
AF_OT_ClearReferenceImage = BR_OT_ClearReferenceImage
AF_OT_RemoveReferenceImage = BR_OT_RemoveReferenceImage
AF_FH_ImageDrop = BR_FH_ImageDrop
AF_OT_DrawSketch = BR_OT_DrawSketch
AF_OT_ClearSketch = BR_OT_ClearSketch
AF_OT_NewSketch = BR_OT_NewSketch
AF_OT_RestoreVersion = BR_OT_RestoreVersion
AF_OT_AppendPromptTag = BR_OT_AppendPromptTag
AF_OT_NewConversation = BR_OT_NewConversation
AF_OT_ClearPrompt = BR_OT_ClearPrompt
AF_OT_ClearStoredData = BR_OT_ClearStoredData
AF_OT_ToggleViewportHUD = BR_OT_ToggleViewportHUD
AF_OT_ResetHUDTransform = BR_OT_ResetHUDTransform
AF_PT_Main = BR_PT_Main
