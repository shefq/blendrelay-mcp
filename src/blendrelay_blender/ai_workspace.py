# SPDX-License-Identifier: GPL-3.0-or-later
"""A workspace tab dedicated to BlendRelay.

Layout: a 3D Viewport with the BlendRelay sidebar open (every setting and tool)
next to the BlendRelay AI editor (activity and prompt). Blender has no API to
create a workspace layout directly, so it duplicates the current workspace and
rebuilds its areas with screen operators once the new workspace is active.
"""
import bpy
from .ai_editor import TREE_ID

WORKSPACE_NAME = 'BlendRelay'
MARK = 'blendrelay_workspace'
AI_EDITOR_FACTOR = 0.42   # share of the width given to the AI editor
_pending = {'tries': 0}


def find_workspace():
    for workspace in bpy.data.workspaces:
        if workspace.get(MARK):
            return workspace
    return None


def is_active(context):
    """True when the window shows the BlendRelay workspace (the viewport HUD stays hidden there)."""
    workspace = getattr(context, 'workspace', None)
    try:
        return bool(workspace and workspace.get(MARK))
    except (AttributeError, ReferenceError, TypeError):
        return False


def _close_other_areas(window, screen, keep):
    """Close every area but `keep`. Blender only closes an area that a neighbour can fill, so repeat."""
    for _ in range(12):
        others = [area for area in screen.areas if area != keep]
        if not others:
            return True
        closed = False
        for area in others:
            try:
                with bpy.context.temp_override(window=window, screen=screen, area=area):
                    if 'FINISHED' in bpy.ops.screen.area_close():
                        closed = True
                        break  # The area list changed.
            except RuntimeError:
                continue
        if not closed:
            return False
    return len(screen.areas) == 1


def build_layout(window, screen):
    areas = sorted(screen.areas, key=lambda area: area.width * area.height, reverse=True)
    keep = next((area for area in areas if area.type == 'VIEW_3D'), areas[0])
    _close_other_areas(window, screen, keep)
    with bpy.context.temp_override(window=window, screen=screen, area=keep):
        keep.type = 'VIEW_3D'
        bpy.ops.screen.area_split(direction='VERTICAL', factor=1.0 - AI_EDITOR_FACTOR)


def assign_areas(window, screen):
    """Second step: area positions are only updated after the split has been drawn."""
    left, right = sorted(screen.areas, key=lambda area: area.x)[:2]
    # Area and region changes need a window in context: from a timer there is none,
    # and Blender 5.2 crashes reading the active workspace of a null window.
    from . import ai_editor
    with bpy.context.temp_override(window=window, screen=screen, area=left):
        left.type = 'VIEW_3D'
    with bpy.context.temp_override(window=window, screen=screen, area=right):
        right.ui_type = TREE_ID
        try:
            right.spaces.active.node_tree = ai_editor._tree()
        except (AttributeError, RuntimeError):
            pass
    # Settings beside the viewport, nothing over the chat.
    ai_editor.set_sidebar(window, left, True)
    ai_editor.set_sidebar(window, right, False)
    for area in screen.areas:
        area.tag_redraw()


def select_sidebar_tab(window, screen):
    """Third step: a sidebar only knows its tabs after it has been drawn once."""
    from . import ai_editor
    for area in screen.areas:
        if ai_editor.is_ai_area(area):
            ai_editor.set_sidebar(window, area, False)  # Still closed once everything has been drawn.
        if area.type != 'VIEW_3D':
            continue
        for region in area.regions:
            if region.type == 'UI':
                try:
                    with bpy.context.temp_override(window=window, screen=screen, area=area, region=region):
                        region.active_panel_category = 'BlendRelay'
                except (AttributeError, TypeError, ValueError, RuntimeError):
                    pass
                area.tag_redraw()


STEPS = (build_layout, assign_areas, select_sidebar_tab)


def _finish_layout():
    """Timer: wait until the new workspace is active in a window, then run each layout step on its own tick."""
    _pending['tries'] += 1
    for window in bpy.context.window_manager.windows:
        workspace = window.workspace
        stage = workspace.get('blendrelay_layout_stage', 0) if workspace.get(MARK) else None
        if stage is None or stage >= len(STEPS):
            continue
        try:
            STEPS[stage](window, window.screen)
        except Exception as error:  # A half-built layout still works; report and stop.
            print('[BlendRelay] Workspace layout could not be completed:', error, flush=True)
            stage = len(STEPS) - 1
        workspace['blendrelay_layout_stage'] = stage + 1
        return .15 if stage + 1 < len(STEPS) else None
    return .05 if _pending['tries'] < 60 else None


def open_workspace(context):
    window = context.window
    workspace = find_workspace()
    if workspace:
        window.workspace = workspace
        return workspace
    names = {item.name for item in bpy.data.workspaces}
    with context.temp_override(window=window):
        bpy.ops.workspace.duplicate()
    created = [item for item in bpy.data.workspaces if item.name not in names]
    if not created:
        raise RuntimeError('Blender did not create the workspace')
    workspace = created[0]
    workspace.name = WORKSPACE_NAME
    workspace[MARK] = True
    window.workspace = workspace
    _pending['tries'] = 0
    if not bpy.app.timers.is_registered(_finish_layout):
        bpy.app.timers.register(_finish_layout, first_interval=.05)
    return workspace


class BR_OT_OpenWorkspace(bpy.types.Operator):
    bl_idname = 'blendrelay.open_workspace'
    bl_label = 'BlendRelay Workspace'
    bl_description = 'Open the BlendRelay workspace: the AI editor next to a 3D Viewport with every BlendRelay setting'

    def execute(self, context):
        try:
            open_workspace(context)
        except RuntimeError as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        return {'FINISHED'}


def _menu(self, context):
    self.layout.separator()
    self.layout.operator(BR_OT_OpenWorkspace.bl_idname, text='BlendRelay Workspace', icon='WORKSPACE')


def register():
    bpy.utils.register_class(BR_OT_OpenWorkspace)
    for name in ('TOPBAR_MT_workspace_menu',):
        menu = getattr(bpy.types, name, None)
        if menu:
            menu.append(_menu)


def unregister():
    if bpy.app.timers.is_registered(_finish_layout):
        bpy.app.timers.unregister(_finish_layout)
    for name in ('TOPBAR_MT_workspace_menu',):
        menu = getattr(bpy.types, name, None)
        if menu:
            try:
                menu.remove(_menu)
            except ValueError:
                pass
    try:
        bpy.utils.unregister_class(BR_OT_OpenWorkspace)
    except RuntimeError:
        pass
