# SPDX-License-Identifier: GPL-3.0-or-later
"""The BlendRelay AI editor: a chat interface in Blender's editor-type menu.

Blender's Python API cannot add new editor types, but every registered node-tree
type is listed in the editor-type menu. BlendRelay registers one and draws a chat
over the node editor's canvas: a centred conversation, a composer that grows with
the prompt, and chips that open Blender's own menus for the agent and model.
Input is handled by the viewport HUD's modal operator, which calls handle_event.
"""
import math
from pathlib import Path
import re
import threading
import time
import bpy
import gpu
from gpu_extras.batch import batch_for_shader
from . import agent_stream, chat_images, chat_store, conversation, setup_check
from . import viewport_hud as hud
from .prompt_editor import wrap_lines

TREE_ID = 'BlendRelayAITreeType'
TREE_NAME = 'BlendRelay AI'
ITEM_LIMIT = 600
MIN_WIDTH = 240  # Narrowest canvas the chat is drawn in, before UI scale.

STATE = {
    'handler': None,
    'bounds': {},        # region pointer -> hit boxes of the last draw
    'payload': {},       # click key -> data (suggestion text, text to copy)
    'hover': None,
    'pressed': None,     # the control the mouse button went down on
    'scroll': 0.0,       # pixels scrolled up from the newest message
    'scroll_drag': None, # {'region', 'grab'} while the conversation's scrollbar is held
    'content_h': 0.0,
    'expanded': set(),   # tool groups the user opened
    'areas': set(),      # AI areas already seen by the timer
    'sidebars': set(),   # AI areas whose sidebar was open at the last tick
    'lightbox': None,    # {'paths', 'index', 'region'} while a picture is shown large
    'history': None,     # what the History menu lists, read once when it opens
}
_items = []
_turn = {'start': 0.0, 'usage': '', 'open': False, 'checkpoint': '', 'thinking': ''}
_lock = threading.Lock()

# A calm neutral dark theme with one accent, close to Blender's own greys.
BG = (0.105, 0.110, 0.120, 1.0)
SURFACE = (0.150, 0.157, 0.172, 1.0)
SURFACE_HI = (0.200, 0.210, 0.228, 1.0)
BORDER = (0.255, 0.268, 0.292, 1.0)
TEXT = (0.900, 0.912, 0.930, 1.0)
MUTED = (0.600, 0.620, 0.660, 1.0)
FAINT = (0.430, 0.450, 0.490, 1.0)
ACCENT = (0.250, 0.700, 1.000, 1.0)
BUBBLE = (0.180, 0.200, 0.240, 1.0)
GOOD = (0.400, 0.850, 0.600, 1.0)
BAD = (1.000, 0.470, 0.470, 1.0)
TOOL = (0.700, 0.690, 0.920, 1.0)
WHITE = (1.0, 1.0, 1.0, 1.0)

SUGGESTIONS = (
    'Create a low-poly tree with a few rocks around it',
    'Light the selected object like a studio product shot',
    'Give the selected object a worn metal material',
    'Describe what is in this scene',
)


class BlendRelayAITree(bpy.types.NodeTree):
    """A chat with your AI agent, working in this scene"""
    bl_idname = TREE_ID
    bl_label = TREE_NAME
    bl_icon = 'SHADERFX'
    bl_use_group_interface = False  # No node-group socket panels in the sidebar.


# ── Conversation ─────────────────────────────────────────────────────────────

def _duration(seconds):
    seconds = max(0, int(round(seconds)))
    return f'{seconds}s' if seconds < 60 else f'{seconds // 60}m {seconds % 60:02d}s'


def add_activity(text, kind='text', images=None, label='', ref='', current=None):
    """Add an event of an agent run to the conversation. Safe to call from any thread.

    Kinds: user (with the image files sent along), text (anything the agent says: a
    note while it works, or its answer), final (the run's last answer; skipped when
    already shown), tool and tool_error (`text` is the tool's name, `label` what the
    agent said the call is for, `ref` names the call so that a later tool_label or
    tool_error can add to it), thinking (the agent is reasoning and has nothing to show
    yet; `text` is the token count so far, 'on', or empty when it is over), image (pictures
    the agent looked at,
    in `images`), usage, status, error, checkpoint (the scene version saved before this
    turn, which its Undo restores), end / failed / stopped to close a turn, and saved
    (the scene version written after a finished turn, counted in the chat's disk use).
    `current`, when given, is asked inside the lock whether the run is still the active one.
    """
    text = str(text or '').strip()
    paths = [str(path) for path in (images or ()) if path]
    now = time.time()
    with _lock:
        if current is not None and not current():
            return  # A stopped run: its last lines are only logged.
        if kind == 'thinking':
            # Arrives many times a minute and is not part of the conversation: nothing to save.
            _turn['thinking'] = text if _turn['open'] else ''
            return
        if kind not in ('usage', 'tool_label', 'checkpoint', 'saved'):
            _turn['thinking'] = ''  # It said or did something.
        if kind == 'user':
            if not text:
                return
            _items.append(dict(kind='user', text=text, images=paths))
            _turn.update(start=now, usage='', open=True, checkpoint='')
            STATE['scroll'] = 0.0
        elif kind == 'checkpoint':
            if _turn['open']:
                _turn['checkpoint'] = text
        elif kind == 'saved':
            # The checkpoint written after a finished run belongs to the turn that just closed.
            footer = next((item for item in reversed(_items) if item['kind'] == 'footer'), None)
            if footer is None or not text or _turn['open']:
                return
            footer['saved'] = text
        elif kind == 'image':
            if not _turn['open']:
                return  # A capture for another MCP client, not for this conversation.
            shown = set()
            for item in reversed(_items):
                if item['kind'] == 'user':
                    break
                if item['kind'] == 'images':
                    shown.update(item['paths'])
            paths = [path for path in dict.fromkeys(paths) if path not in shown]
            if paths:
                _items.append(dict(kind='images', paths=paths))
        elif kind in ('text', 'final'):
            if not text:
                return
            for item in reversed(_items):
                if item['kind'] == 'user':
                    break
                if item['kind'] == 'text' and (item['text'] == text or (kind == 'final' and text in item['text'])):
                    return
            _items.append(dict(kind='text', text=text))
        elif kind in ('tool', 'tool_error', 'tool_label'):
            label = str(label or '').strip()
            known = None
            if ref:
                for item in reversed(_items):
                    if item['kind'] == 'user':
                        break
                    if item['kind'] == 'tool' and item.get('ref') == ref:
                        known = item
                        break
            if known is not None:
                # More about a call that is already shown: what it is for, or that it failed.
                if label and not known.get('label'):
                    known['label'] = label
                if kind == 'tool_error':
                    known['ok'] = False
            elif text and kind != 'tool_label':
                _items.append(dict(kind='tool', text=text, label=label, ref=str(ref or ''), ok=kind == 'tool'))
        elif kind == 'usage':
            if text:
                _turn['usage'] = text
        elif kind in ('end', 'failed', 'stopped'):
            if not _turn['open']:
                return
            took = _duration(now - _turn['start'])
            label = {'end': f'Finished in {took}', 'failed': f'Failed after {took}',
                     'stopped': f'Stopped after {took}'}[kind]
            if _turn['usage']:
                label += ' · ' + _turn['usage']
            _items.append(dict(kind='footer', text=label, state=kind, checkpoint=_turn['checkpoint']))
            _turn['open'] = False
        elif kind == 'error':
            if text:
                _items.append(dict(kind='error', text=text))
        else:
            if text and not (_items and _items[-1]['kind'] == 'status' and _items[-1]['text'] == text):
                _items.append(dict(kind='status', text=text))
        _trim()
        _chat.update(dirty=True, changed=now)


def _trim():
    """Keep the chat under ITEM_LIMIT items without losing a turn. Call with _lock held.

    The chat is saved as it is here, so whole turns (and their Undo checkpoints) must stay:
    the tool rows and pictures of earlier turns go first, oldest first. Only a chat that is
    still too long after that loses its oldest turns, whole, from a message on.
    """
    excess = len(_items) - ITEM_LIMIT
    if excess <= 0:
        return
    last_user = max((index for index, item in enumerate(_items) if item['kind'] == 'user'), default=0)
    kept = []
    for index, item in enumerate(_items):
        if excess > 0 and index < last_user and item['kind'] in ('tool', 'images'):
            excess -= 1
            continue
        kept.append(item)
    if len(kept) > ITEM_LIMIT:
        starts = [index for index, item in enumerate(kept) if item['kind'] == 'user']
        cut = next((index for index in starts if len(kept) - index <= ITEM_LIMIT), starts[-1] if starts else 0)
        kept = kept[cut:]
    _items[:] = kept


def clear_activity():
    with _lock:
        _items.clear()
        _turn.update(start=0.0, usage='', open=False, checkpoint='', thinking='')
    STATE['scroll'] = 0.0
    STATE['expanded'].clear()
    STATE['payload'].clear()
    STATE['lightbox'] = None


def turns_after(version_id):
    """How many later turns go too when the turn that started from this checkpoint is undone."""
    with _lock:
        live = [item for item in _items if item['kind'] == 'footer' and not item.get('undone')]
    for index, item in enumerate(live):
        if item.get('checkpoint') == version_id:
            return len(live) - index - 1
    return 0


def mark_undone(version_id, saved=True, other_scenes=(), from_copy=False, replace=''):
    """The scene went back to this checkpoint: mark its turn, and every later one, as undone."""
    with _lock:
        found = False
        for item in _items:
            if item['kind'] == 'footer':
                found = found or item.get('checkpoint') == version_id
                if found:
                    item['undone'] = True
        if found:
            if saved:
                note = ', and your file is saved that way.'
            elif other_scenes:
                note = ('. The whole file went back, its other scenes too, so it is open as a working copy and '
                        'your file is unchanged: keep it with "Replace" in the BlendRelay panel if that is what you want.')
            elif from_copy:
                note = ('. This was already a working copy, so it opened as another one and your file is unchanged: '
                        'keep it with "Replace" in the BlendRelay panel if that is what you want.')
            elif replace:
                note = (f'. It is open as a working copy and {replace} is unchanged: keep it with '
                        f'"Replace {replace}" in the BlendRelay panel if that is what you want.')
            else:
                note = '. It is open as a working copy: use File > Save As to keep it under your own file name.'
            _items.append(dict(kind='status', text='Undone. The scene is back to how it was before that message' + note))
            _chat.update(dirty=True, changed=time.time())
    STATE['scroll'] = 0.0
    tag_redraw()
    return found


def activity():
    with _lock:
        return list(_items)


def tool_name(item):
    """A tool call as the chat words it: what the agent said it is for, else the tool's name."""
    return item.get('label') or agent_stream.tool_title(item['text'])


def thinking():
    """'' unless the agent is reasoning right now; then how much so far ("10,600 tokens"), or 'on'."""
    value = _turn.get('thinking') or ''
    return f'{int(value):,} tokens' if value.isdigit() else value


def current_step():
    """What the agent is doing right now: its newest tool call, until it says or does something else."""
    if thinking():
        return 'Thinking'
    with _lock:
        for item in reversed(_items):
            if item['kind'] == 'tool':
                return tool_name(item)
            if item['kind'] != 'images':
                break
    return ''


# ── Saved chats ──────────────────────────────────────────────────────────────
# The conversation belongs to the scene. It is written to the scene's BlendRelay data
# folder shortly after it changes, and read back when that scene is opened again.
_chat = {'id': '', 'key': None, 'folder': '', 'created': 0.0, 'dirty': False, 'changed': 0.0, 'saved': 0.0}


def _chat_place(scene):
    """The scene's identity and its chat folder; ('', None) for a scene no agent has worked in."""
    key = scene.get('blendrelay_workspace_id') if scene else ''
    if not (isinstance(key, str) and re.fullmatch(r'[0-9a-f]{32}', key)):
        return '', None
    from . import bridge_ui
    data = bridge_ui.STATE.get('root') or getattr(scene, 'blendrelay_runtime_dir', '') or bridge_ui.default_root()
    return key, Path(data).resolve() / 'workspaces' / key / 'chats'


def _sessions_path():
    return Path(_chat['folder']).parent / 'conversations' / 'state.json'


def _save_chat():
    """Write the conversation to its scene's folder. Main thread only."""
    if not (_chat['dirty'] and _chat['folder']):
        return
    with _lock:
        items = chat_store.clean(_items)
        checkpoint = _turn['checkpoint'] if _turn['open'] else ''
    now = time.time()
    try:
        if items:
            if not _chat['id']:
                _chat.update(id=chat_store.new_id(), created=now)
            chat_store.save(_chat['folder'], _chat['id'], items, _chat['created'],
                            conversation.load(_sessions_path()), checkpoint, now)
        else:
            chat_store.set_current(_chat['folder'], '')
    except (OSError, ValueError) as error:
        print('[BlendRelay] The chat could not be saved:', error, flush=True)
    _chat.update(dirty=False, saved=now)


def _show_chat(key, folder, data):
    """Replace the conversation on screen with a saved one, or with an empty one."""
    items = list(data['items']) if data else []
    if data and data.get('interrupted'):
        # Blender closed, or another file was opened, while the agent was still working.
        items.append(dict(kind='footer', text='Interrupted', state='stopped', checkpoint=data.get('checkpoint', '')))
    with _lock:
        _items[:] = items
        _turn.update(start=0.0, usage='', open=False, checkpoint='', thinking='')
    _chat.update(id=data['id'] if data else '', key=key, folder=str(folder) if folder else '',
                 created=data.get('created', 0.0) if data else 0.0, dirty=False)
    STATE['scroll'] = 0.0
    STATE['expanded'].clear()
    STATE['payload'].clear()
    STATE['lightbox'] = None
    tag_redraw()


def _sync_chat(scene):
    """Follow the open scene: load its chat when the scene changes, save the chat when it changed."""
    from . import bridge_ui, general
    try:
        # A copied scene gets its own identity, and its own chat.
        general.separate_copied_scenes(bridge_ui.STATE.get('root') or getattr(scene, 'blendrelay_runtime_dir', ''))
    except (AttributeError, RuntimeError):
        pass
    key, folder = _chat_place(scene)
    if key != _chat['key']:
        # A task belongs to its scene: stop it first, so that its turn closes in its own chat.
        # One that has just ended is wrapped up first, so its answer lands in its own chat.
        bridge_ui.check_agent()
        bridge_ui.stop_run_if_scene_changed()
        with _lock:
            started = bool(_items)
        if _chat['key'] == '' and key and started:
            # The scene got its identity with its first message: this chat is that scene's.
            _chat.update(key=key, folder=str(folder), dirty=True)
        else:
            with _lock:
                if _turn['open']:
                    # Its run was stopped when the other file opened; the turn ends in its own chat.
                    _items.append(dict(kind='footer', text='Interrupted · another scene was opened',
                                       state='stopped', checkpoint=_turn['checkpoint']))
                    _turn.update(open=False, thinking='')
                    _chat.update(dirty=True, changed=time.time())
            _save_chat()  # Into the folder of the scene that was open until now.
            _show_chat(key, folder, chat_store.current(folder) if folder else None)
    if _chat['dirty']:
        now = time.time()
        if not _turn['open'] or now - _chat['changed'] > .8 or now - _chat['saved'] > 5.0:
            _save_chat()


def shown_chat():
    """The identity of the scene whose chat is on screen ('' for a scene without one)."""
    return _chat['key'] or ''


def follow_scene(scene):
    """Show `scene`'s chat now, rather than at the next tick. Main thread only."""
    _sync_chat(scene)


def new_chat():
    """Put the conversation away (it stays in History) and start an empty one."""
    _save_chat()
    clear_activity()
    _chat.update(id='', created=0.0, dirty=False)
    if _chat['folder']:
        try:
            chat_store.set_current(_chat['folder'], '')
            conversation.replace(_sessions_path(), {})  # The agent starts fresh as well.
        except OSError as error:
            print('[BlendRelay] The new chat could not be recorded:', error, flush=True)


def history():
    """Saved chats of this scene, newest first, with `current` set on the one that is open."""
    if not _chat['folder']:
        return []
    _save_chat()
    return [dict(entry, current=entry['id'] == _chat['id']) for entry in chat_store.listing(_chat['folder'])]


def history_with_sizes(limit=None):
    """The History menu's contents: the chats with the disk space each one uses, and the total.

    A file two chats share (the same pasted picture) counts for both, and once in the total.
    """
    chats = history()[:limit]
    everything = {}
    for entry in chats:
        used = chat_store.files(_chat['folder'], entry['id'])
        entry['bytes'] = sum(used.values())
        everything.update(used)
    return dict(chats=chats, total=sum(everything.values()))


def open_chat(chat_id):
    """Bring an earlier chat back, with the agent conversation it had."""
    if _running():
        _flash('Stop the task before opening another chat.')
        return False
    if chat_id == _chat['id']:
        return True
    data = chat_store.load(_chat['folder'], chat_id) if _chat['folder'] else None
    if not data:
        _flash('That chat is no longer available')
        return False
    _save_chat()
    folder = Path(_chat['folder'])
    _show_chat(_chat['key'], folder, data)
    try:
        chat_store.set_current(folder, chat_id)
        conversation.replace(_sessions_path(), data['sessions'])
    except OSError as error:
        print('[BlendRelay] The chat was opened but could not be made current:', error, flush=True)
    return True


def _refresh_setup(scene):
    """Keep the welcome screen's setup checklist current for the agent that is selected."""
    from . import bridge_ui
    agent = getattr(scene, 'blendrelay_agent_backend', '')
    prop, default = bridge_ui.AGENT_PATHS.get(agent, ('', None))
    configured = getattr(scene, prop, '').strip() if prop else ''
    if default and setup_check.due(agent, configured):
        setup_check.refresh(agent, bridge_ui.agent_display_name(agent), configured, default())


# ── Finding editors ──────────────────────────────────────────────────────────

def is_ai_space(space):
    return getattr(space, 'type', '') == 'NODE_EDITOR' and getattr(space, 'tree_type', '') == TREE_ID


def is_ai_area(area):
    return area.type == 'NODE_EDITOR' and is_ai_space(area.spaces.active)


def ai_areas(screen=None):
    screens = [screen] if screen else [w.screen for w in bpy.context.window_manager.windows]
    for item in screens:
        if not item:
            continue
        for area in item.areas:
            if is_ai_area(area):
                yield area


def any_open(context=None):
    return any(True for _ in ai_areas())


def captured(context):
    """(area, region) of the chat whose scrollbar is being dragged, else None.

    A held scrollbar keeps the mouse wherever it goes, as scrollbars do: the thumb sits
    at the edge of the editor, and a drag leaves the editor easily.
    """
    drag = STATE['scroll_drag']
    if not drag:
        return None
    for area in ai_areas(getattr(context, 'screen', None)):
        for region in area.regions:
            if region.type == 'WINDOW' and region.as_pointer() == drag['region']:
                return area, region
    STATE['scroll_drag'] = None  # The editor was closed while it was held.
    return None


def _scroll_thumb_to(bar, thumb_y):
    """Scroll the conversation so that its scrollbar thumb starts at `thumb_y`."""
    travel = bar['travel']
    fraction = (thumb_y - bar['low']) / travel if travel > 0 else 0.0
    STATE['scroll'] = max(0.0, min(1.0, fraction)) * bar['limit']


def region_at(context, mx, my):
    """The AI editor's main region under the mouse, as (area, region), or (None, None)."""
    screen = getattr(context, 'screen', None)
    if not screen:
        return None, None
    for area in ai_areas(screen):
        if not (area.x <= mx < area.x + area.width and area.y <= my < area.y + area.height):
            continue
        # An open sidebar or toolbar can overlap the canvas; its clicks belong to Blender.
        if any(other.type != 'WINDOW' and other.width > 1 and other.height > 1
               and other.x <= mx < other.x + other.width and other.y <= my < other.y + other.height
               for other in area.regions):
            return None, None
        for region in area.regions:
            if region.type == 'WINDOW' and region.x <= mx < region.x + region.width and region.y <= my < region.y + region.height:
                return area, region
    return None, None


def tag_redraw():
    try:
        for area in ai_areas():
            area.tag_redraw()
    except (AttributeError, ReferenceError):
        pass


def _tree():
    tree = bpy.data.node_groups.get(TREE_NAME)
    if tree is None or tree.bl_idname != TREE_ID:
        tree = bpy.data.node_groups.new(TREE_NAME, TREE_ID)
    return tree


def _running():
    from . import bridge_ui
    return bool(bridge_ui.STATE.get('agent_process') or bridge_ui.STATE.get('codex_process'))


def set_sidebar(window, area, show):
    """Show or hide an area's sidebar at once, from a timer.

    Blender fades a sidebar in or out when its area is the one in context. Started from
    a timer, that fade can end with a sidebar left open that was told to close, which is
    how a new chat came up covered by the node editor's Tool tab. With another area in
    context the change is immediate, and a value that is already right is left alone.
    """
    space = area.spaces.active
    if bool(space.show_region_ui) == bool(show):
        return
    other = next((item for item in window.screen.areas if item != area), area)
    with bpy.context.temp_override(window=window, screen=window.screen, area=other):
        space.show_region_ui = show


def _tick():
    """Give empty AI editors a tree (so the header shows its name, not New) and keep them redrawn."""
    if STATE['handler'] is None:
        return None
    found = False
    try:
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if not is_ai_area(area):
                    continue
                found = True
                space = area.spaces.active
                if space.node_tree is None and not getattr(space, 'pin', False):
                    space.node_tree = _tree()
                if getattr(space, 'show_region_toolbar', False):
                    # The node tools have nothing to act on and would cover the chat header.
                    with bpy.context.temp_override(window=window, screen=window.screen, area=area):
                        space.show_region_toolbar = False
                pointer = area.as_pointer()
                if pointer not in STATE['areas']:
                    # An editor that has just become a chat starts with its sidebar closed. A node
                    # editor switched to BlendRelay AI keeps the sidebar it had, open on its Tool
                    # tab, and that would cover the chat.
                    STATE['areas'].add(pointer)
                    set_sidebar(window, area, False)
                # However the sidebar is opened later (Settings, N), it starts on the BlendRelay
                # tab: the node editor's own tabs have nothing to show here.
                shown = next((region for region in area.regions if region.type == 'UI' and region.width > 1), None)
                if not (space.show_region_ui and shown):
                    STATE['sidebars'].discard(pointer)
                elif pointer not in STATE['sidebars']:
                    try:
                        with bpy.context.temp_override(window=window, screen=window.screen, area=area, region=shown):
                            shown.active_panel_category = 'BlendRelay'
                        STATE['sidebars'].add(pointer)
                    except (AttributeError, RuntimeError, TypeError, ValueError):
                        pass  # A sidebar only knows its tabs after it has been drawn once; try again.
                area.tag_redraw()
        # Forget areas that are no longer chats, in any workspace, so one that becomes a chat
        # again counts as new. Workspaces that are not on screen keep their state.
        STATE['areas'] &= {area.as_pointer() for screen in bpy.data.screens for area in screen.areas
                           if is_ai_area(area)}
        scene = getattr(bpy.context, 'scene', None)
        if scene is not None:
            _sync_chat(scene)
        if found:
            hud.ensure_hud_modal()
            chat_images.load_pending()
            if scene is not None:
                _refresh_setup(scene)
    except (AttributeError, OSError, ReferenceError, RuntimeError, TypeError, ValueError):
        pass
    if found and chat_images.pending():
        return .05
    return .1 if found and _running() else .25


# ── Drawing primitives ───────────────────────────────────────────────────────

def _ui_scale():
    try:
        return max(.5, min(4.0, bpy.context.preferences.system.ui_scale))
    except AttributeError:
        return 1.0


def _measure(text, size):
    return hud._prompt_measure(text, size)


def _wrap(text, width, size):
    text = text.replace('\t', '    ')
    return [text[line.start:line.end].rstrip(' ')
            for line in wrap_lines(text, max(8, width), lambda value: _measure(value, size))]


def _fit(text, width, size):
    """Shorten text with an ellipsis so it fits `width`."""
    if _measure(text, size) <= width:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if _measure(text[:middle].rstrip() + '…', size) <= width:
            low = middle
        else:
            high = middle - 1
    return text[:low].rstrip() + '…' if low else ''


def _baseline(top, line_height, size):
    return top - line_height / 2 - size * .35


def _box(x, y, w, h, radius, fill, border=None, width=1.0):
    hud._draw_rounded_box(x, y, w, h, radius, fill_color=fill, border_color=border, border_width=width)


def _lines(points, color, width):
    """A polyline with real thickness on every graphics backend."""
    gpu.state.blend_set('ALPHA')
    try:
        shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
        shader.bind()
        shader.uniform_float('viewportSize', gpu.state.viewport_get()[2:])
        shader.uniform_float('lineWidth', max(1.0, width))
        shader.uniform_float('color', color)
        batch_for_shader(shader, 'LINE_STRIP', {'pos': [(x, y, 0.0) for x, y in points]}).draw(shader)
    except (ValueError, TypeError, AttributeError):
        shader = gpu.shader.from_builtin('UNIFORM_COLOR')
        shader.bind()
        shader.uniform_float('color', color)
        batch_for_shader(shader, 'LINE_STRIP', {'pos': list(points)}).draw(shader)
    gpu.state.blend_set('NONE')


def _text(text, x, y, size, color):
    hud._draw_text(text, x, y, size=size, color=color)


def _alpha(color, alpha):
    return color[:3] + (alpha,)


def _click(bounds, key, rect, clip=False, payload=None):
    bounds['click'][key] = rect
    if clip:
        bounds['clip'].add(key)
    if payload is not None:
        STATE['payload'][key] = payload
    return STATE['hover'] == key


# ── Conversation layout ──────────────────────────────────────────────────────

def _cached(item, key, build):
    cache = item.setdefault('_cache', {})
    if key not in cache:
        cache.clear()
        cache[key] = build()
    return cache[key]


def _inline(text):
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
    text = re.sub(r'__(.+?)__', r'\1', text)
    return re.sub(r'`([^`]*)`', r'\1', text)


def _answer_rows(item, width, s):
    """An agent answer as drawable rows: (text, indent, style, marker). Light Markdown only."""
    def build():
        rows, code = [], False
        gap = ('', 0, 'gap', '')
        for raw in item['text'].replace('\t', '    ').split('\n'):
            stripped = raw.strip()
            if stripped.startswith('```'):
                code = not code
                continue
            if code:
                rows.extend((line, 10 * s, 'code', '') for line in _wrap(raw.rstrip() or ' ', width - 20 * s, 12 * s))
                continue
            if not stripped:
                if rows and rows[-1][2] != 'gap':
                    rows.append(gap)
                continue
            heading = re.match(r'^#{1,6}\s+(.*)', stripped)
            bullet = re.match(r'^[-*•]\s+(.*)', stripped)
            number = re.match(r'^(\d+)[.)]\s+(.*)', stripped)
            if heading:
                if rows and rows[-1][2] != 'gap':
                    rows.append(gap)
                rows.extend((line, 0, 'heading', '') for line in _wrap(_inline(heading.group(1)), width, 14 * s))
            elif bullet or number:
                marker = '•' if bullet else number.group(1) + '.'
                body = _inline((bullet or number).group(2 if number else 1))
                indent = max(16 * s, _measure(marker + ' ', 13 * s) + 4 * s)
                for index, line in enumerate(_wrap(body, width - indent, 13 * s)):
                    rows.append((line, indent, 'text', marker if index == 0 else ''))
            else:
                rows.extend((line, 0, 'text', '') for line in _wrap(_inline(stripped), width, 13 * s))
        while rows and rows[-1][2] == 'gap':
            rows.pop()
        return rows
    return _cached(item, ('answer', round(width), round(s, 3)), build)


def _row_height(style, s):
    return {'gap': 9 * s, 'heading': 25 * s, 'code': 18 * s}.get(style, 20 * s)


def _blocks(items, running):
    """Group conversation items into drawable blocks.

    A run of tool calls becomes one collapsible group; the pictures the agent looked at
    during that run follow it as one strip. What the agent says before more work is a
    note along the way; what it says last is its answer.
    """
    notes, work_follows = set(), False
    for item in reversed(items):
        if item['kind'] in ('user', 'footer', 'status'):
            work_follows = False  # A new turn, or a new pass over the same request.
        elif item['kind'] == 'tool':
            work_follows = True
        elif item['kind'] == 'text' and work_follows:
            notes.add(id(item))
    blocks, answer, said, index = [], [], [], 0
    while index < len(items):
        item = items[index]
        if item['kind'] in ('tool', 'images'):
            end = index
            while end < len(items) and items[end]['kind'] in ('tool', 'images'):
                end += 1
            tools = [entry for entry in items[index:end] if entry['kind'] == 'tool']
            pictures = [entry for entry in items[index:end] if entry['kind'] == 'images']
            if tools:
                blocks.append(dict(type='tools', items=tools, key=f'tools:{id(tools[0])}',
                                   live=running and end == len(items)))
            if pictures:
                blocks.append(dict(type='images', key=f'img:{id(pictures[0])}',
                                   paths=[path for entry in pictures for path in entry['paths']]))
            index = end
            continue
        if item['kind'] == 'user':
            answer, said = [], []
        elif item['kind'] == 'text':
            said.append(item['text'])
            if id(item) not in notes:
                answer.append(item['text'])
        block = dict(type=item['kind'], item=item, note=id(item) in notes)
        if item['kind'] == 'footer':
            # Copy takes the answer; a turn that ended without one gives what was said.
            block['copy'] = '\n\n'.join(answer or said)
        blocks.append(block)
        index += 1
    return blocks


def _tool_rows(block):
    """(visible tool items, number hidden above them) for an open tool group."""
    items = block['items']
    limit = 5 if block['live'] else 40
    return items[-limit:], max(0, len(items) - limit)


# ── Pictures ─────────────────────────────────────────────────────────────────

USER_PICTURE = 72  # Height of the pictures above a message, before UI scale.


def _tiles(paths, width, height, s, rows=1, narrowest=.75, widest=1.9):
    """Lay pictures out left to right in rows of one height.

    Returns ([(index, x, row, tile width)], number of pictures left out).
    """
    gap = 8 * s
    tiles, x, row = [], 0.0, 0
    for index, path in enumerate(paths):
        tile_w = min(width, height * max(narrowest, min(widest, chat_images.aspect(path))))
        if x and x + tile_w > width:
            row, x = row + 1, 0.0
            if row >= rows:
                break
        tiles.append((index, x, row, tile_w))
        x += tile_w + gap
    return tiles, len(paths) - len(tiles)


def _picture_layout(paths, width, s):
    """(tile height, tiles, left out) for an agent's pictures: one large, several as a strip."""
    if len(paths) == 1:
        ratio = max(.5, min(2.4, chat_images.aspect(paths[0])))
        height = min(210 * s, width / ratio)
        return height, [(0, 0.0, 0, height * ratio)], 0
    # Sized so that two or three sit side by side even in a narrow editor.
    columns = 3 if len(paths) >= 3 and width >= 420 * s else 2
    ratios = sorted((max(.75, min(1.9, chat_images.aspect(path))) for path in paths), reverse=True)
    height = min(112 * s, (width - (columns - 1) * 8 * s) / sum(ratios[:columns]) - 1)
    tiles, hidden = _tiles(paths, width, height, s, rows=2)
    return height, tiles, hidden


def _draw_tile(bounds, key, paths, index, x, y, w, h, s, radius, clip=False, more=0):
    """One picture that opens large on a click; `more` dims it and counts the ones not shown."""
    hover = _click(bounds, key, (x, y, w, h), clip=clip, payload=(paths, index))
    state = chat_images.draw(paths[index], x, y, w, h, radius, cover=True)
    if state != 'ready':
        _box(x, y, w, h, radius, SURFACE)
        if state == 'failed':
            hud._draw_text_centered(_fit('Image unavailable', w - 8 * s, 10.5 * s), x, y, w, h,
                                    size=10.5 * s, color=FAINT)
    if more:
        _box(x, y, w, h, radius, (0.0, 0.0, 0.0, 0.58))
        hud._draw_text_centered(f'+{more}', x, y, w, h, size=14 * s, color=WHITE)
    _box(x, y, w, h, radius, _alpha(BG, 0.0), _alpha(ACCENT, .9) if hover else BORDER, max(1.0, s))
    return hover


def _draw_eye(x, mid, s, color):
    upper = [(0, 0), (3, 2.8), (6.5, 3.8), (10, 2.8), (13, 0)]
    outline = upper + [(px, -py) for px, py in reversed(upper[:-1])]
    _lines([(x + px * s, mid + py * s) for px, py in outline], color, 1.3 * s)
    hud._draw_circle(x + 6.5 * s, mid, 1.7 * s, color)


def _block_height(block, width, s):
    kind = block['type']
    if kind == 'user':
        lines = _cached(block['item'], ('user', round(width), round(s, 3)),
                        lambda: _wrap(block['item']['text'], min(width * .84, width - 36 * s) - 28 * s, 13 * s))
        pictures = (USER_PICTURE + 8) * s if block['item'].get('images') else 0
        return len(lines) * 20 * s + 18 * s + pictures
    if kind == 'images':
        height, tiles, _hidden = _picture_layout(block['paths'], width, s)
        rows = tiles[-1][2] + 1
        return 24 * s + rows * height + (rows - 1) * 8 * s
    if kind == 'text':
        return sum(_row_height(row[2], s) for row in _answer_rows(block['item'], width, s))
    if kind == 'tools':
        if not (block['live'] or block['key'] in STATE['expanded']):
            return 24 * s
        shown, hidden = _tool_rows(block)
        return 24 * s + (len(shown) + (1 if hidden else 0)) * 20 * s
    if kind == 'error':
        lines = _cached(block['item'], ('error', round(width), round(s, 3)),
                        lambda: _wrap(block['item']['text'], width - 28 * s, 12 * s))
        return len(lines) * 19 * s + 20 * s
    if kind == 'status':
        return len(_status_lines(block['item'], width, s)) * 18 * s
    return 18 * s  # footer


def _status_lines(item, width, s):
    """A status line, wrapped: some (what Undo did to the file) are too long for one line."""
    return _cached(item, ('status', round(width), round(s, 3)), lambda: _wrap(item['text'], width, 11.5 * s))


def _draw_block(block, x, top, width, s, bounds):
    kind = block['type']
    if kind == 'user':
        item = block['item']
        pictures = item.get('images')
        if pictures:
            # What was sent along, above the message like in any chat.
            tall = USER_PICTURE * s
            tiles, hidden = _tiles(pictures, width, tall, s)
            start = x + width - (tiles[-1][1] + tiles[-1][3])
            for index, tx, _row, tile_w in tiles:
                _draw_tile(bounds, f'img:{id(item)}:{index}', pictures, index, start + tx, top - tall, tile_w, tall,
                           s, 10 * s, clip=True, more=hidden if index == tiles[-1][0] else 0)
            top -= tall + 8 * s
        lines = item['_cache'][('user', round(width), round(s, 3))]
        bubble_w = max(_measure(line, 13 * s) for line in lines) + 28 * s
        bubble_h = len(lines) * 20 * s + 18 * s
        bx = x + width - bubble_w
        _box(bx, top - bubble_h, bubble_w, bubble_h, 14 * s, BUBBLE)
        for index, line in enumerate(lines):
            _text(line, bx + 14 * s, _baseline(top - 9 * s - index * 20 * s, 20 * s, 13 * s), 13 * s, TEXT)
    elif kind == 'text':
        rows = _answer_rows(block['item'], width, s)
        y = top
        code_top = None
        for index, (text, indent, style, marker) in enumerate(rows):
            height = _row_height(style, s)
            if style == 'code' and code_top is None:
                code_top = y
                run = 0
                while index + run < len(rows) and rows[index + run][2] == 'code':
                    run += 1
                _box(x, y - run * height - 6 * s, width, run * height + 12 * s, 7 * s, SURFACE)
            if style != 'code':
                code_top = None
            # A note along the way is quieter than the answer, at the same size so that
            # nothing moves when the agent goes on working after it.
            note = block.get('note')
            if style == 'heading':
                _text(text, x, _baseline(y - 4 * s, 21 * s, 14 * s), 14 * s, TEXT if note else WHITE)
            elif style == 'code':
                _text(text, x + indent, _baseline(y, height, 12 * s), 12 * s,
                      MUTED if note else (0.80, 0.86, 0.92, 1.0))
            elif style == 'text':
                if marker:
                    _text(marker, x + 2 * s, _baseline(y, height, 13 * s), 13 * s, FAINT if note else MUTED)
                _text(text, x + indent, _baseline(y, height, 13 * s), 13 * s, MUTED if note else TEXT)
            y -= height
    elif kind == 'tools':
        items = block['items']
        opened = block['live'] or block['key'] in STATE['expanded']
        failed = sum(1 for item in items if not item['ok'])
        count = len(items)
        label = (f'Using tools · {count}' if block['live'] else f"Used {count} tool{'s' if count != 1 else ''}")
        if count == 1 and not opened:
            # One step says more by its name than by being counted.
            label = _fit(tool_name(items[0]), width - 110 * s, 12 * s)
        hover = False
        if not block['live']:
            rect = (x - 6 * s, top - 24 * s, _measure(label, 12 * s) + 110 * s, 24 * s)
            hover = _click(bounds, block['key'], rect, clip=True)
        color = TEXT if hover else MUTED
        mid = top - 12 * s
        if opened:
            _lines([(x + 1 * s, mid + 2 * s), (x + 5 * s, mid - 2 * s), (x + 9 * s, mid + 2 * s)], color, 1.5 * s)
        else:
            _lines([(x + 3 * s, mid + 4 * s), (x + 7 * s, mid), (x + 3 * s, mid - 4 * s)], color, 1.5 * s)
        _text(label, x + 16 * s, _baseline(top, 24 * s, 12 * s), 12 * s, color)
        if failed:
            _text(f'· {failed} failed', x + 16 * s + _measure(label + ' ', 12 * s), _baseline(top, 24 * s, 12 * s),
                  12 * s, BAD)
        if opened:
            shown, hidden = _tool_rows(block)
            y = top - 24 * s
            rows = len(shown) + (1 if hidden else 0)
            _lines([(x + 5 * s, y - 2 * s), (x + 5 * s, y - rows * 20 * s + 4 * s)], BORDER, 1.0)
            if hidden:
                _text(f'{hidden} earlier', x + 18 * s, _baseline(y, 20 * s, 11.5 * s), 11.5 * s, FAINT)
                y -= 20 * s
            for item in shown:
                cy = y - 10 * s
                if item['ok']:
                    _lines([(x + 16 * s, cy), (x + 19 * s, cy - 3 * s), (x + 25 * s, cy + 4 * s)], GOOD, 1.5 * s)
                else:
                    _lines([(x + 16 * s, cy + 4 * s), (x + 24 * s, cy - 4 * s)], BAD, 1.5 * s)
                    _lines([(x + 16 * s, cy - 4 * s), (x + 24 * s, cy + 4 * s)], BAD, 1.5 * s)
                name, room = tool_name(item), width - 40 * s
                shown = _fit(name, room, 12 * s)
                _text(shown, x + 32 * s, _baseline(y, 20 * s, 12 * s), 12 * s, TOOL if item['ok'] else BAD)
                tool = agent_stream.tool_title(item['text'])
                used = _measure(shown, 12 * s) + 12 * s
                if shown == name and name != tool and used + _measure(tool, 11 * s) <= room:
                    # Beside what the call is for, the tool that did it.
                    _text(tool, x + 32 * s + used, _baseline(y, 20 * s, 11 * s), 11 * s, FAINT)
                y -= 20 * s
    elif kind == 'images':
        paths = block['paths']
        height, tiles, hidden = _picture_layout(paths, width, s)
        label = ('Looked at the viewport' if len(paths) == 1 else f'Looked at the scene · {len(paths)} views')
        _draw_eye(x, top - 12 * s, s, MUTED)
        _text(_fit(label, width - 22 * s, 12 * s), x + 20 * s, _baseline(top, 24 * s, 12 * s), 12 * s, MUTED)
        for index, tx, row, tile_w in tiles:
            ty = top - 24 * s - row * (height + 8 * s) - height
            _draw_tile(bounds, f"{block['key']}:{index}", paths, index, x + tx, ty, tile_w, height, s, 10 * s,
                       clip=True, more=hidden if index == tiles[-1][0] else 0)
    elif kind == 'error':
        lines = block['item']['_cache'][('error', round(width), round(s, 3))]
        height = len(lines) * 19 * s + 20 * s
        _box(x, top - height, width, height, 10 * s, (0.30, 0.11, 0.12, 0.60), (0.80, 0.32, 0.32, 0.55), max(1.0, s))
        for index, line in enumerate(lines):
            _text(line, x + 14 * s, _baseline(top - 10 * s - index * 19 * s, 19 * s, 12 * s), 12 * s,
                  (1.0, 0.76, 0.76, 1.0))
    elif kind == 'footer':
        item = block['item']
        undone = item.get('undone')
        color = FAINT if undone else {'failed': _alpha(BAD, .8), 'stopped': MUTED}.get(item.get('state'), FAINT)
        # Actions sit at the right: Copy the answer, Undo what this turn changed in the scene.
        actions = [('copy', 'Copy', block.get('copy'))]
        if not undone:
            actions.append(('undo', 'Undo', item.get('checkpoint')))
        right = x + width
        for name, label, payload in actions:
            if not payload:
                continue
            label_w = _measure(label, 11 * s)
            hover = _click(bounds, f'{name}:{id(item)}', (right - label_w - 8 * s, top - 20 * s, label_w + 14 * s, 22 * s),
                           clip=True, payload=payload)
            _text(label, right - label_w, _baseline(top, 18 * s, 11 * s), 11 * s, TEXT if hover else MUTED)
            right -= label_w + 18 * s
        text = item['text'] + (' · Undone' if undone else '')
        _text(_fit(text, right - x - 6 * s, 11 * s), x, _baseline(top, 18 * s, 11 * s), 11 * s, color)
    elif kind == 'status':
        for index, line in enumerate(_status_lines(block['item'], width, s)):
            _text(line, x, _baseline(top - index * 18 * s, 18 * s, 11.5 * s), 11.5 * s, FAINT)
    else:
        _text(_fit(block['item']['text'], width, 11.5 * s), x, _baseline(top, 18 * s, 11.5 * s), 11.5 * s, FAINT)


def _draw_working(x, top, s, agent):
    from . import bridge_ui
    now = time.monotonic()
    for index in range(3):
        phase = (math.sin(now * 5.0 - index * .9) + 1) / 2
        hud._draw_circle(x + 5 * s + index * 11 * s, top - 12 * s, (2.6 + phase) * s, _alpha(ACCENT, .35 + .65 * phase))
    # Long reasoning sends nothing to show, and a quiet chat looks stuck: say that it is thinking.
    thought = thinking()
    label = f'{agent} is thinking' if thought else f'{agent} is working'
    _text(label, x + 42 * s, _baseline(top, 24 * s, 12 * s), 12 * s, MUTED)
    started = bridge_ui.STATE.get('agent_started') or 0
    detail = ' · '.join(part for part in (_duration(now - started) if started else '',
                                          thought if thought != 'on' else '') if part)
    if detail:
        _text(detail, x + 50 * s + _measure(label, 12 * s), _baseline(top, 24 * s, 12 * s), 12 * s, FAINT)


def _draw_conversation(bounds, x, width, bottom, top, s, running, agent):
    items = activity()
    blocks = _blocks(items, running)
    pad = 14 * s
    heights = [_block_height(block, width, s) for block in blocks]
    gaps = [(24 * s if block['type'] == 'user' and index else 12 * s) for index, block in enumerate(blocks)]
    total = pad * 2 + sum(heights) + sum(gaps[1:]) + (36 * s if running else 0)
    view = top - bottom
    limit = max(0.0, total - view)
    if STATE['scroll'] > 0 and total > STATE['content_h'] > 0:
        STATE['scroll'] += total - STATE['content_h']  # Stay on what the user is reading.
    STATE['content_h'] = total
    STATE['scroll'] = max(0.0, min(limit, STATE['scroll']))
    y = (top if total <= view else bottom - STATE['scroll'] + total) - pad
    for index, block in enumerate(blocks):
        if index:
            y -= gaps[index]
        if y - heights[index] < top and y > bottom:
            _draw_block(block, x, y, width, s, bounds)
        y -= heights[index]
    if running:
        _draw_working(x, y - 12 * s, s, agent)
    if limit:
        track = view - 12 * s
        thumb = max(24 * s, track * view / total)
        thumb_y = bottom + 6 * s + (track - thumb) * (STATE['scroll'] / limit)
        bar_x = x + width + 10 * s
        # Thicker and brighter under the mouse and while held, so it reads as something to grab.
        held = bool(STATE['scroll_drag'])
        active = held or STATE['hover'] == 'scrollbar'
        thick = (7 if active else 4) * s
        _box(bar_x + 2 * s - thick / 2, thumb_y, thick, thumb, thick / 2,
             _alpha(TEXT if held else MUTED, .55 if held else .7 if active else .35))
        # Wider than it looks: a thin bar is hard to hit.
        bounds['scrollbar'] = dict(rect=(bar_x - 7 * s, bottom, 18 * s, view), low=bottom + 6 * s,
                                   travel=track - thumb, thumb=thumb, thumb_y=thumb_y, limit=limit)
    return limit


def setup_rows_that_fit(rows, room, row_h, pad, s):
    """The setup steps a chat `room` high can show, and the height left above them.

    All of them with the full introduction when they fit. Otherwise the steps that still
    need doing come first, as many as fit, and the subtitle goes before any step does: a
    short chat must still offer the action that finishes setup.
    """
    edges = 2 * (pad - 6 * s)
    for intro in (62 * s, 34 * s):
        if intro + len(rows) * row_h + edges <= room:
            return list(rows), intro
    intro = 34 * s
    room_for = int((room - intro - edges) // row_h)
    if room_for < 1:
        return [], intro
    todo = [row for row in rows if row['state'] != 'ok'] + [row for row in rows if row['state'] == 'ok']
    shown = todo[:room_for]
    return [row for row in rows if row in shown], intro  # In their own order.


def _draw_setup(bounds, x, width, bottom, top, s, agent, rows):
    """What the chosen agent still needs, each with its fix, in place of the suggestions."""
    room = top - bottom
    row_h, pad = 50 * s, 14 * s
    rows, intro = setup_rows_that_fit(rows, room, row_h, pad, s)
    card_h = len(rows) * row_h + 2 * (pad - 6 * s)
    block_h = intro + card_h + 34 * s
    y = bottom + (room + min(block_h, room)) / 2
    title = _fit(f'Finish setting up {agent}', width, 18 * s)
    _text(title, x + (width - _measure(title, 18 * s)) / 2, y - 18 * s, 18 * s, WHITE)
    if intro > 40 * s:
        sub = _fit(f'{agent} needs this before it can work in your scene.', width, 12 * s)
        _text(sub, x + (width - _measure(sub, 12 * s)) / 2, y - 42 * s, 12 * s, MUTED)
    card_top = y - intro
    if not rows or card_top - card_h < bottom:
        return  # Not even one step fits; the title still says what is going on.
    _box(x, card_top - card_h, width, card_h, 12 * s, SURFACE, BORDER, max(1.0, s))
    colors = {'ok': GOOD, 'fail': BAD, 'wait': (1.0, 0.72, 0.25, 1.0)}
    for index, row in enumerate(rows):
        row_top = card_top - (pad - 6 * s) - index * row_h
        mid = row_top - row_h / 2
        hud._draw_circle(x + pad + 4 * s, mid + (8 * s if row['detail'] else 0), 4 * s, colors.get(row['state'], FAINT))
        right = x + width - pad
        # A narrow chat keeps the actions that fit from the first one on: the first is the fix.
        fitting, used = [], 0
        for action, label in row['actions']:
            button_w = _measure(label, 11.5 * s) + 22 * s
            if fitting and right - used - button_w < x + width * .45:
                break
            fitting.append((action, label, button_w))
            used += button_w + 6 * s
        for action, label, button_w in reversed(fitting):
            right -= button_w
            key = f"setup:{action}:{row['key']}"
            hover = _click(bounds, key, (right, mid - 14 * s, button_w, 28 * s), clip=True)
            _box(right, mid - 14 * s, button_w, 28 * s, 14 * s, SURFACE_HI if hover else BG, BORDER, max(1.0, s))
            hud._draw_text_centered(label, right, mid - 14 * s, button_w, 28 * s, size=11.5 * s, color=TEXT)
            right -= 6 * s
        text_x = x + pad + 18 * s
        text_w = right - text_x - 8 * s
        if row['detail']:
            _text(_fit(row['label'], text_w, 12.5 * s), text_x, mid + 3 * s, 12.5 * s, TEXT)
            _text(_fit(row['detail'], text_w, 10.5 * s), text_x, mid - 14 * s, 10.5 * s, MUTED)
        else:
            _text(_fit(row['label'], text_w, 12.5 * s), text_x, mid - 4 * s, 12.5 * s, TEXT)
    label = 'Check again'
    label_w = _measure(label, 11 * s)
    foot = card_top - card_h - 28 * s
    if foot > bottom:
        hover = _click(bounds, 'setup:recheck:all', (x + (width - label_w) / 2 - 8 * s, foot - 6 * s, label_w + 16 * s, 24 * s),
                       clip=True)
        _text(label, x + (width - label_w) / 2, foot, 11 * s, TEXT if hover else MUTED)


def _draw_welcome(bounds, x, width, bottom, top, s, agent):
    room = top - bottom
    if room < 60 * s:
        return
    rows = setup_check.rows()
    if rows and not setup_check.ready():
        _draw_setup(bounds, x, width, bottom, top, s, agent, rows)
        return
    columns = 2 if width >= 560 * s else 1
    chip_h, gap, intro = 40 * s, 8 * s, 74 * s
    # As many suggestion rows as fit; a short area keeps the title and drops the rest.
    rows = max(0, min(math.ceil(len(SUGGESTIONS) / columns), int((room - intro - 16 * s + gap) / (chip_h + gap))))
    block_h = intro + rows * chip_h + max(0, rows - 1) * gap if rows else 52 * s
    y = bottom + (room + block_h) / 2
    title = 'What do you want to build?'
    size = 20 * s if _measure(title, 20 * s) <= width else 15 * s
    _text(title, x + (width - _measure(title, size)) / 2, y - size, size, WHITE)
    sub = f'{agent} works directly in this scene.'
    if _measure(sub + ' Describe a change, or start from an idea.', 12 * s) <= width:
        sub += ' Describe a change, or start from an idea.'
    sub = _fit(sub, width, 12 * s)
    _text(sub, x + (width - _measure(sub, 12 * s)) / 2, y - size - 26 * s, 12 * s, MUTED)
    if not rows:
        return
    chip_w = (width - (columns - 1) * gap) / columns
    y -= intro
    for index, suggestion in enumerate(SUGGESTIONS[:rows * columns]):
        cx = x + (index % columns) * (chip_w + gap)
        cy = y - (index // columns) * (chip_h + gap) - chip_h
        hover = _click(bounds, f'sugg:{index}', (cx, cy, chip_w, chip_h), clip=True, payload=suggestion)
        _box(cx, cy, chip_w, chip_h, 12 * s, SURFACE_HI if hover else SURFACE, BORDER, max(1.0, s))
        _text(_fit(suggestion, chip_w - 28 * s, 12 * s), cx + 14 * s, _baseline(cy + chip_h, chip_h, 12 * s),
              12 * s, TEXT if hover else (0.80, 0.82, 0.86, 1.0))


# ── Header and composer ──────────────────────────────────────────────────────

def _ghost_button(bounds, key, x, y, w, h, label, s, size=11.5):
    hover = _click(bounds, key, (x, y, w, h))
    if hover:
        _box(x, y, w, h, 8 * s, SURFACE_HI)
    hud._draw_text_centered(label, x, y, w, h, size=size * s, color=TEXT if hover else MUTED)


def header_buttons(items, room, gap, more_width):
    """Which header buttons fit in `room`, and which go into the More menu.

    `items` are (key, width) in order of importance. Buttons that do not fit are never
    dropped: they move into the More menu, which then takes `more_width` of the room.
    The first button always stays in view. Returns (shown keys, hidden keys).
    """
    if sum(width for _, width in items) + gap * len(items) <= room:
        return [key for key, _ in items], []
    shown, used = [], more_width + gap
    for key, width in items:
        if shown and used + width + gap > room:
            break
        shown.append(key)
        used += width + gap
    return shown, [key for key, _ in items if key not in shown]


def _draw_header(bounds, rw, rh, height, s, running, online):
    pad = 16 * s
    y = rh - height
    mid = y + height / 2
    # Brand mark and name.
    r = 5 * s
    bx = pad + r
    gpu.state.blend_set('ALPHA')
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    shader.bind()
    shader.uniform_float('color', ACCENT)
    batch_for_shader(shader, 'TRI_FAN', {'pos': [(bx, mid + r), (bx + r, mid), (bx, mid - r), (bx - r, mid)]}).draw(shader)
    gpu.state.blend_set('NONE')
    name_x = pad + 2 * r + 8 * s
    _text('BlendRelay', name_x, _baseline(y + height, height, 14 * s), 14 * s, TEXT)
    left_end = name_x + _measure('BlendRelay', 14 * s)

    buttons = [('new', '+  New chat'), ('history', 'History'), ('settings', 'Settings')]
    if hud.has_console_toggle():
        buttons.append(('console', 'Console'))
    width_of = {key: _measure(label, 11.5 * s) + 22 * s for key, label in buttons}
    more_width = _measure('More', 11.5 * s) + 22 * s
    shown, hidden = header_buttons([(key, width_of[key]) for key, _ in buttons],
                                   rw - left_end - 2 * pad, 4 * s, more_width)
    STATE['header_hidden'] = bounds['header_hidden'] = hidden
    buttons = [(key, label) for key, label in buttons if key in shown] + ([('more', 'More')] if hidden else [])
    widths = [width_of.get(key, more_width) for key, _ in buttons]
    x = rw - pad
    for (key, label), width in reversed(list(zip(buttons, widths))):
        x -= width
        _ghost_button(bounds, key, x, mid - 14 * s, width, 28 * s, label, s)
        x -= 4 * s

    if running:
        pulse = .5 + .5 * math.sin(time.monotonic() * 5.0)
        dot, label = (1.0, 0.72, 0.25, .55 + .45 * pulse), 'Working'
    elif not setup_check.ready():
        dot, label = (1.0, 0.72, 0.25, 1.0), 'Setup needed'
    elif online:
        dot, label = GOOD, 'Ready'
    else:
        dot, label = FAINT, 'Starts when you send'
    dot_x = left_end + 18 * s
    if running:
        # The header stays in view while the conversation scrolls, so it says what is going on.
        step, room = current_step(), x - 8 * s - (dot_x + 12 * s)
        if step and room > _measure('Working · ', 11 * s) + 60 * s:
            label = _fit(f'Working · {step}', room - 2 * s, 11 * s)
    if dot_x + 10 * s < x:
        hud._draw_circle(dot_x, mid, 3.5 * s, dot)
        if dot_x + 12 * s + _measure(label, 11 * s) < x - 8 * s:
            _text(label, dot_x + 10 * s, _baseline(y + height, height, 11 * s), 11 * s, MUTED)


def _enum_name(scene, prop, value):
    try:
        return bpy.types.UILayout.enum_item_name(scene, prop, value) or value
    except (TypeError, ValueError, AttributeError, RuntimeError):
        return value


def _model_chip(scene, backend):
    from . import bridge_ui
    prefix = {'ANTIGRAVITY': 'antigravity', 'CODEX': 'codex', 'CLAUDE': 'claude', 'OPENCODE': 'opencode'}.get(backend)
    if not prefix:
        return None, ''
    prop = f'blendrelay_{prefix}_model'
    value = getattr(scene, prop, bridge_ui.MODEL_DEFAULT)
    if value == bridge_ui.MODEL_DEFAULT:
        label = 'Default model'
    elif value == bridge_ui.MODEL_CUSTOM:
        label = getattr(scene, prop + '_custom', '').strip() or 'Custom model'
    else:
        label = _enum_name(scene, prop, value)
    return 'scene.' + prop, label.rsplit('/', 1)[-1]


def _chip(bounds, key, x, y, label, s, max_width):
    """A pill that opens a Blender menu. Returns its width, or 0 when it does not fit."""
    height = 26 * s
    text = _fit(label, max_width - 34 * s, 11.5 * s)
    if not text or max_width < 56 * s or (text != label and len(text) < 6):
        return 0  # A chip cut down to "A…" says nothing; leave it out.
    width = _measure(text, 11.5 * s) + 34 * s
    hover = _click(bounds, key, (x, y, width, height))
    _box(x, y, width, height, 13 * s, SURFACE_HI if hover else _alpha(SURFACE, 0.0), BORDER, max(1.0, s))
    color = TEXT if hover else MUTED
    _text(text, x + 11 * s, _baseline(y + height, height, 11.5 * s), 11.5 * s, color)
    cx, cy = x + width - 14 * s, y + height / 2
    _lines([(cx - 3.5 * s, cy + 1.5 * s), (cx, cy - 2 * s), (cx + 3.5 * s, cy + 1.5 * s)], color, 1.4 * s)
    return width


def _draw_composer(bounds, scene, region, x, width, rh, s, running, backend, agent, measure_only=False):
    """The prompt box. Returns the y of its top edge; with `measure_only` nothing is drawn."""
    from . import bridge_ui
    size = 13 * s
    line_h = max(16 * s, max(9, int(size)) + 3 * s)
    editor = hud._prompt_editor(scene)
    wrapped = len(wrap_lines(editor.text, max(1, width - 48 * s), lambda value: _measure(value, size)))
    most = max(2, min(10, int(rh * .38 / line_h)))
    shown = max(2 if rh > 360 * s else 1, min(most, wrapped))
    text_h = shown * line_h + 22 * s
    tool_h = 42 * s
    refs = bridge_ui.reference_images(scene)
    refs_h = 64 * s if refs else 0
    hint_h = 20 * s if rh > 380 * s else 0
    y = 10 * s + hint_h
    height = tool_h + text_h + refs_h
    if measure_only:
        return y + height
    focused = hud.HUD_STATE['typing'] and hud.HUD_STATE.get('text_region') == region.as_pointer()
    bounds['composer'] = (x, y, width, height)
    _box(x, y, width, height, 16 * s, SURFACE, _alpha(ACCENT, .85) if focused else BORDER,
         max(1.0, (1.6 if focused else 1.0) * s))

    # Attached images: thumbnails that open large, each with a remove button.
    if refs:
        tile, gap = 52 * s, 8 * s
        cx, cy = x + 12 * s, y + tool_h + text_h + 4 * s
        fit = max(1, int((width - 24 * s + gap) // (tile + gap)))
        shown = refs if len(refs) <= fit else refs[:fit]
        for index, _path in enumerate(shown):
            more = len(refs) - fit if (len(refs) > fit and index == fit - 1) else 0
            bx, by, br = cx + tile - 10 * s, cy + tile - 10 * s, 7.5 * s
            # Registered before the tile so the remove button wins the click.
            remove = (not more) and _click(bounds, f'ref:{index}', (bx - br - 2 * s, by - br - 2 * s,
                                                                    2 * br + 4 * s, 2 * br + 4 * s))
            _draw_tile(bounds, f'refview:{index}', refs, index, cx, cy, tile, tile, s, 9 * s, more=more)
            if not more:
                hud._draw_circle(bx, by, br, (0.86, 0.29, 0.32, 1.0) if remove else (0.05, 0.06, 0.07, 0.80), segs=20)
                _lines([(bx - 2.6 * s, by + 2.6 * s), (bx + 2.6 * s, by - 2.6 * s)], WHITE, 1.4 * s)
                _lines([(bx - 2.6 * s, by - 2.6 * s), (bx + 2.6 * s, by + 2.6 * s)], WHITE, 1.4 * s)
            cx += tile + gap

    # The prompt text (the viewport HUD's editor: selection, clipboard, undo).
    bounds['prompt'] = (x, y + tool_h, width, text_h)
    hud._draw_prompt_editor(scene, bounds, x + 2 * s, y + tool_h, width - 4 * s, text_h, s, region,
                            placeholder=f'Ask {agent} to create or change something…', hint='')

    # Toolbar: attach, agent, model, workflow … send.
    ty = y + 8 * s
    hover = _click(bounds, 'attach', (x + 8 * s, ty - 1 * s, 28 * s, 28 * s))
    _box(x + 8 * s, ty - 1 * s, 28 * s, 28 * s, 14 * s, SURFACE_HI if hover else _alpha(SURFACE, 0.0), BORDER, max(1.0, s))
    px, py = x + 22 * s, ty + 13 * s
    plus = TEXT if hover else MUTED
    _lines([(px - 5 * s, py), (px + 5 * s, py)], plus, 1.6 * s)
    _lines([(px, py - 5 * s), (px, py + 5 * s)], plus, 1.6 * s)

    send = 30 * s
    sx = x + width - send - 8 * s
    has_text = bool(editor.text.strip())
    hover = _click(bounds, 'send', (sx, ty - 2 * s, send, send))
    scx, scy = sx + send / 2, ty - 2 * s + send / 2
    if running:
        hud._draw_circle(scx, scy, send / 2, (0.93, 0.33, 0.35, 1.0) if hover else (0.82, 0.27, 0.30, 1.0), segs=28)
        _box(scx - 5 * s, scy - 5 * s, 10 * s, 10 * s, 2 * s, WHITE)
    else:
        fill = ((0.36, 0.78, 1.0, 1.0) if hover else ACCENT) if has_text else SURFACE_HI
        hud._draw_circle(scx, scy, send / 2, fill, segs=28)
        arrow = (0.03, 0.08, 0.14, 1.0) if has_text else FAINT
        _lines([(scx, scy - 6 * s), (scx, scy + 6 * s)], arrow, 2.0 * s)
        _lines([(scx - 5 * s, scy + 1 * s), (scx, scy + 6.5 * s), (scx + 5 * s, scy + 1 * s)], arrow, 2.0 * s)

    cx = x + 44 * s
    limit = sx - 8 * s
    model_path, model_label = _model_chip(scene, backend)
    chips = [('agent', agent)]
    if model_path:
        chips.append(('model', model_label))
    chips.append(('workflow', _enum_name(scene, 'blendrelay_task_mode', scene.blendrelay_task_mode)))
    STATE['payload']['agent'] = 'scene.blendrelay_agent_backend'
    STATE['payload']['model'] = model_path
    STATE['payload']['workflow'] = 'scene.blendrelay_task_mode'
    for key, label in chips:
        used = _chip(bounds, key, cx, ty, label, s, limit - cx)
        if not used:
            break
        cx += used + 6 * s

    if hint_h:
        hint = next((option for option in (
            'Enter to send · Shift+Enter for a new line · Drop or paste images to attach',
            'Enter to send · Drop or paste images', 'Enter to send')
            if _measure(option, 10.5 * s) <= width), 'Enter to send')
        _text(hint, x + (width - _measure(hint, 10.5 * s)) / 2, 12 * s, 10.5 * s, FAINT)
    return y + height


def _round_button(bounds, key, cx, cy, radius, s):
    hover = _click(bounds, key, (cx - radius, cy - radius, 2 * radius, 2 * radius))
    hud._draw_circle(cx, cy, radius, SURFACE_HI if hover else _alpha(SURFACE, .92), segs=28)
    return TEXT if hover else MUTED


def _draw_lightbox(bounds, box, rw, rh, s, full_width):
    """One picture large over the chat; only its own controls take clicks while it is open."""
    paths = box['paths']
    box['index'] = index = max(0, min(len(paths) - 1, box['index']))
    path = paths[index]
    bounds['click'], bounds['clip'] = {}, set()
    _box(0, 0, full_width, rh, 0, (0.035, 0.038, 0.045, 0.97))
    many = len(paths) > 1
    side, top_h, bottom_h = (60 if many else 24) * s, 52 * s, 46 * s
    room_w, room_h = max(40.0, rw - 2 * side), max(40.0, rh - top_h - bottom_h)
    ratio = chat_images.aspect(path)
    full = chat_images.full_size(path)
    w = min(room_w, room_h * ratio)
    if full:
        w = min(w, full[0] * 2 * s)  # A small picture is not blown up into a blur.
    h = w / ratio
    x, y = (rw - w) / 2, bottom_h + (room_h - h) / 2
    state = chat_images.draw(path, x, y, w, h, 8 * s)
    if state != 'ready':
        _box(x, y, w, h, 8 * s, SURFACE, BORDER, max(1.0, s))
        hud._draw_text_centered('This image is no longer available' if state == 'failed' else 'Loading…',
                                x, y, w, h, size=12 * s, color=MUTED)
    bounds['lightbox_image'] = (x, y, w, h)

    parts = [str(path).replace('\\', '/').rsplit('/', 1)[-1]]
    if full:
        parts.append(f'{full[0]} × {full[1]}')
    if many:
        parts.append(f'{index + 1} of {len(paths)}')
    caption = _fit(' · '.join(parts), rw - 56 * s, 11.5 * s)
    pill_w = _measure(caption, 11.5 * s) + 28 * s
    _box((rw - pill_w) / 2, 9 * s, pill_w, 28 * s, 14 * s, SURFACE, BORDER, max(1.0, s))
    hud._draw_text_centered(caption, (rw - pill_w) / 2, 9 * s, pill_w, 28 * s, size=11.5 * s, color=TEXT)

    cx, cy = rw - 30 * s, rh - 26 * s
    color = _round_button(bounds, 'lb:close', cx, cy, 15 * s, s)
    _lines([(cx - 4.5 * s, cy + 4.5 * s), (cx + 4.5 * s, cy - 4.5 * s)], color, 1.6 * s)
    _lines([(cx - 4.5 * s, cy - 4.5 * s), (cx + 4.5 * s, cy + 4.5 * s)], color, 1.6 * s)
    if many:
        mid = bottom_h + room_h / 2
        for key, bx, direction in (('lb:prev', 30 * s, -1), ('lb:next', rw - 30 * s, 1)):
            color = _round_button(bounds, key, bx, mid, 17 * s, s)
            _lines([(bx - 2.5 * s * direction, mid + 6 * s), (bx + 3.5 * s * direction, mid),
                    (bx - 2.5 * s * direction, mid - 6 * s)], color, 1.8 * s)


def draw_editor():
    context = bpy.context
    if not is_ai_space(context.space_data):
        return
    region = context.region
    if region is None or region.type != 'WINDOW':
        return
    scene = context.scene
    from . import bridge_ui
    s = _ui_scale()
    rw, rh = region.width, region.height
    # With region overlap, an open sidebar covers the right edge of the canvas.
    for other in context.area.regions:
        if other.type == 'UI' and other.width > 1 and region.x < other.x < region.x + rw:
            rw = other.x - region.x
    bounds = {'click': {}, 'clip': set()}
    key = region.as_pointer()

    _box(0, 0, region.width, rh, 0, BG)  # Cover the node editor's grid.
    if rw < MIN_WIDTH * s or rh < 220 * s:
        STATE['bounds'][key] = bounds
        crowded = rw < region.width and region.width >= MIN_WIDTH * s and rh >= 220 * s
        label = 'Hide sidebar'
        width = _measure(label, 11.5 * s) + 24 * s
        button = crowded and rw >= width + 24 * s
        message = ('Make this area larger to chat with BlendRelay.' if not crowded
                   else 'The settings sidebar leaves no room for the chat.' if button
                   else 'Click to hide the sidebar.')
        lines = _wrap(message, max(40, rw - 24 * s), 11 * s)
        for index, line in enumerate(lines):
            _text(line, 12 * s, rh - 30 * s - index * 16 * s, 11 * s, MUTED)
        if crowded:
            # The whole strip left of the sidebar hides it; the button shows that when it fits.
            hover = _click(bounds, 'hide_sidebar', (0, 0, rw, rh))
            if button:
                y = rh - 30 * s - len(lines) * 16 * s - 22 * s
                _box(12 * s, y, width, 28 * s, 14 * s, SURFACE_HI if hover else SURFACE, BORDER, max(1.0, s))
                hud._draw_text_centered(label, 12 * s, y, width, 28 * s, size=11.5 * s, color=TEXT)
        return

    running = _running()
    online = bool(bridge_ui.STATE.get('connection') and bridge_ui.STATE.get('online'))
    backend = getattr(scene, 'blendrelay_agent_backend', 'CODEX')
    agent = bridge_ui.agent_display_name(backend)
    pad = 16 * s
    header_h = 44 * s
    width = min(760 * s, rw - 2 * pad)
    x = (rw - width) / 2

    # The conversation is drawn first; the header and composer bands then cover any overflow.
    composer_top = _draw_composer(bounds, scene, region, x, width, rh, s, running, backend, agent,
                                  measure_only=True)
    conv_bottom, conv_top = composer_top + 10 * s, rh - header_h
    bounds['conv'] = (0, conv_bottom, rw, conv_top - conv_bottom)
    if activity() or running:
        _draw_conversation(bounds, x, width, conv_bottom, conv_top, s, running, agent)
    else:
        _draw_welcome(bounds, x, width, conv_bottom, conv_top, s, agent)
    _box(0, conv_top, region.width, header_h, 0, BG)
    _box(0, 0, region.width, conv_bottom, 0, BG)

    _draw_header(bounds, rw, rh, header_h, s, running, online)
    _draw_composer(bounds, scene, region, x, width, rh, s, running, backend, agent)

    above = composer_top + 10 * s
    if STATE['scroll'] > 30 * s:
        label = 'Jump to latest'
        pill_w = _measure(label, 11 * s) + 26 * s
        px = x + (width - pill_w) / 2
        hover = _click(bounds, 'jump', (px, above, pill_w, 26 * s))
        _box(px, above, pill_w, 26 * s, 13 * s, SURFACE_HI if hover else SURFACE, BORDER, max(1.0, s))
        hud._draw_text_centered(label, px, above, pill_w, 26 * s, size=11 * s, color=TEXT)
        above += 34 * s
    if hud.HUD_STATE['flash_msg'] and time.monotonic() - hud.HUD_STATE['flash_time'] < 2.5:
        message = _fit(hud.HUD_STATE['flash_msg'], width - 40 * s, 11.5 * s)
        toast_w = _measure(message, 11.5 * s) + 28 * s
        _box(x + (width - toast_w) / 2, above, toast_w, 28 * s, 14 * s, SURFACE_HI, BORDER, max(1.0, s))
        hud._draw_text_centered(message, x + (width - toast_w) / 2, above, toast_w, 28 * s, size=11.5 * s, color=TEXT)

    box = STATE['lightbox']
    if box and box.get('region') == key:
        _draw_lightbox(bounds, box, rw, rh, s, region.width)
    STATE['bounds'][key] = bounds


# ── Input (called by the HUD's modal operator) ──────────────────────────────

def _flash(message):
    hud.HUD_STATE['flash_msg'] = message
    hud.HUD_STATE['flash_time'] = time.monotonic()


def _focus(region):
    hud.HUD_STATE['typing'] = True
    hud.HUD_STATE['text_region'] = region.as_pointer()
    hud.HUD_STATE['cursor_time'] = time.monotonic()


def focus_prompt(context):
    """Put the caret in the prompt of the chat under `context` (after images were dropped on it)."""
    area = getattr(context, 'area', None)
    if area is None or not is_ai_area(area):
        return False
    region = next((item for item in area.regions if item.type == 'WINDOW'), None)
    if region is None:
        return False
    _focus(region)
    return True


def _send(context, region):
    if _running():
        _flash('Still working. Stop the task, or wait for it to finish.')
    elif hud._submit_agent_prompt(context):
        from . import bridge_ui
        # The message and its images are now in the conversation; the composer starts empty.
        context.scene.blendrelay_codex_prompt = ''
        bridge_ui.detach_sent_references(context.scene)
        STATE['scroll'] = 0.0
    _focus(region)


def _activate(context, area, region, key):
    name, _, argument = key.partition(':')
    payload = STATE['payload'].get(key)
    if name == 'send':
        if _running():
            bpy.ops.blendrelay.cancel_agent()
        else:
            _send(context, region)
    elif name == 'attach':
        with context.temp_override(area=area, region=region):
            bpy.ops.blendrelay.browse_reference_image('INVOKE_DEFAULT')
    elif name in ('agent', 'model', 'workflow'):
        if payload:
            with context.temp_override(area=area, region=region):
                bpy.ops.wm.context_menu_enum('INVOKE_DEFAULT', data_path=payload)
    elif name == 'new':
        if _running():
            _flash('Stop the current task before starting a new chat.')
        else:
            bpy.ops.blendrelay.new_conversation()
            new_chat()
            _focus(region)
    elif name in ('history', 'more'):
        # Sizes are read from disk here, once, not every time the open menu redraws.
        STATE['history'] = history_with_sizes()
        menu = BLENDRELAY_MT_chat_history if name == 'history' else BLENDRELAY_MT_header_more
        STATE['header_hidden'] = STATE['bounds'].get(region.as_pointer(), {}).get('header_hidden',
                                                                                  STATE.get('header_hidden'))
        with context.temp_override(area=area, region=region):
            bpy.ops.wm.call_menu(name=menu.bl_idname)
    elif name == 'setup':
        _setup_action(context, area, region, argument.partition(':')[0])
    elif name in ('settings', 'hide_sidebar'):
        space = area.spaces.active
        with context.temp_override(area=area, region=region):
            space.show_region_ui = name == 'settings' and not space.show_region_ui
    elif name == 'console':
        hud._toggle_system_console()
    elif name == 'jump':
        STATE['scroll'] = 0.0
    elif name == 'sugg':
        context.scene.blendrelay_codex_prompt = payload or ''
        _focus(region)
    elif name == 'tools':
        STATE['expanded'] ^= {key}
    elif name == 'copy':
        context.window_manager.clipboard = payload or ''
        _flash('Copied')
    elif name == 'undo':
        if _running():
            _flash('Stop the task before undoing.')
        elif payload:
            with context.temp_override(area=area, region=region):
                bpy.ops.blendrelay.undo_turn('INVOKE_DEFAULT', version_id=payload)
    elif name == 'ref':
        bpy.ops.blendrelay.remove_reference_image(index=int(argument))
    elif name in ('img', 'refview'):
        if payload:
            STATE['lightbox'] = dict(paths=list(payload[0]), index=payload[1], region=region.as_pointer())
    elif name == 'lb':
        box = STATE['lightbox']
        if argument == 'close' or not box:
            STATE['lightbox'] = None
        else:
            box['index'] = (box['index'] + (1 if argument == 'next' else -1)) % len(box['paths'])


def _setup_action(context, area, region, action):
    from . import bridge_ui
    agent = getattr(context.scene, 'blendrelay_agent_backend', '')
    program = setup_check.executable()
    if action == 'locate':
        with context.temp_override(area=area, region=region):
            bpy.ops.blendrelay.locate_agent('INVOKE_DEFAULT')
    elif action == 'guide':
        bpy.ops.wm.url_open(url=setup_check.INSTALL_GUIDES.get(agent, setup_check.INSTALL_GUIDES['CLAUDE']))
    elif action == 'uv_guide':
        bpy.ops.wm.url_open(url=setup_check.UV_GUIDE)
    elif action == 'register':
        if program and setup_check.register(agent, program):
            _flash(f'Registering BlendRelay with {bridge_ui.agent_display_name(agent)}…')
    elif action == 'copy':
        context.window_manager.clipboard = setup_check.command_text(agent, program)
        _flash('Copied. Paste it in a terminal.')
    elif action == 'recheck':
        setup_check.invalidate()
        _flash('Checking…')


def _lightbox_event(context, event, area, bounds, inside):
    """Input while a picture is shown large: Esc or a click beside it closes, arrows browse."""
    box = STATE['lightbox']
    hit = next((key for key, rect in bounds.get('click', {}).items() if inside(rect)), None)
    if hit != STATE['hover']:
        STATE['hover'] = hit
        area.tag_redraw()
    if event.type == 'MOUSEMOVE':
        return {'PASS_THROUGH'}
    if event.value == 'PRESS' and event.type in ('ESC', 'RET', 'NUMPAD_ENTER', 'SPACE'):
        STATE['lightbox'] = None
    elif event.value == 'PRESS' and event.type in ('LEFT_ARROW', 'UP_ARROW', 'WHEELUPMOUSE', 'PAGE_UP',
                                                   'RIGHT_ARROW', 'DOWN_ARROW', 'WHEELDOWNMOUSE', 'PAGE_DOWN'):
        forward = event.type in ('RIGHT_ARROW', 'DOWN_ARROW', 'WHEELDOWNMOUSE', 'PAGE_DOWN')
        box['index'] = (box['index'] + (1 if forward else -1)) % len(box['paths'])
    elif event.type == 'LEFTMOUSE' and event.value in ('PRESS', 'DOUBLE_CLICK'):
        STATE['pressed'] = hit or ('' if inside(bounds.get('lightbox_image')) else 'lb:backdrop')
    elif event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
        pressed, STATE['pressed'] = STATE.get('pressed'), None
        if hit and hit == pressed:
            _activate(context, area, None, hit)
        elif pressed == 'lb:backdrop' and not hit and not inside(bounds.get('lightbox_image')):
            STATE['lightbox'] = None
    elif not (event.type in ('RIGHTMOUSE', 'MIDDLEMOUSE', 'TRACKPADPAN')
              or (event.value == 'PRESS' and len(getattr(event, 'unicode', '') or '') == 1
                  and not (event.ctrl or event.alt or getattr(event, 'oskey', False)))):
        return {'PASS_THROUGH'}
    area.tag_redraw()
    return {'RUNNING_MODAL'}


def handle_event(context, event, area, region, rx, ry):
    bounds = STATE['bounds'].get(region.as_pointer(), {})
    s = _ui_scale()

    def inside(rect):
        return bool(rect) and rect[0] <= rx <= rect[0] + rect[2] and rect[1] <= ry <= rect[1] + rect[3]

    box = STATE['lightbox']
    if box and box.get('region') == region.as_pointer():
        hud._prompt_pointer(context, False)
        return _lightbox_event(context, event, area, bounds, inside)

    # The conversation's scrollbar, while it is held.
    bar = bounds.get('scrollbar')
    drag = STATE['scroll_drag']
    if drag:
        if not bar or drag['region'] != region.as_pointer() or (event.type == 'LEFTMOUSE' and event.value == 'RELEASE'):
            STATE['scroll_drag'] = None
        elif event.type in ('MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'):
            _scroll_thumb_to(bar, ry - drag['grab'])
        area.tag_redraw()
        return {'RUNNING_MODAL'}

    focused = hud.HUD_STATE['typing'] and hud.HUD_STATE.get('text_region') == region.as_pointer()
    hud._prompt_pointer(context, inside(bounds.get('prompt')) and not inside(bounds.get('prompt_scrollbar')))

    # Just start typing: a character typed over the chat goes to the prompt, as in any chat.
    # (Shortcuts with Ctrl, Alt or Cmd still reach Blender.)
    typed = getattr(event, 'unicode', '') or ''
    if (not focused and event.value == 'PRESS' and len(typed) == 1 and typed.isprintable()
            and not (event.ctrl or event.alt or getattr(event, 'oskey', False))):
        _focus(region)
        focused = True

    # Ctrl+V over the chat pastes into the message, text or image, without a click first.
    if (not focused and event.value == 'PRESS' and event.type == 'V' and not event.alt
            and (event.ctrl or getattr(event, 'oskey', False))):
        _focus(region)
        focused = True

    # Enter sends, like every chat; Shift+Enter is a new line.
    if focused and event.value == 'PRESS' and event.type in ('RET', 'NUMPAD_ENTER') and not event.shift:
        _send(context, region)
        area.tag_redraw()
        return {'RUNNING_MODAL'}
    result = hud._handle_prompt_event(context, event, bounds, rx, ry, region.as_pointer())
    if result is not None:
        area.tag_redraw()
        return result

    over_conversation = inside(bounds.get('conv'))
    hit = next((key for key, rect in bounds.get('click', {}).items()
                if inside(rect) and (key not in bounds.get('clip', ()) or over_conversation)), None)
    over_bar = bool(bar) and not hit and over_conversation and inside(bar['rect'])
    if (hit or ('scrollbar' if over_bar else None)) != STATE['hover']:
        STATE['hover'] = hit or ('scrollbar' if over_bar else None)
        area.tag_redraw()

    if over_bar and event.type == 'LEFTMOUSE' and event.value in ('PRESS', 'DOUBLE_CLICK'):
        # Grab the thumb where it was pressed; a press on the track brings the thumb there first.
        on_thumb = bar['thumb_y'] <= ry <= bar['thumb_y'] + bar['thumb']
        grab = ry - bar['thumb_y'] if on_thumb else bar['thumb'] / 2
        if not on_thumb:
            _scroll_thumb_to(bar, ry - grab)
        STATE['scroll_drag'] = dict(region=region.as_pointer(), grab=grab)
        STATE['pressed'] = None
        area.tag_redraw()
        return {'RUNNING_MODAL'}

    if event.type in ('WHEELUPMOUSE', 'WHEELDOWNMOUSE'):
        STATE['scroll'] += (60 if event.type == 'WHEELUPMOUSE' else -60) * s
        area.tag_redraw()
        return {'RUNNING_MODAL'}  # Never zoom the node canvas underneath.
    if event.type == 'TRACKPADPAN':
        STATE['scroll'] -= event.mouse_y - event.mouse_prev_y
        area.tag_redraw()
        return {'RUNNING_MODAL'}
    if event.type in ('PAGE_UP', 'PAGE_DOWN') and event.value == 'PRESS':
        STATE['scroll'] += (1 if event.type == 'PAGE_UP' else -1) * max(100 * s, region.height * .6)
        area.tag_redraw()
        return {'RUNNING_MODAL'}

    if event.type == 'LEFTMOUSE' and event.value in ('PRESS', 'DOUBLE_CLICK'):
        STATE['pressed'] = hit
        if not hit and inside(bounds.get('composer')):
            _focus(region)
        area.tag_redraw()
        return {'RUNNING_MODAL'}
    if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
        # Controls act on release, like Blender's own buttons. A menu opened on press
        # would take the release as a choice and change the setting by accident.
        pressed, STATE['pressed'] = STATE.get('pressed'), None
        if hit and hit == pressed:
            _activate(context, area, region, hit)
        area.tag_redraw()
        return {'RUNNING_MODAL'}
    if event.type in ('LEFTMOUSE', 'RIGHTMOUSE', 'MIDDLEMOUSE'):
        return {'RUNNING_MODAL'}  # The canvas is ours: no box select, pan or node menus.
    return {'PASS_THROUGH'}


# ── Registration ─────────────────────────────────────────────────────────────

def _panel_classes():
    """The 3D Viewport's BlendRelay sidebar panels, also shown in the AI editor's sidebar."""
    from . import bridge_ui, asset_ui
    panels = []
    # Separate Panel classes that reuse the draw functions: subclassing a registered
    # panel breaks Blender's link to the original, and the viewport panel stops drawing.
    for base in (bridge_ui.BR_PT_Main, asset_ui.BR_PT_AssetLibrary):
        attributes = {
            'bl_idname': base.bl_idname + '_AIEditor',
            'bl_label': base.bl_label,
            'bl_space_type': 'NODE_EDITOR',
            'bl_region_type': 'UI',
            'bl_category': 'BlendRelay',
            'bl_options': set(getattr(base, 'bl_options', set())),
            'draw': base.draw,
            'poll': classmethod(lambda cls, context: is_ai_space(context.space_data)),
        }
        if 'draw_header' in base.__dict__:
            attributes['draw_header'] = base.draw_header
        panels.append(type(base.__name__ + '_AIEditor', (bpy.types.Panel,), attributes))
    return panels


class BLENDRELAY_OT_open_chat(bpy.types.Operator):
    bl_idname = 'blendrelay.open_chat'
    bl_label = 'Open Chat'
    bl_description = 'Bring this chat back, to read it or to carry on where it stopped'

    chat_id: bpy.props.StringProperty(options={'SKIP_SAVE', 'HIDDEN'})

    def execute(self, context):
        return {'FINISHED'} if open_chat(self.chat_id) else {'CANCELLED'}


class BLENDRELAY_MT_chat_history(bpy.types.Menu):
    bl_idname = 'BLENDRELAY_MT_chat_history'
    bl_label = 'Chats in This Scene'
    SHOWN = 20

    def draw(self, context):
        layout = self.layout
        listed = STATE.get('history') or history_with_sizes()
        chats = listed['chats']
        if not chats:
            layout.label(text='No saved chats yet. They appear here after your first message.')
            return
        for entry in chats[:self.SHOWN]:
            turns = entry['turns']
            text = (f"{entry['title']}    ·    {chat_store.when(entry['updated'])}, "
                    f"{turns} message{'s' if turns != 1 else ''}, {chat_store.size_text(entry['bytes'])}")
            layout.operator(BLENDRELAY_OT_open_chat.bl_idname, text=text,
                            icon='RADIOBUT_ON' if entry['current'] else 'RADIOBUT_OFF').chat_id = entry['id']
        layout.separator()
        if len(chats) > self.SHOWN:
            layout.label(text=f'{len(chats) - self.SHOWN} older chats are not listed')
        layout.label(text=f"{len(chats)} chat{'s' if len(chats) != 1 else ''} with their checkpoints and images: "
                          f"{chat_store.size_text(listed['total'])} on disk", icon='DISK_DRIVE')


_classes = []
_builtin_drop = {}


def _claim_image_drops():
    """Let an image dropped on the chat go straight to BlendRelay.

    Blender's own handler offers "Add Image as Node" in every node editor, and with two
    handlers it asks which one to use. The chat has no nodes, so there the built-in one
    steps aside; every other node editor keeps it.
    """
    handler = getattr(bpy.types, 'NODE_FH_image_node', None)
    if handler is None or 'poll_drop' in _builtin_drop:
        return
    original = handler.poll_drop
    _builtin_drop['poll_drop'] = handler.__dict__.get('poll_drop')

    def poll_drop(cls, context):
        area = getattr(context, 'area', None)
        if area is not None and is_ai_area(area):
            return False
        return original(context)
    handler.poll_drop = classmethod(poll_drop)


def _release_image_drops():
    handler = getattr(bpy.types, 'NODE_FH_image_node', None)
    saved = _builtin_drop.pop('poll_drop', None)
    if handler is not None and saved is not None:
        handler.poll_drop = saved


class BLENDRELAY_MT_header_more(bpy.types.Menu):
    """The header buttons a narrow editor has no room for."""
    bl_idname = 'BLENDRELAY_MT_header_more'
    bl_label = 'More'

    def draw(self, context):
        layout = self.layout
        for key in STATE.get('header_hidden') or ():
            if key == 'history':
                layout.menu(BLENDRELAY_MT_chat_history.bl_idname, text='History', icon='TIME')
            elif key == 'settings':
                space = context.space_data
                if space is not None and hasattr(space, 'show_region_ui'):
                    layout.prop(space, 'show_region_ui', text='Settings', icon='PREFERENCES')
            elif key == 'console':
                layout.operator('wm.console_toggle', text='Console', icon='CONSOLE')


def register():
    bpy.utils.register_class(BlendRelayAITree)
    panels = _panel_classes()
    for cls in (*panels, BLENDRELAY_OT_open_chat, BLENDRELAY_MT_chat_history, BLENDRELAY_MT_header_more):
        bpy.utils.register_class(cls)
    _classes[:] = [BLENDRELAY_MT_header_more, BLENDRELAY_MT_chat_history, BLENDRELAY_OT_open_chat,
                   *reversed(panels), BlendRelayAITree]
    if STATE['handler'] is None:
        STATE['handler'] = bpy.types.SpaceNodeEditor.draw_handler_add(draw_editor, (), 'WINDOW', 'POST_PIXEL')
    if not bpy.app.timers.is_registered(_tick):
        bpy.app.timers.register(_tick, first_interval=.25, persistent=True)
    _claim_image_drops()


def unregister():
    _save_chat()
    _chat.update(key=None)  # Read the scene's chat again when the add-on comes back.
    _release_image_drops()
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    if STATE['handler'] is not None:
        bpy.types.SpaceNodeEditor.draw_handler_remove(STATE['handler'], 'WINDOW')
        STATE['handler'] = None
    STATE['bounds'].clear()
    STATE['payload'].clear()
    STATE['areas'].clear()
    STATE['sidebars'].clear()
    STATE['lightbox'] = None
    chat_images.clear()
    for cls in _classes:
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass
    _classes.clear()
