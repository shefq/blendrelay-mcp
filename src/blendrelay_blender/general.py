# SPDX-License-Identifier: GPL-3.0-or-later
"""Main-thread Blender operations and durable full-file checkpoints."""
import contextlib
from array import array
import io
import json
import shutil
from pathlib import Path
import time
import traceback
import unicodedata
import uuid
import bpy
from . import sketch, edit_context, scene_helpers


# ── Version / checkpoint helpers ─────────────────────────────────────────────

ID_KEY = 'blendrelay_workspace_id'
NAME_KEY = 'blendrelay_workspace_scene'  # The scene's name when it got its identity.


def _index_keys(scene):
    """Keys of the scene in workspace_index.json: the file and the scene together, then
    (for files that have a single scene, as written by earlier releases) the file alone."""
    file_key = str(Path(bpy.data.filepath).resolve()).casefold()
    keys = [file_key + '|' + scene.name]
    if len(bpy.data.scenes) == 1:
        keys.append(file_key)
    return keys


def _scene_named_for(identity, root):
    """The scene name BlendRelay last recorded for `identity` in its data folder, or ''."""
    if not root:
        return ''
    try:
        data = json.loads((Path(root) / 'workspaces' / identity / 'workspace.json').read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return ''
    return data.get('scene_name') or '' if isinstance(data, dict) else ''


def separate_copied_scenes(root=None):
    """Give each scene of the file its own identity.

    Blender copies custom properties when it copies a scene (New Scene > Copy), so a copy
    would share its original's identity: its chat, its checkpoints and its agent runs. The
    scene still named as when it got the identity keeps it; each other one gets a new one.
    Returns the scenes that got a new identity.
    """
    groups = {}
    for scene in bpy.data.scenes:
        identity = scene.get(ID_KEY)
        if isinstance(identity, str):
            groups.setdefault(identity, []).append(scene)
    renewed = []
    for identity, scenes in groups.items():
        if len(scenes) < 2:
            continue
        # Files from before NAME_KEY: the scene the data folder last saw with this identity.
        recorded = _scene_named_for(identity, root)
        keeper = (next((scene for scene in scenes if scene.get(NAME_KEY) == scene.name), None)
                  or next((scene for scene in scenes if recorded and scene.name == recorded), None)
                  or scenes[0])
        for scene in scenes:
            if scene is not keeper:
                scene[ID_KEY] = uuid.uuid4().hex
                scene[NAME_KEY] = scene.name
                renewed.append(scene)
    return renewed


def known_workspace_id(scene=None, root=None):
    """The scene's identity if it has one, stored in it or recovered from the index; else None."""
    scene = scene or bpy.context.scene
    if scene is None:
        return None
    separate_copied_scenes(root)
    identity = scene.get(ID_KEY)
    if not identity and root is not None and bpy.data.filepath:
        index_path = Path(root).resolve() / 'workspace_index.json'
        try:
            index = json.loads(index_path.read_text(encoding='utf-8'))
            identity = next((index[key] for key in _index_keys(scene) if index.get(key)), None)
        except (OSError, ValueError, TypeError, AttributeError):
            identity = None
        if identity and any(other.get(ID_KEY) == identity for other in bpy.data.scenes if other != scene):
            identity = None  # Another scene of this file already has it.
    return identity or None


def workspace_id(scene=None, root=None):
    """Return the persistent scene identity, recovering it by file path when possible."""
    scene = scene or bpy.context.scene
    identity = known_workspace_id(scene, root)
    if not identity:
        identity = uuid.uuid4().hex
    if not isinstance(identity, str) or len(identity) != 32 or any(c not in '0123456789abcdef' for c in identity):
        raise RuntimeError('Invalid scene workspace ID')
    scene[ID_KEY] = identity
    if scene.get(NAME_KEY) != scene.name:
        scene[NAME_KEY] = scene.name  # Follows a rename; copies were given their own identity above.
    return identity


def workspace_root(root, scene=None):
    """Resolve and initialize this scene's data directory below the shared runtime root."""
    scene = scene or bpy.context.scene
    base = Path(root).resolve()
    identity = workspace_id(scene, base)
    path = base / 'workspaces' / identity
    path.mkdir(parents=True, exist_ok=True)

    # Migrate checkpoints and conversation state created by releases before scene workspaces.
    old_versions = base / 'scene_versions' / identity
    new_versions = path / 'scene_versions'
    if old_versions.is_dir() and not new_versions.exists():
        new_versions.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old_versions), str(new_versions))
    old_conversation = base / 'conversations' / (identity + '.json')
    new_conversation = path / 'conversations' / 'state.json'
    if old_conversation.is_file() and not new_conversation.exists():
        new_conversation.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old_conversation), str(new_conversation))

    metadata = {'workspace_id': identity, 'scene_name': scene.name,
                'blend_file': bpy.data.filepath or None}
    metadata_path = path / 'workspace.json'
    try:
        current = json.loads(metadata_path.read_text(encoding='utf-8')) if metadata_path.exists() else None
    except (OSError, ValueError):
        current = None
    if current != metadata:
        temporary = metadata_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(metadata, indent=2), encoding='utf-8')
        temporary.replace(metadata_path)
    if bpy.data.filepath:
        index_path = base / 'workspace_index.json'
        try:
            index = json.loads(index_path.read_text(encoding='utf-8')) if index_path.exists() else {}
        except (OSError, ValueError, TypeError):
            index = {}
        key = _index_keys(scene)[0]
        if index.get(key) != identity:
            index[key] = identity
            temporary = index_path.with_suffix('.tmp')
            temporary.write_text(json.dumps(index, indent=2), encoding='utf-8')
            temporary.replace(index_path)
    return path


def version_root(root):
    path = workspace_root(root) / 'scene_versions'
    path.mkdir(parents=True, exist_ok=True)
    return path

def versions(root):
    path = version_root(root) / 'index.json'
    return json.loads(path.read_text()) if path.exists() else []


def checkpoint(root, label):
    directory = version_root(root)
    entries = versions(root)
    key = uuid.uuid4().hex
    path = directory / (key + '.blend')
    original = bpy.data.filepath
    result = bpy.ops.wm.save_as_mainfile(filepath=str(path), copy=True, check_existing=False)
    if 'FINISHED' not in result or not path.exists():
        raise RuntimeError('Checkpoint could not be saved; edit was not started')
    entry = dict(version_id=key, label=str(label)[:160], created_at=time.time(),
                 path=str(path), original_filepath=original)
    entries.append(entry)
    tmp = directory / 'index.tmp'
    tmp.write_text(json.dumps(entries, indent=2))
    tmp.replace(directory / 'index.json')
    return entry


def _user_file(root, filepath):
    """`filepath` as a string when it is one of the user's own .blend files, else ''.

    Files in BlendRelay's data folder (checkpoints, earlier working copies) are not.
    """
    if not filepath:
        return ''
    path = Path(filepath).resolve()
    try:
        path.relative_to(Path(root).resolve())
        return ''
    except ValueError:
        pass
    return str(path) if path.is_file() else ''


def is_working_copy(root=None):
    """Whether the open file is a copy that Undo or a restore opened inside BlendRelay's data folder:
    <data>/workspaces/<scene id>/restored_scenes/<name>.blend."""
    parts = Path(bpy.data.filepath).parts if bpy.data.filepath else ()
    return len(parts) >= 4 and parts[-2] == 'restored_scenes' and parts[-4] == 'workspaces'


def _origin_record(working):
    """The file beside a working copy that says which of the user's files it was restored for."""
    return Path(working).with_suffix('.origin.json')


def working_copy_origin():
    """The user's file the open working copy belongs to; '' when it is not a working copy, when
    that is not known (no record) or when the file no longer exists. Read per copy, so a copy
    reopened later never offers another project's file."""
    if not is_working_copy():
        return ''
    try:
        original = json.loads(_origin_record(bpy.data.filepath).read_text(encoding='utf-8')).get('original')
    except (OSError, ValueError, AttributeError):
        return ''
    return str(Path(original)) if isinstance(original, str) and original and Path(original).is_file() else ''


def undo_saves_to(root, version_id):
    """The file Undo may save the restored scene over: the user's own file, only while it is
    the file open, has no other scene, and is the file the checkpoint was taken in. ''
    otherwise, and always in a working copy.

    A checkpoint holds the whole file, so saving it would also undo the other scenes; a
    working copy can hold an old version with fewer scenes than the saved project; and a
    copy made with Save As shares the scene's history, so a checkpoint from one version of
    the project must never be saved over another.
    """
    if other_scenes():
        return ''
    own = _user_file(root, bpy.data.filepath)
    entry = next((e for e in versions(root) if e['version_id'] == version_id), None) if version_id else None
    taken_in = _user_file(root, (entry or {}).get('original_filepath'))
    return own if own and taken_in and Path(own) == Path(taken_in) else ''


def restore_target(root, version_id=None):
    """The user's own file a restored version belongs to, for the explicit Replace action: the
    file open now or, when that is a working copy, the file the version came from."""
    entry = next((e for e in versions(root) if e['version_id'] == version_id), None) if version_id else None
    return (_user_file(root, bpy.data.filepath) or working_copy_origin()
            or _user_file(root, (entry or {}).get('original_filepath')))


def other_scenes():
    """The names of the open file's scenes other than the current one.

    A checkpoint holds the whole file, so going back to one puts these back as well.
    """
    current = bpy.context.scene
    return [scene.name for scene in bpy.data.scenes if scene != current]


def restore(root, version_id, save_to_original=False):
    """Open the scene as it was at `version_id`.

    With `save_to_original`, the restored scene is then saved under the user's own file
    name, so that Ctrl+S goes on saving that file. The checkpoint taken first keeps how
    the scene was before, so this can be reversed. When there is no such file, or it
    cannot be written, the scene stays open as a working copy in BlendRelay's data folder.
    """
    entries = versions(root)
    entry = next((e for e in entries if e['version_id'] == version_id), None)
    if entry is None:
        raise RuntimeError('Unknown version for this scene')
    path = Path(entry['path']).resolve()
    if path.parent != version_root(root).resolve() or not path.is_file():
        raise RuntimeError('Version file is unavailable')
    target = restore_target(root, version_id)
    # Only ever the file open now: never, from a working copy, the file a version came from.
    original = undo_saves_to(root, version_id) if save_to_original else ''
    backup = checkpoint(root, 'Before restoring ' + entry['label'])
    working = workspace_root(root) / 'restored_scenes' / (uuid.uuid4().hex + '.blend')
    working.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, working)
    bpy.ops.wm.open_mainfile(filepath=str(working), load_ui=False, use_scripts=False)
    result = dict(restored_version=version_id, backup=backup, working_copy=str(working), saved_to='',
                  original=target)
    if original:
        try:
            # Blender keeps the file's previous contents as .blend1, as on any save.
            done = bpy.ops.wm.save_as_mainfile(filepath=original, check_existing=False)
            saved = 'FINISHED' in done and Path(bpy.data.filepath).resolve() == Path(original)
        except RuntimeError as error:
            print(f'[BlendRelay] The restored scene could not be saved to {original}: {error}', flush=True)
            saved = False
        if saved:
            try:
                working.unlink()
            except OSError:
                pass
            result.update(working_copy='', saved_to=original,
                          message='Restored and saved to your file. The version before is kept as a checkpoint.')
            return result
    if target:
        try:
            _origin_record(working).write_text(json.dumps({'original': target}), encoding='utf-8')
        except OSError as error:
            print(f'[BlendRelay] Could not note which file the working copy belongs to: {error}', flush=True)
    result['message'] = ('Restored into a working copy in BlendRelay\'s data folder; your file is unchanged. '
                         + (f'Use "Replace {Path(target).name}" in the BlendRelay panel to keep this version there.'
                            if target else 'Use File > Save As to keep it under your own file name.'))
    return result


# ── Unicode-safe object lookup ────────────────────────────────────────────────

def _normalise_variants(s):
    """Yield Unicode normalisations + Latin-1/UTF-8 re-encode variants."""
    yield s
    for form in ('NFC', 'NFD', 'NFKC', 'NFKD'):
        try:
            yield unicodedata.normalize(form, s)
        except Exception:
            pass
    try:
        yield s.encode('latin-1').decode('utf-8')
    except Exception:
        pass
    try:
        yield s.encode('utf-8').decode('latin-1')
    except Exception:
        pass


def _names_match(a, b):
    variants_b = set(_normalise_variants(b))
    for v in _normalise_variants(a):
        if v in variants_b:
            return True
    return False


def _find_object(name):
    """Unicode-safe bpy.data.objects lookup."""
    obj = bpy.data.objects.get(name)
    if obj:
        return obj
    for variant in _normalise_variants(name):
        obj = bpy.data.objects.get(variant)
        if obj:
            return obj
    for obj in bpy.data.objects:
        if _names_match(obj.name, name):
            return obj
    return None


def _make_safe_lookup():
    class _SafeObjects:
        def __getitem__(self, key):
            obj = _find_object(key)
            if obj is None:
                raise KeyError(f'Object not found (tried Unicode normalisations): {key!r}')
            return obj
        def __getattr__(self, attr):
            return getattr(bpy.data.objects, attr)
        def __iter__(self):
            return iter(bpy.data.objects)
        def __len__(self):
            return len(bpy.data.objects)
        def get(self, key, default=None):
            return _find_object(key) or default
    return _SafeObjects()


def _make_bpy_proxy():
    import mathutils as _mu
    safe_objects = _make_safe_lookup()

    class _BpyDataProxy:
        def __getattr__(self, attr):
            return safe_objects if attr == 'objects' else getattr(bpy.data, attr)

    class _BpyProxy:
        _d = _BpyDataProxy()
        def __getattr__(self, attr):
            return self._d if attr == 'data' else getattr(bpy, attr)

    return _BpyProxy(), _mu


# ── Geometry helpers ──────────────────────────────────────────────────────────

def _object_aabb(obj):
    """World-space AABB from bound_box — O(8) cost regardless of poly count."""
    import mathutils
    bound_box = getattr(obj, 'bound_box', None)
    if not bound_box:
        return None
    try:
        mw = obj.matrix_world
        xs, ys, zs = [], [], []
        for corner in bound_box:
            world = mw @ mathutils.Vector(corner)
            xs.append(world.x); ys.append(world.y); zs.append(world.z)
        return {
            'aabb_min': [round(min(xs), 3), round(min(ys), 3), round(min(zs), 3)],
            'aabb_max': [round(max(xs), 3), round(max(ys), 3), round(max(zs), 3)],
            'dimensions': [round(float(obj.dimensions.x), 3),
                           round(float(obj.dimensions.y), 3),
                           round(float(obj.dimensions.z), 3)],
        }
    except Exception:
        return None


def _object_summary(obj, detail=False):
    info = {'name': obj.name, 'type': obj.type,
            'location': [round(float(v), 3) for v in obj.location],
            'visible': obj.visible_get(), 'hide_viewport': obj.hide_viewport,
            'hide_render': obj.hide_render}
    if not detail: return info
    info.update(rotation=[round(float(v), 4) for v in obj.rotation_euler],
                scale=[round(float(v), 4) for v in obj.scale],
                mode=getattr(obj, 'mode', 'OBJECT'))
    bounds = _object_aabb(obj)
    if bounds: info.update(bounds)
    data = getattr(obj, 'data', None)
    if obj.type == 'MESH' and data:
        info['mesh'] = {'vertices': len(data.vertices), 'edges': len(data.edges),
                        'polygons': len(data.polygons), 'uv_layers': [layer.name for layer in data.uv_layers],
                        'shape_keys': [key.name for key in data.shape_keys.key_blocks] if data.shape_keys else []}
        info['vertex_groups'] = [group.name for group in obj.vertex_groups[:50]]
    elif obj.type in {'CURVE', 'SURFACE', 'FONT'} and data:
        info['curve'] = {'splines': len(getattr(data, 'splines', [])),
                         'dimensions': getattr(data, 'dimensions', None),
                         'resolution_u': getattr(data, 'resolution_u', None)}
        if obj.type == 'FONT': info['curve']['text'] = data.body[:2000]
    elif obj.type == 'ARMATURE' and data:
        info['armature'] = {'bones': len(data.bones), 'bone_names': [bone.name for bone in data.bones[:100]],
                            'display_type': obj.data.display_type}
    elif obj.type == 'CAMERA' and data:
        info['camera'] = {'type': data.type, 'lens': data.lens, 'clip_start': data.clip_start,
                          'clip_end': data.clip_end, 'dof': data.dof.use_dof}
    elif obj.type == 'LIGHT' and data:
        info['light'] = {'type': data.type, 'energy': data.energy, 'color': list(data.color),
                         'use_shadow': getattr(data, 'use_shadow', None)}
    if data and hasattr(data, 'materials'):
        info['materials'] = [material.name if material else None for material in data.materials]
    if obj.parent: info['parent'] = obj.parent.name
    info['children'] = [child.name for child in obj.children[:50]]
    info['modifiers'] = [{'name': modifier.name, 'type': modifier.type} for modifier in obj.modifiers[:30]]
    info['constraints'] = [{'name': constraint.name, 'type': constraint.type,
                            'target': getattr(getattr(constraint, 'target', None), 'name', None)}
                           for constraint in obj.constraints[:30]]
    animation = getattr(obj, 'animation_data', None)
    if animation:
        info['animation'] = {'action': animation.action.name if animation.action else None,
                             'nla_tracks': [track.name for track in animation.nla_tracks[:30]],
                             'drivers': len(animation.drivers)}
    return info


def inspect_blender_data(data_type, offset=0, limit=50):
    if not isinstance(offset, int) or offset < 0: raise ValueError('offset must be >= 0')
    limit = max(1, min(200, int(limit)))
    sources = {
        'objects': bpy.data.objects, 'collections': bpy.data.collections, 'materials': bpy.data.materials,
        'node_groups': bpy.data.node_groups, 'actions': bpy.data.actions, 'armatures': bpy.data.armatures,
        'images': bpy.data.images, 'worlds': bpy.data.worlds, 'cameras': bpy.data.cameras,
        'lights': bpy.data.lights, 'scenes': bpy.data.scenes,
    }
    if data_type not in sources: raise ValueError('Unsupported Blender data type')
    values = list(sources[data_type]); page = values[offset:offset + limit]; items = []
    for item in page:
        row = {'name': item.name, 'users': item.users, 'library': item.library.filepath if item.library else None}
        if data_type == 'objects': row = _object_summary(item, detail=True)
        elif data_type == 'collections': row.update(objects=[obj.name for obj in item.objects[:100]], children=[c.name for c in item.children[:50]])
        elif data_type == 'materials': row.update(use_nodes=item.use_nodes, node_count=len(item.node_tree.nodes) if item.node_tree else 0)
        elif data_type == 'node_groups': row.update(tree_type=item.bl_idname, nodes=len(item.nodes), links=len(item.links))
        elif data_type == 'actions': row.update(frame_range=list(item.frame_range), fcurves=len(getattr(item, 'fcurves', [])))
        elif data_type == 'armatures': row.update(bones=[bone.name for bone in item.bones[:100]])
        elif data_type == 'images': row.update(size=list(item.size), filepath=item.filepath, source=item.source)
        elif data_type == 'worlds': row.update(use_nodes=item.use_nodes, node_count=len(item.node_tree.nodes) if item.node_tree else 0)
        elif data_type == 'cameras': row.update(type=item.type, lens=item.lens, clip=[item.clip_start, item.clip_end])
        elif data_type == 'lights': row.update(type=item.type, energy=item.energy, color=list(item.color))
        elif data_type == 'scenes': row.update(frame=[item.frame_start, item.frame_end, item.frame_current], engine=item.render.engine,
                                               objects=len(item.objects), world=item.world.name if item.world else None)
        items.append(row)
    return {'data_type': data_type, 'total': len(values), 'offset': offset,
            'truncated': offset + limit < len(values), 'items': items}


# ── Named inspect / info functions (blender-mcp pattern) ─────────────────────

def get_scene_info():
    """Ultra-compact scene summary — max 20 objects, name/type/location only.
    Use get_object_info(name) for AABB and mesh detail on specific objects.
    """
    scene = bpy.context.scene
    only_selected = getattr(scene, 'blendrelay_only_selected', False)
    all_objects = list(bpy.context.selected_objects) if only_selected else list(scene.objects)
    selected = [o.name for o in bpy.context.selected_objects]
    note = (f'Scope: {len(all_objects)} selected objects only.' if only_selected else
            f'{len(all_objects)} objects total. '
            'Use get_object_info(name) for AABB/detail, '
            'or inspect with names=[...] for targeted lookup.')
    return {
        'scene': scene.name,
        'filepath': bpy.data.filepath,
        'object_count': len(all_objects),
        'only_selected': only_selected,
        'selected': selected,
        'mode': bpy.context.mode,
        'active_object': bpy.context.active_object.name if bpy.context.active_object else None,
        'frame': {'start': scene.frame_start, 'end': scene.frame_end, 'current': scene.frame_current},
        'render': {'engine': scene.render.engine, 'resolution': [scene.render.resolution_x, scene.render.resolution_y],
                   'camera': scene.camera.name if scene.camera else None},
        'world': scene.world.name if scene.world else None,
        'collections': [c.name for c in bpy.data.collections[:100]],
        'viewport_sketch': sketch.payload(scene),
        'objects': [_object_summary(o) for o in all_objects[:20]],
        'note': note,
    }


def get_object_info(name):
    """Detailed info for ONE object — AABB, mesh counts, materials, modifiers.
    Name lookup is Unicode-normalised (handles the Â· vs · corruption).
    """
    obj = _find_object(name)
    if obj is None:
        similar = [o.name for o in bpy.data.objects if name.lower()[:5] in o.name.lower()][:10]
        return {'error': f'Object not found: {name!r}', 'similar_names': similar}
    return _object_summary(obj, detail=True)


def inspect_scene(offset=0, limit=20, object_name=None, names=None):
    """Scene inspect — compact list (default 20, max 200 objects).
    - names: list of object names for targeted detailed lookup (most efficient)
    - object_name: filter by single name (Unicode-safe)
    - offset / limit: pagination
    """
    if not isinstance(offset, int) or offset < 0:
        raise ValueError('offset must be >= 0')
    limit = max(1, min(200, int(limit)))
    only_selected = getattr(bpy.context.scene, 'blendrelay_only_selected', False)
    all_objects = list(bpy.context.selected_objects) if only_selected else list(bpy.context.scene.objects)

    if names is not None:
        result_objs = []
        for n in names[:50]:
            obj = _find_object(n)
            if obj:
                result_objs.append(_object_summary(obj, detail=True))
            else:
                result_objs.append({'name': n, 'error': 'not found'})
        return dict(scene=bpy.context.scene.name, filepath=bpy.data.filepath,
                    mode=bpy.context.mode, edit_context=edit_context.capture(bpy.context), total=len(all_objects),
                    only_selected=only_selected,
                    selection=[o.name for o in bpy.context.selected_objects],
                    viewport_sketch=sketch.payload(bpy.context.scene),
                    objects=result_objs)

    if object_name is not None:
        filtered = [o for o in all_objects if _names_match(o.name, object_name)]
    else:
        filtered = all_objects

    return dict(scene=bpy.context.scene.name, filepath=bpy.data.filepath,
                mode=bpy.context.mode, edit_context=edit_context.capture(bpy.context), total=len(filtered),
                only_selected=only_selected,
                selection=[o.name for o in bpy.context.selected_objects],
                viewport_sketch=sketch.payload(bpy.context.scene),
                objects=[_object_summary(o) for o in filtered[offset:offset + limit]])


def _view_spaces():
    wm = getattr(bpy.context, 'window_manager', None)
    for win in (wm.windows if wm else ()):
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                for space in area.spaces:
                    if space.type == 'VIEW_3D':
                        yield area, space


def viewport_state():
    """The overlay switches of each open 3D view, kept for the length of one job.

    A handful of values, not a scene snapshot; nothing is held past the job.
    """
    try:
        return [(space, space.overlay.show_overlays, space.overlay.show_outline_selected)
                for _area, space in _view_spaces()]
    except Exception:
        return []


def restore_viewport_state(state=None):
    """Put each 3D view's overlays and selected-object outline back after a job.

    With a state from viewport_state() the user's own choices come back, including
    overlays they had turned off; without one (older callers), both are switched on.
    Objects' selection locks are never changed: a lock the user or a recipe set stays.
    """
    try:
        if state is None:
            for area, space in _view_spaces():
                space.overlay.show_overlays = True
                space.overlay.show_outline_selected = True
                area.tag_redraw()
            return
        for space, overlays, outline in state:
            try:
                if space.overlay.show_overlays != overlays:
                    space.overlay.show_overlays = overlays
                if space.overlay.show_outline_selected != outline:
                    space.overlay.show_outline_selected = outline
            except (ReferenceError, AttributeError):
                continue  # A view closed or a file loaded by the job.
        for area, _space in _view_spaces():
            area.tag_redraw()
    except Exception:
        pass


def _scene_snapshot():
    return {'objects':set(bpy.data.objects.keys()),'materials':set(bpy.data.materials.keys()),
            'collections':set(bpy.data.collections.keys())}


def _scene_progress(before):
    current=_scene_snapshot();points=[]
    for obj in bpy.context.scene.objects:
        try:points.extend(tuple(obj.matrix_world @ __import__('mathutils').Vector(corner)) for corner in obj.bound_box)
        except Exception:pass
    bounds=[0,0,0]
    if points:
        bounds=[round(max(p[i] for p in points)-min(p[i] for p in points),3) for i in range(3)]
    return {'created_objects':sorted(current['objects']-before['objects'])[:200],
            'created_object_count':len(current['objects']-before['objects']),
            'removed_object_count':len(before['objects']-current['objects']),
            'created_materials':sorted(current['materials']-before['materials'])[:100],
            'created_collection_count':len(current['collections']-before['collections']),
            'scene_object_count':len(current['objects']),'scene_bounds':bounds}

def _problems_after(progress):
    """What a build left floating or too heavy, in plain sentences; quiet when the scene is large or fine.

    Only what this step created is reported (the scene's other objects are still the
    neighbours it is measured against). Floating is found by sampling, so it is labelled
    a candidate: a hanging lamp or a flying bird can be meant.
    """
    try:
        from . import organic
        if not progress.get('created_object_count'):
            return []
        meshes = [obj for obj in bpy.context.view_layer.objects if obj.type == 'MESH' and obj.visible_get()]
        if len(meshes) > 60 or sum(len(obj.data.polygons) for obj in meshes) > 1500000:
            return []
        created = progress.get('created_objects')
        problems = []
        for line in organic.check(quick=True)['problems']:
            if 'floats' in line:
                if created is not None and not any(f"'{name}'" in line for name in created):
                    continue  # Not this step's object.
                line = f'Candidate (sampled, may be intended): {line}'
            problems.append(line)
        return problems[:6]
    except Exception:
        return []


class _ChangeWatch:
    """Which datablocks one job changed, from Blender's own update tracking.

    Pending updates are flushed first, so the user's own earlier changes are not counted.
    A depsgraph handler then listens for the whole job: a script, a helper or a save may
    evaluate the depsgraph several times (view_layer.update(), ray casts), and each of those
    evaluations reports what changed since the previous one. summary() flushes the rest and
    detaches the handler; close() detaches it in any case. Arbitrary Python can change data
    Blender does not re-evaluate (a custom property, mesh coordinates without mesh.update()),
    so an empty list means "no change detected", not "nothing changed".
    """
    LIMIT = 200

    def __init__(self):
        self.changed = {}
        self.reshaped = {}  # Objects whose geometry was re-evaluated, in order: mesh diagnostics read these.
        self._handler = None
        try:
            bpy.context.evaluated_depsgraph_get()
        except Exception:
            pass

        def collect(scene, depsgraph):
            for update in depsgraph.updates:
                if len(self.changed) >= self.LIMIT:
                    return
                try:
                    kind, name = type(update.id).__name__, update.id.name
                    self.changed[(kind, name)] = True
                    if kind == 'Object' and update.is_updated_geometry:
                        self.reshaped[name] = True
                except (ReferenceError, AttributeError):
                    continue

        try:
            bpy.app.handlers.depsgraph_update_post.append(collect)
            self._handler = collect
        except Exception:
            pass

    def close(self):
        handler, self._handler = self._handler, None
        try:
            handlers = bpy.app.handlers.depsgraph_update_post
            if handler is not None and handler in handlers:
                handlers.remove(handler)
        except Exception:
            pass

    def summary(self, sample=8):
        if self._handler is not None:
            try:
                bpy.context.evaluated_depsgraph_get()
            except Exception:
                pass
            self.close()
        names = [f'{kind}:{name}' for kind, name in self.changed]
        return {'count': len(names), 'sample': names[:sample], 'truncated': len(names) > sample}


def _after_job(before_state, watch):
    """(progress, changed, checks) of a finished job, the change list taken first."""
    changed = watch.summary()
    return _scene_progress(before_state), changed, scene_helpers.end_checks()


def _evidence(progress, changed, checks):
    """Fill a job's progress with what changed and what was checked, in a few hundred bytes."""
    progress['changed'] = changed
    progress['checks'] = checks or {'status': 'unverified', 'scope': 'arbitrary Python'}
    return progress


def _mesh_report(progress, watch):
    """Add bounded mesh diagnostics for the objects this job created or reshaped; never changes them.

    Only those objects are read (no scene scan, no depsgraph evaluation); the report says when
    caps or a cut-short change list left some out. Diagnostics never fail the job.
    """
    try:
        from . import mesh_diagnostics
        created = list(progress.get('created_objects') or [])
        names = created + [name for name in watch.reshaped if name not in created]
        truncated = (progress.get('created_object_count', 0) > len(created)
                     or len(watch.changed) >= watch.LIMIT)
        report = mesh_diagnostics.diagnose(names, truncated=truncated)
        if report:
            progress['mesh'] = report
    except Exception as error:
        progress['mesh'] = {'complete': False, 'error': f'{type(error).__name__}: {error}'[:200]}
    return progress


def execute_code(code, label='Prompt edit'):
    """Execute Python WITHOUT checkpointing — fast path like blender-mcp.
    No .blend saves. Returns {executed, result, output}.
    """
    if not isinstance(code, str):
        raise ValueError('code must be Python text')
    before_state=_scene_snapshot()
    try:
        code = code.encode('latin-1').decode('utf-8')
    except (UnicodeDecodeError, UnicodeEncodeError):
        pass
    bpy_proxy, mathutils = _make_bpy_proxy()
    editing_state = edit_context.remember()
    views = viewport_state()
    namespace = {'bpy': bpy_proxy, 'mathutils': mathutils, 'br': scene_helpers, '__name__': '__blendrelay__'}
    watch = _ChangeWatch()
    scene_helpers.begin_checks()
    try:
        compiled = compile(code, '<BlendRelay MCP>', 'exec')
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            exec(compiled, namespace, namespace)
        value = namespace.get('result')
        value = json.loads(json.dumps(value, default=str))
        if len(json.dumps(value)) > 100000:
            value = {'truncated': True, 'text': str(value)[:100000]}
        return {'executed': True, 'result': value, 'output': buf.getvalue()[-10000:],
                'progress':_evidence(*_after_job(before_state, watch))}
    except Exception:
        return {'executed': False, 'error': traceback.format_exc()[-8000:],
                'progress':_evidence(*_after_job(before_state, watch))}
    finally:
        watch.close()
        try:
            edit_context.restore(editing_state)
        except Exception as error:
            print("BlendRelay could not restore editing mode:", error)
        restore_viewport_state(views)


def execute(root, code, label='Prompt edit', save_checkpoint=False, **kwargs):
    """Execute Python code in Blender.
    Checkpoints are not saved continuously on every step by default.
    A checkpoint is saved automatically after the AI generation process finishes,
    or when save_checkpoint=True is explicitly requested.
    """
    if not isinstance(code, str):
        raise ValueError('code must be Python text')
    try:
        code = code.encode('latin-1').decode('utf-8')
    except (UnicodeDecodeError, UnicodeEncodeError):
        pass
    bpy_proxy, mathutils = _make_bpy_proxy()
    editing_state = edit_context.remember()
    views = viewport_state()
    namespace = {'bpy': bpy_proxy, 'mathutils': mathutils, 'br': scene_helpers, '__name__': '__blendrelay__'}
    before_state=_scene_snapshot()
    should_checkpoint = bool(save_checkpoint or kwargs.get('checkpoint', False))
    before = checkpoint(root, 'Before: ' + label) if should_checkpoint else None
    output = io.StringIO()
    watch = _ChangeWatch()
    scene_helpers.begin_checks()
    try:
        compiled = compile(code, '<BlendRelay MCP>', 'exec')
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            exec(compiled, namespace, namespace)
        changed = watch.summary()  # Before the checkpoint: saving is not the script's change.
        after = checkpoint(root, label) if should_checkpoint else None
        value = namespace.get('result')
        value = json.loads(json.dumps(value, default=str))
        if len(json.dumps(value)) > 100000:
            value = {'truncated': True, 'text': str(value)[:100000]}
        res = dict(output=output.getvalue()[-100000:], result=value,
                   progress=_mesh_report(_evidence(_scene_progress(before_state), changed, scene_helpers.end_checks()),
                                         watch))
        if before:
            res['before'] = before
        if after:
            res['after'] = after
        problems = _problems_after(res['progress'])
        if problems:
            res['progress']['problems'] = problems
        look = kwargs.get('look')
        if look:
            # The picture rides back with the result of the build: one step in place of two.
            try:
                shot = screenshot(root, max_dimension=kwargs.get('look_size', 1024), view=look, only=kwargs.get('look_only'))
                res.update({key: shot[key] for key in ('image_path', 'mime_type', 'view', 'views', 'layout', 'brightness',
                                                       'shading', 'warning') if key in shot})
            except Exception as error:
                res['look_error'] = f'{type(error).__name__}: {error}'
        return res
    except Exception:
        res = dict(failed=True, error=traceback.format_exc()[-12000:],
                    output=output.getvalue()[-100000:],
                    progress=_mesh_report(_evidence(*_after_job(before_state, watch)), watch),
                    recovery='Fix the error in your script and continue. Do NOT restore the scene unless specifically instructed by the user.')
        if before:
            res['before'] = before
        return res
    finally:
        watch.close()
        try:
            edit_context.restore(editing_state)
        except Exception as error:
            print("BlendRelay could not restore editing mode:", error)
        restore_viewport_state(views)


def build_batch(operations, label='Scene batch'):
    if not isinstance(operations, list) or not operations: raise ValueError('operations must be a non-empty list')
    views = viewport_state()
    created, materials = [], []
    for index, operation in enumerate(operations):
        if not isinstance(operation, dict): raise ValueError(f'operation {index} must be an object')
        kind = operation.get('type'); name = operation.get('name', f'BlendRelay {index + 1}')
        target = scene_helpers.collection(operation['collection']) if operation.get('collection') else None
        material = bpy.data.materials.get(operation.get('material', ''))
        obj = None
        if kind == 'collection': obj = scene_helpers.collection(name)
        elif kind == 'material':
            obj = scene_helpers.material(name, operation.get('color', (.8,.8,.8,1)), operation.get('metallic', 0), operation.get('roughness', .5)); materials.append(obj.name)
        elif kind == 'cube': obj = scene_helpers.cube(name, operation.get('location', (0,0,0)), operation.get('dimensions', (1,1,1)), material, target, operation.get('bevel', 0))
        elif kind == 'cylinder': obj = scene_helpers.cylinder(name, operation.get('location', (0,0,0)), operation.get('radius', 1), operation.get('depth', 2), operation.get('vertices', 32), material, target)
        elif kind in {'sphere','cone','plane','torus'}:
            operators = {'sphere': bpy.ops.mesh.primitive_uv_sphere_add, 'cone': bpy.ops.mesh.primitive_cone_add,
                         'plane': bpy.ops.mesh.primitive_plane_add, 'torus': bpy.ops.mesh.primitive_torus_add}
            kwargs = {'location': operation.get('location', (0,0,0)), 'rotation': operation.get('rotation', (0,0,0))}
            if kind == 'sphere': kwargs.update(segments=operation.get('vertices', 32), radius=operation.get('radius', 1))
            elif kind == 'cone': kwargs.update(vertices=operation.get('vertices', 32), radius1=operation.get('radius', 1), depth=operation.get('depth', 2))
            elif kind == 'plane': kwargs.update(size=operation.get('size', 2))
            else: kwargs.update(major_radius=operation.get('radius', 1), major_segments=operation.get('vertices', 48))
            operators[kind](**kwargs); obj = bpy.context.object; obj.name = name
            if operation.get('dimensions'): obj.dimensions = operation['dimensions']
            if target: scene_helpers._move_to(obj, target)
            if material: scene_helpers.assign(obj, material)
        elif kind == 'empty':
            obj = bpy.data.objects.new(name, None); (target or bpy.context.scene.collection).objects.link(obj); obj.location = operation.get('location', (0,0,0))
        elif kind == 'text':
            data = bpy.data.curves.new(name, 'FONT'); data.body = operation.get('text', '')
            obj = bpy.data.objects.new(name, data); (target or bpy.context.scene.collection).objects.link(obj); obj.location = operation.get('location', (0,0,0))
        elif kind in {'area_light','point_light','sun_light'}:
            light_type = {'area_light':'AREA','point_light':'POINT','sun_light':'SUN'}[kind]
            data = bpy.data.lights.new(name, light_type); data.energy = operation.get('energy', 1000); data.color = operation.get('color', (1,1,1))[:3]
            if light_type == 'AREA': data.shape = 'DISK'; data.size = operation.get('size', 5)
            obj = bpy.data.objects.new(name, data); (target or bpy.context.scene.collection).objects.link(obj)
            obj.location = operation.get('location', (0,0,5)); obj.rotation_euler = operation.get('rotation', (0,0,0))
        elif kind == 'camera': obj = scene_helpers.camera(name, operation.get('location', (10,-10,8)), operation.get('target', (0,0,0)), operation.get('lens', 45))
        elif kind == 'world': obj = scene_helpers.world(operation.get('color', (.05,.05,.05,1)), operation.get('strength', .5))
        elif kind == 'assign_material':
            obj = bpy.data.objects.get(operation.get('object', ''))
            if not obj or not material: raise ValueError(f'operation {index}: object and material must exist')
            scene_helpers.assign(obj, material)
        elif kind == 'transform':
            obj = bpy.data.objects.get(operation.get('object', ''))
            if not obj: raise ValueError(f'operation {index}: object does not exist')
            if 'location' in operation: obj.location = operation['location']
            if 'rotation' in operation: obj.rotation_euler = operation['rotation']
            if 'scale' in operation: obj.scale = operation['scale']
            if 'dimensions' in operation: obj.dimensions = operation['dimensions']
        elif kind == 'parent':
            obj = bpy.data.objects.get(operation.get('object', '')); parent = bpy.data.objects.get(operation.get('parent', ''))
            if not obj or not parent: raise ValueError(f'operation {index}: object and parent must exist')
            world = obj.matrix_world.copy(); obj.parent = parent; obj.matrix_world = world
        elif kind == 'duplicate':
            source = bpy.data.objects.get(operation.get('source', ''))
            if not source: raise ValueError(f'operation {index}: source does not exist')
            obj = source.copy(); obj.data = source.data.copy() if source.data else None; obj.name = name
            (target or bpy.context.scene.collection).objects.link(obj)
            if 'location' in operation: obj.location = operation['location']
        elif kind == 'delete':
            obj = bpy.data.objects.get(operation.get('object', name))
            if not obj: raise ValueError(f'operation {index}: object does not exist')
            bpy.data.objects.remove(obj, do_unlink=True); obj = None
        elif kind == 'modifier':
            obj = bpy.data.objects.get(operation.get('object', ''))
            if not obj: raise ValueError(f'operation {index}: object does not exist')
            obj.modifiers.new(name, operation.get('modifier_type', 'BEVEL'))
        elif kind == 'keyframe':
            obj = bpy.data.objects.get(operation.get('object', ''))
            if not obj: raise ValueError(f'operation {index}: object does not exist')
            obj.keyframe_insert(data_path=operation.get('data_path', 'location'), frame=operation.get('frame', bpy.context.scene.frame_current))
        else: raise ValueError(f'operation {index}: unsupported type {kind!r}')
        if obj is not None and hasattr(obj, 'rotation_euler'):
            if 'rotation' in operation and kind not in {'transform'}: obj.rotation_euler = operation['rotation']
            if 'scale' in operation and kind not in {'transform'}: obj.scale = operation['scale']
        if hasattr(obj, 'name') and kind not in {'material','world','assign_material','transform','parent','modifier','keyframe'}: created.append(obj.name)
    restore_viewport_state(views)
    return {'executed': True, 'label': label, 'operations': len(operations), 'created': created, 'materials': materials}


# ── Viewport capture ──────────────────────────────────────────────────────────

def draw_sketch_on_image(path, strokes):
    """Composite normalized viewport strokes onto an OpenGL viewport capture."""
    if not strokes:
        return
    image = bpy.data.images.load(str(path), check_existing=False)
    width, height = image.size
    pixels = array('f', [0.0]) * (width * height * 4)
    image.pixels.foreach_get(pixels)

    def pixel(x, y):
        if 0 <= x < width and 0 <= y < height:
            index = 4 * (y * width + x)
            pixels[index:index + 4] = array('f', (0.16, 0.72, 1.0, 1.0))

    def line(first, last):
        x0, y0 = round(first[0] * (width - 1)), round(first[1] * (height - 1))
        x1, y1 = round(last[0] * (width - 1)), round(last[1] * (height - 1))
        dx = abs(x1 - x0); step_x = 1 if x0 < x1 else -1
        dy = -abs(y1 - y0); step_y = 1 if y0 < y1 else -1
        error = dx + dy
        while True:
            for ox in (-1, 0, 1):
                for oy in (-1, 0, 1):
                    pixel(x0 + ox, y0 + oy)
            if x0 == x1 and y0 == y1:
                break
            doubled = 2 * error
            if doubled >= dy: error += dy; x0 += step_x
            if doubled <= dx: error += dx; y0 += step_y

    for stroke in strokes:
        for first, last in zip(stroke, stroke[1:]):
            line(first, last)
    image.pixels.foreach_set(pixels)
    image.filepath_raw = str(path)
    image.file_format = 'JPEG' if str(path).lower().endswith(('.jpg', '.jpeg')) else 'PNG'
    image.save()
    bpy.data.images.remove(image)


CAPTURE_KEEP = 40
CAPTURE_MAX_AGE = 6 * 60 * 60
TRANSPORT_BUDGET = 450000


def _capture_dir(root):
    """Unique per-capture files, so a later capture never overwrites one being read.

    Captures may be attached to prompts as reference images, so only old files
    beyond the newest CAPTURE_KEEP are pruned.
    """
    directory = workspace_root(root) / 'captures'
    directory.mkdir(parents=True, exist_ok=True)
    files = sorted((p for p in directory.iterdir() if p.is_file()),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    cutoff = time.time() - CAPTURE_MAX_AGE
    for stale in files[CAPTURE_KEEP:]:
        if stale.stat().st_mtime < cutoff:
            stale.unlink(missing_ok=True)
    return directory


def _shrink_to_jpeg(source, target, max_side, quality):
    """Re-encode an image as JPEG without touching the scene's render settings."""
    img = bpy.data.images.load(str(source), check_existing=False)
    try:
        w, h = img.size
        if max(w, h) > max_side:
            factor = max_side / max(w, h)
            img.scale(max(1, round(w * factor)), max(1, round(h * factor)))
        img.file_format = 'JPEG'
        img.save(filepath=str(target), quality=quality)
    finally:
        bpy.data.images.remove(img)


def _brightness(path):
    """Mean brightness of an image file from 0 to 1, or None when it cannot be read."""
    try:
        img = bpy.data.images.load(str(path), check_existing=False)
        try:
            pixels = _float_pixels(img.size[0] * img.size[1])
            img.pixels.foreach_get(pixels)
            return _mean_brightness(pixels)
        finally:
            bpy.data.images.remove(img)
    except Exception:
        return None


class _Only:
    """Show nothing but the named objects (and lights and cameras) for the length of a capture."""

    def __init__(self, names):
        self.names = set(names or ())
        self.changed = []

    def __enter__(self):
        if not self.names:
            return self
        missing = [name for name in self.names if _find_object(name) is None]
        if missing:
            raise ValueError(f'objects to look at do not exist: {missing}')
        keep = set()
        for name in self.names:
            obj = _find_object(name)
            keep.add(obj)
            keep.update(obj.children_recursive)
        for obj in bpy.context.view_layer.objects:
            if obj in keep or obj.type in ('LIGHT', 'CAMERA') or not obj.visible_get():
                continue
            self.changed.append((obj, obj.hide_render))
            obj.hide_render = True
            obj.hide_set(True)
        return self

    def __exit__(self, *_):
        for obj, hidden in self.changed:
            try:
                obj.hide_render = hidden
                obj.hide_set(False)
            except ReferenceError:
                pass


AROUND = ('front', 'front right', 'back right', 'back', 'left', 'above')


# Pixels are handled as plain float arrays, not NumPy: an add-on can put its own NumPy in
# Blender's shared modules folder, and a broken copy there replaces Blender's for everyone.

def _float_pixels(count):
    """A zeroed RGBA float buffer for `count` pixels, for Image.pixels.foreach_get/foreach_set."""
    return array('f', bytes(4 * 4 * count))


def _contact_sheet(tiles, wide, tall):
    """Six RGBA tiles of `wide` x `tall` as one image, three across, with thin dark lines between.

    Image rows run from the bottom up, so the second row of views is written first.
    """
    row = wide * 4
    sheet = array('f')
    for group in (tiles[3:], tiles[:3]):
        for y in range(tall):
            start = y * row
            for tile in group:
                sheet.extend(tile[start:start + row])
    width = wide * 3
    line = (.1, .1, .1)
    for y in range(tall * 2):
        for x in (wide - 1, wide, 2 * wide - 1, 2 * wide):
            index = (y * width + x) * 4
            sheet[index:index + 3] = array('f', line)
    for y in (tall - 1, tall):
        for x in range(width):
            index = (y * width + x) * 4
            sheet[index:index + 3] = array('f', line)
    return sheet


def _mean_brightness(pixels, step=7):
    """Mean of the colour channels over every `step`-th pixel of an RGBA float buffer."""
    stride = 4 * step
    samples = len(pixels[0::stride])
    if not samples:
        return None
    total = sum(pixels[0::stride]) + sum(pixels[1::stride]) + sum(pixels[2::stride])
    return round(total / (3 * samples), 3)


def around_tile_width(max_dimension):
    """The width each of the six views is rendered at: a third of `max_dimension`, but at
    least 96 px so a small request still shows something (the sheet is scaled down after)."""
    return max(96, min(640, int(max_dimension) // 3))


def around_sheet_size(max_dimension):
    """The size of the finished six-view image: never wider than `max_dimension`."""
    wide = around_tile_width(max_dimension)
    width, height = 3 * wide, 2 * round(wide * .8)
    limit = max(1, min(int(max_dimension), width))
    return limit, max(1, round(height * limit / width))


def _around(root, max_dimension, only):
    """One image of six views around the subject: every side at once, lit from the camera.

    The views are in AROUND's order, left to right in two rows. The subject is the named
    objects, or everything visible. It is a quick render with a light of its own, so the
    picture does not depend on the scene's lighting.
    """
    import math
    from mathutils import Vector
    scene = bpy.context.scene
    subject = ([_find_object(name) for name in only] if only else
               [obj for obj in bpy.context.view_layer.objects
                if obj.type in ('MESH', 'CURVE', 'SURFACE', 'META', 'FONT') and obj.visible_get() and obj.display_type != 'WIRE'])
    corners = [obj.matrix_world @ Vector(corner) for obj in subject for corner in obj.bound_box]
    if not corners:
        raise RuntimeError('There is nothing to look at')
    low = Vector(tuple(min(corner[axis] for corner in corners) for axis in range(3)))
    high = Vector(tuple(max(corner[axis] for corner in corners) for axis in range(3)))
    middle, reach = (low + high) / 2, max((high - low).length / 2, 1e-3)
    r = scene.render
    old = (r.filepath, r.resolution_x, r.resolution_y, r.resolution_percentage, r.image_settings.file_format, r.engine,
           scene.camera, r.film_transparent, r.use_border, r.use_crop_to_border, r.pixel_aspect_x, r.pixel_aspect_y)
    samples = getattr(getattr(scene, 'eevee', None), 'taa_render_samples', None)
    # Three views side by side; the finished sheet is scaled to fit the size asked for.
    wide = around_tile_width(max_dimension)
    tall = round(wide * .8)
    lens = bpy.data.cameras.new('BlendRelay look')
    eye = bpy.data.objects.new('BlendRelay look', lens)
    lamp_data = bpy.data.lights.new('BlendRelay look light', 'SUN')
    lamp_data.energy = 2.5
    lamp = bpy.data.objects.new('BlendRelay look light', lamp_data)
    scene.collection.objects.link(eye)
    scene.collection.objects.link(lamp)
    lens.lens = 50
    distance = reach / math.tan(math.atan(lens.sensor_width / 2 / lens.lens) * .8) * 1.15
    lens.clip_start, lens.clip_end = max(distance - reach * 3, reach * .01), distance + reach * 4
    folder = _capture_dir(root)
    tiles, files = [], []
    try:
        if r.engine == 'CYCLES':
            try:
                r.engine = 'BLENDER_EEVEE'
            except TypeError:  # Blender 4.2 to 4.5 name it EEVEE Next.
                r.engine = 'BLENDER_EEVEE_NEXT'
        if samples is not None:
            scene.eevee.taa_render_samples = min(samples, 8)
        r.resolution_x, r.resolution_y, r.resolution_percentage = wide, tall, 100
        # A render region would crop each view to part of the picture, and stretched pixels would distort it.
        r.use_border = r.use_crop_to_border = False
        r.pixel_aspect_x = r.pixel_aspect_y = 1.0
        r.image_settings.file_format = 'PNG'
        scene.camera = eye
        for turn, lift in ((0, 12), (55, 18), (125, 18), (180, 12), (270, 12), (30, 68)):
            away = Vector((math.sin(math.radians(turn)) * math.cos(math.radians(lift)),
                           -math.cos(math.radians(turn)) * math.cos(math.radians(lift)), math.sin(math.radians(lift))))
            eye.location = middle + away * distance
            eye.rotation_euler = (-away).to_track_quat('-Z', 'Y').to_euler()
            lamp.rotation_euler = (-(away + Vector((.25, 0, .35))).normalized()).to_track_quat('-Z', 'Y').to_euler()
            file = folder / (uuid.uuid4().hex + '.png')
            r.filepath = str(file)
            bpy.ops.render.render(write_still=True)
            img = bpy.data.images.load(str(file), check_existing=False)
            try:
                if tuple(img.size) != (wide, tall):
                    img.scale(wide, tall)  # Whatever the render settings did, every tile has the same size.
                pixels = _float_pixels(wide * tall)
                img.pixels.foreach_get(pixels)
            finally:
                bpy.data.images.remove(img)
            tiles.append(pixels)
            files.append(file)
    finally:
        (r.filepath, r.resolution_x, r.resolution_y, r.resolution_percentage, r.image_settings.file_format, r.engine,
         scene.camera, r.film_transparent, r.use_border, r.use_crop_to_border, r.pixel_aspect_x, r.pixel_aspect_y) = old
        if samples is not None:
            scene.eevee.taa_render_samples = samples
        bpy.data.objects.remove(eye)
        bpy.data.objects.remove(lamp)
        bpy.data.cameras.remove(lens)
        bpy.data.lights.remove(lamp_data)
        for file in files:
            file.unlink(missing_ok=True)
    sheet = _contact_sheet(tiles, wide, tall)
    path = folder / (uuid.uuid4().hex + '.png')
    picture = bpy.data.images.new('BlendRelay look', wide * 3, tall * 2, alpha=False)
    try:
        picture.pixels.foreach_set(sheet)
        final = around_sheet_size(max_dimension)
        if tuple(picture.size) != final:
            picture.scale(*final)  # Within the size asked for, however small.
        picture.filepath_raw = str(path)
        picture.file_format = 'PNG'
        picture.save()
    finally:
        bpy.data.images.remove(picture)
    mime_type = 'image/png'
    if path.stat().st_size > TRANSPORT_BUDGET:
        jpg_path = path.with_suffix('.jpg')
        _shrink_to_jpeg(path, jpg_path, 1400, 85)
        if jpg_path.is_file():
            path.unlink(missing_ok=True)
            path, mime_type = jpg_path, 'image/jpeg'
    return dict(image_path=str(path), mime_type=mime_type, bytes=path.stat().st_size, path=str(path), view='around',
                views=list(AROUND), layout='two rows of three, in this order from the top left',
                brightness=_mean_brightness(sheet))


def screenshot(root, context=None, max_dimension=512, view='viewport', only=None):
    """An image of the scene: the 3D viewport as it is shown; with view='camera' a quick render
    through the scene camera, which is what the final picture will look like; with view='around'
    six views around the subject in one image. `only` names the objects to show alone."""
    if view not in ('viewport', 'camera', 'around'):
        raise ValueError("view must be 'viewport', 'camera' or 'around'")
    if only is not None and (not isinstance(only, (list, tuple)) or not all(isinstance(name, str) for name in only)):
        raise ValueError('only must be a list of object names')
    with _Only(only):
        if view == 'around':
            return _around(root, max_dimension, list(only or ()))
        return _screenshot(root, context, max_dimension, view)


def _viewport_area(context):
    """The 3D Viewport to capture, with its window and main region."""
    area = (getattr(context, 'area', None)
            if context and getattr(context, 'area', None) and context.area.type == 'VIEW_3D'
            else None)
    if area is None:
        area = next((a for w in bpy.context.window_manager.windows
                     for a in w.screen.areas if a.type == 'VIEW_3D'), None)
    if area is None:
        raise RuntimeError("Open a 3D Viewport for a screenshot, or use view='camera'")
    window = (getattr(context, 'window', None)
              if context and getattr(context, 'window', None)
              and area in list(context.window.screen.areas) else None)
    if window is None:
        window = next(w for w in bpy.context.window_manager.windows if area in list(w.screen.areas))
    region = (getattr(context, 'region', None)
              if context and getattr(context, 'region', None)
              and context.region.type == 'WINDOW' else None)
    if region is None:
        region = next(r for r in area.regions if r.type == 'WINDOW')
    return area, window, region


def _screenshot(root, context, max_dimension, view):
    if view == 'camera' and bpy.context.scene.camera is None:
        raise RuntimeError('The scene has no camera; add one or capture the viewport')
    area = window = region = None
    if view == 'viewport':
        # A camera preview is a render and needs no editor; only the viewport capture does.
        area, window, region = _viewport_area(context)
    scene = bpy.context.scene
    r = scene.render
    views = viewport_state()
    old = (r.filepath, r.resolution_x, r.resolution_y,
           r.resolution_percentage, r.image_settings.file_format)
    path = _capture_dir(root) / (uuid.uuid4().hex + '.png')
    try:
        max_dim = max(128, min(1920, int(max_dimension)))
        if view == 'camera':
            rw, rh = max(1, old[1]), max(1, old[2])
        else:
            rw, rh = max(1, region.width), max(1, region.height)
        if rw >= rh:
            r.resolution_x = max_dim
            r.resolution_y = max(1, round(max_dim * rh / rw))
        else:
            r.resolution_y = max_dim
            r.resolution_x = max(1, round(max_dim * rw / rh))
        r.resolution_percentage = 100
        r.filepath = str(path)
        r.image_settings.file_format = 'PNG'
        if view == 'camera':
            # A preview, not the final render: few samples, restored afterwards.
            quick = [(owner, name, getattr(owner, name)) for owner, name, _ in
                     ((getattr(scene, 'eevee', None), 'taa_render_samples', 16), (getattr(scene, 'cycles', None), 'samples', 24))
                     if owner is not None and hasattr(owner, name)]
            try:
                for owner, name, value in quick:
                    setattr(owner, name, min(value, 16 if name == 'taa_render_samples' else 24))
                bpy.ops.render.render(write_still=True)
            finally:
                for owner, name, value in quick:
                    setattr(owner, name, value)
        else:
            with bpy.context.temp_override(window=window, area=area, region=region):
                bpy.ops.render.opengl(write_still=True, view_context=True)
            draw_sketch_on_image(path, sketch.strokes(scene))
        mime_type = 'image/png'
        seen = dict(view=view, brightness=_brightness(path))
        if view == 'viewport':
            seen['shading'] = getattr(getattr(area.spaces.active, 'shading', None), 'type', '')
        if seen['brightness'] is not None and seen['brightness'] < .02:
            seen['warning'] = ('This image is almost black, and it is what the scene shows, not a stale capture. Look for a missing or weak '
                               'light, a volume on the world (it renders black; put mist in a box, as br.daylight(haze=...) does), '
                               'or a camera inside an object.')

        # Keep images within the model's useful vision budget. The image is
        # returned by path: the MCP gateway reads it from disk, so large
        # captures never pass through the 1 MiB runtime control channel.
        if path.stat().st_size > TRANSPORT_BUDGET:
            jpg_path = path.with_suffix('.jpg')
            _shrink_to_jpeg(path, jpg_path, 720, 85)
            if jpg_path.is_file() and jpg_path.stat().st_size > TRANSPORT_BUDGET:
                _shrink_to_jpeg(jpg_path, jpg_path, 540, 70)
            if jpg_path.is_file():
                path.unlink(missing_ok=True)
                path, mime_type = jpg_path, 'image/jpeg'

        return dict(image_path=str(path), mime_type=mime_type, bytes=path.stat().st_size,
                    path=str(path), sketch_overlay=bool(sketch.strokes(scene)), **seen)
    finally:
        (r.filepath, r.resolution_x, r.resolution_y,
         r.resolution_percentage, r.image_settings.file_format) = old
        restore_viewport_state(views)


# ── Dispatcher ────────────────────────────────────────────────────────────────

def run(root, job):
    action = job['action']
    args = job.get('arguments', {})
    if action == 'asset_import':
        from .asset_import import import_cached
        return import_cached(root, **args)
    if action == 'inspect':
        return inspect_scene(**args)
    if action == 'inspect_data':
        return inspect_blender_data(**args)
    if action == 'get_scene_info':
        return get_scene_info()
    if action == 'get_object_info':
        return get_object_info(**args)
    if action == 'execute':
        return execute(root, **args)
    if action == 'execute_code':
        return execute_code(**args)
    if action == 'build_batch':
        return build_batch(**args)
    if action == 'versions':
        return versions(root)
    if action == 'checkpoint':
        return checkpoint(root, **args)
    if action == 'restore':
        return restore(root, **args)
    if action == 'screenshot':
        return screenshot(root, **args)
    if action == 'capture_focused_view':
        from . import focused_view
        return focused_view.capture(workspace_root(root), **args)
    if action == 'clear_data':
        return clear_stored_data(root, **args)
    if action in ('mesh_edit', 'validate_selection'):
        from . import mesh_tools
        return mesh_tools.edit(**args) if action == 'mesh_edit' else mesh_tools.validate(**args)
    raise ValueError('Unknown Blender action: ' + action)


def clear_stored_data(root, include_assets=False):
    """Clear data belonging to the current scene while preserving other scene workspaces."""
    base = Path(root).resolve()
    current = workspace_root(base)
    identity = workspace_id()
    if current.is_dir():
        shutil.rmtree(current, ignore_errors=True)
    current.mkdir(parents=True, exist_ok=True)
    (current / 'workspace.json').write_text(json.dumps({
        'workspace_id': identity, 'scene_name': bpy.context.scene.name,
        'blend_file': bpy.data.filepath or None}, indent=2), encoding='utf-8')
    if include_assets:
        assets = base / 'assets'
        if assets.is_dir(): shutil.rmtree(assets, ignore_errors=True)
        assets.mkdir(parents=True, exist_ok=True)
    return {'cleared': True, 'root': str(current), 'workspace_id': identity}
