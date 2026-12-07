# SPDX-License-Identifier: GPL-3.0-or-later
"""Pictures in the BlendRelay chat: attached images and the viewport captures an agent looked at.

Files are read on a timer, never while drawing, through a temporary image datablock that
is removed again, so nothing is added to the user's .blend file. Each picture is kept as
its own GPU texture, at most MAX_SIDE pixels on its longest side.
"""
from pathlib import Path
import time
import bpy
import gpu
from gpu_extras.batch import batch_for_shader
from .viewport_hud import _make_rounded_fan

MAX_SIDE = 1024
KEEP = 36          # Pictures kept in memory; the least recently drawn go first.
_entries = {}      # path -> dict(state, size, full, buffer, texture, used)
_queue = []


def _entry(path):
    path = str(path)
    entry = _entries.get(path)
    if entry is None:
        entry = _entries[path] = dict(state='wait', size=None, full=None, buffer=None, texture=None, used=0.0)
        _queue.append(path)
    entry['used'] = time.monotonic()
    return entry


def aspect(path, default=16 / 9):
    """Width over height, or `default` until the file has been read."""
    size = _entry(path)['size']
    return size[0] / size[1] if size else default


def full_size(path):
    """The file's own pixel size, or None while unknown."""
    return _entry(path)['full']


def pending():
    return bool(_queue)


def _display(buffer, count):
    """Scene-linear float pixels (EXR, HDR) as display values."""
    try:
        import numpy
        pixels = numpy.frombuffer(buffer, dtype=numpy.float32, count=count).reshape(-1, 4).copy()
        pixels[:, :3] = numpy.clip(pixels[:, :3], 0.0, 1.0) ** (1 / 2.2)
        return gpu.types.Buffer('FLOAT', count, pixels.reshape(-1))
    except Exception:  # No NumPy, or an incomplete copy from another add-on: shown as stored.
        return buffer


def _read(path):
    if not Path(path).is_file():
        raise OSError('missing file')
    image = bpy.data.images.load(path, check_existing=False)
    try:
        width, height = image.size
        if width < 1 or height < 1:
            raise ValueError('unreadable image')
        full = (width, height)
        factor = MAX_SIDE / max(width, height)
        if factor < 1:
            image.scale(max(1, round(width * factor)), max(1, round(height * factor)))
            width, height = image.size
        count = width * height * 4
        buffer = gpu.types.Buffer('FLOAT', count)
        image.pixels.foreach_get(buffer)
        if image.is_float:
            buffer = _display(buffer, count)
        return (width, height), full, buffer
    finally:
        bpy.data.images.remove(image)


def load_pending(count=2):
    """Read up to `count` waiting files. Call from a timer, not from a draw callback."""
    done = 0
    while _queue and done < count:
        path = _queue.pop(0)
        entry = _entries.get(path)
        if entry is None or entry['state'] != 'wait':
            continue
        done += 1
        try:
            entry['size'], entry['full'], entry['buffer'] = _read(path)
            entry['state'] = 'loaded'
        except (OSError, RuntimeError, ValueError, TypeError, MemoryError):
            entry['state'] = 'failed'
    _trim()
    return done


def _trim():
    held = [(entry['used'], path) for path, entry in _entries.items() if entry['state'] in ('loaded', 'ready')]
    if len(held) <= KEEP:
        return
    now = time.monotonic()
    for used, path in sorted(held)[:len(held) - KEEP]:
        if now - used > 2.0:  # Not on screen; it is read again if it scrolls back into view.
            del _entries[path]


def _texture(entry):
    if entry['texture'] is None and entry['state'] == 'loaded':
        try:
            entry['texture'] = gpu.types.GPUTexture(entry['size'], format='RGBA8', data=entry['buffer'])
            entry['state'] = 'ready'
        except (RuntimeError, ValueError, TypeError, SystemError):
            entry['state'] = 'failed'
        entry['buffer'] = None
    return entry['texture']


def draw(path, x, y, w, h, radius=0.0, cover=False):
    """Draw the picture into a rounded rectangle. Returns 'ready', 'wait' or 'failed'.

    The picture is stretched to the rectangle; with `cover` it keeps its shape and the
    overflow is cropped evenly. Must be called while drawing (a GPU context is needed).
    """
    entry = _entry(path)
    texture = _texture(entry)
    if texture is None:
        return 'failed' if entry['state'] == 'failed' else 'wait'
    u0, v0, u1, v1 = 0.0, 0.0, 1.0, 1.0
    if cover and w > 0 and h > 0:
        box, picture = w / h, entry['size'][0] / entry['size'][1]
        if picture > box:
            cut = (1 - box / picture) / 2
            u0, u1 = cut, 1 - cut
        else:
            cut = (1 - picture / box) / 2
            v0, v1 = cut, 1 - cut
    verts = _make_rounded_fan(x, y, w, h, radius, 6)
    coords = [(u0 + (vx - x) / w * (u1 - u0), v0 + (vy - y) / h * (v1 - v0)) for vx, vy in verts]
    shader = gpu.shader.from_builtin('IMAGE')
    gpu.state.blend_set('ALPHA')
    shader.bind()
    shader.uniform_sampler('image', texture)
    batch_for_shader(shader, 'TRI_FAN', {'pos': verts, 'texCoord': coords}).draw(shader)
    gpu.state.blend_set('NONE')
    return 'ready'


def clear():
    _entries.clear()
    _queue.clear()
