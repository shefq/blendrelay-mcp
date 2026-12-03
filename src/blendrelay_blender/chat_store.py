# SPDX-License-Identifier: GPL-3.0-or-later
"""Chats kept on disk: one file per chat in a scene's BlendRelay data folder.

`index.json` beside them names the chat that is open and lists the others for the
History menu, so the menu never has to read every chat. Nothing here imports Blender.
"""
import json
from pathlib import Path
import re
import time
import uuid

KEEP = 50          # Chats kept per scene; the oldest are deleted beyond this.
TITLE_LENGTH = 60


def new_id():
    return uuid.uuid4().hex


def _valid(chat_id):
    return isinstance(chat_id, str) and re.fullmatch(r'[0-9a-f]{32}', chat_id) is not None


def _read(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def _write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)


def _plain(value):
    """Only what JSON can hold; anything else an item carries is working data."""
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple)):
        return [_plain(entry) for entry in value]
    if isinstance(value, dict):
        return {str(key): _plain(entry) for key, entry in value.items()}
    return str(value)


def clean(items):
    """Conversation items without the drawing caches (keys that start with an underscore)."""
    return [{key: _plain(value) for key, value in item.items() if not str(key).startswith('_')}
            for item in items if isinstance(item, dict) and isinstance(item.get('kind'), str)]


def title_of(items):
    """A chat is named after its first message."""
    for item in items:
        if item.get('kind') == 'user' and str(item.get('text', '')).strip():
            text = ' '.join(str(item['text']).split())
            return text if len(text) <= TITLE_LENGTH else text[:TITLE_LENGTH - 1].rstrip() + '…'
    return 'Untitled chat'


def index(folder):
    value = _read(Path(folder) / 'index.json')
    if not isinstance(value, dict):
        value = {}
    chats = value.get('chats')
    return dict(current=value.get('current') if _valid(value.get('current')) else '',
                chats={key: entry for key, entry in chats.items() if _valid(key) and isinstance(entry, dict)}
                if isinstance(chats, dict) else {})


def set_current(folder, chat_id):
    """Remember which chat is open; '' means a new, still empty one."""
    value = index(folder)
    value['current'] = chat_id if _valid(chat_id) else ''
    _write(Path(folder) / 'index.json', value)


def save(folder, chat_id, items, created=None, sessions=None, checkpoint='', now=None):
    """Write one chat and make it the open one. An empty chat is not kept."""
    if not _valid(chat_id):
        raise ValueError('Invalid chat id')
    folder = Path(folder)
    items = clean(items)
    if not items:
        set_current(folder, '')
        return None
    now = time.time() if now is None else now
    entry = dict(title=title_of(items), updated=now, created=created or now,
                 turns=sum(1 for item in items if item['kind'] == 'user'))
    _write(folder / (chat_id + '.json'), dict(id=chat_id, items=items, sessions=_plain(sessions or {}),
                                              checkpoint=str(checkpoint or ''), **entry))
    value = index(folder)
    value['chats'][chat_id] = entry
    value['current'] = chat_id
    for stale in sorted(value['chats'], key=lambda key: value['chats'][key].get('updated', 0), reverse=True)[KEEP:]:
        del value['chats'][stale]
        try:
            (folder / (stale + '.json')).unlink()
        except OSError:
            pass
    _write(folder / 'index.json', value)
    return entry


def load(folder, chat_id):
    """One saved chat, or None. An unfinished last turn is reported in `interrupted`."""
    if not _valid(chat_id):
        return None
    value = _read(Path(folder) / (chat_id + '.json'))
    if not isinstance(value, dict) or not isinstance(value.get('items'), list):
        return None
    items = clean(value['items'])
    last_user = max((position for position, item in enumerate(items) if item['kind'] == 'user'), default=-1)
    last_footer = max((position for position, item in enumerate(items) if item['kind'] == 'footer'), default=-1)
    sessions = value.get('sessions')
    return dict(id=chat_id, items=items, created=value.get('created') or 0.0,
                sessions=sessions if isinstance(sessions, dict) else {},
                checkpoint=str(value.get('checkpoint') or ''), interrupted=last_user > last_footer)


def current(folder):
    return load(folder, index(folder)['current'])


def listing(folder):
    """Saved chats, newest first: id, title, updated, turns."""
    chats = index(folder)['chats']
    return [dict(id=key, title=str(entry.get('title') or 'Untitled chat'), updated=entry.get('updated') or 0.0,
                 turns=entry.get('turns') or 0)
            for key, entry in sorted(chats.items(), key=lambda pair: pair[1].get('updated') or 0, reverse=True)]


def delete(folder, chat_id):
    if not _valid(chat_id):
        return False
    folder = Path(folder)
    value = index(folder)
    found = value['chats'].pop(chat_id, None) is not None
    if value['current'] == chat_id:
        value['current'] = ''
    _write(folder / 'index.json', value)
    try:
        (folder / (chat_id + '.json')).unlink()
    except OSError:
        pass
    return found


def files(folder, chat_id, data_root=None):
    """What a chat keeps on disk, as {path: bytes}.

    That is the chat itself, the scene checkpoints saved before and after its runs, and
    its pictures that live in BlendRelay's data folder (captures and pasted images; a
    reference image attached from somewhere else is the user's own file and not counted).
    """
    folder = Path(folder)
    found = {}

    def add(path):
        try:
            if path.is_file():
                found[str(path)] = path.stat().st_size
        except OSError:
            pass

    if not _valid(chat_id):
        return found
    add(folder / (chat_id + '.json'))
    value = _read(folder / (chat_id + '.json'))
    if not isinstance(value, dict) or not isinstance(value.get('items'), list):
        return found
    try:
        data = Path(data_root).resolve() if data_root else folder.resolve().parents[2]
    except (IndexError, OSError):
        data = folder.parent
    versions = folder.parent / 'scene_versions'
    for item in [*clean(value['items']), dict(kind='turn', checkpoint=value.get('checkpoint'))]:
        for key in ('checkpoint', 'saved'):
            if _valid(item.get(key)):
                add(versions / (item[key] + '.blend'))
        for picture in [*(item.get('images') or []), *(item.get('paths') or [])]:
            try:
                path = Path(str(picture)).resolve()
            except (OSError, ValueError):
                continue
            if data in path.parents:
                add(path)
    return found


def size_text(count):
    """A file size as people read it: 640 KB, 14.2 MB, 1.25 GB."""
    count = max(0, int(count))
    if count < 1024 * 1024:
        return f'{max(1, round(count / 1024))} KB' if count else '0 KB'
    if count < 1024 ** 3:
        return f'{count / 1024 ** 2:.1f} MB'
    return f'{count / 1024 ** 3:.2f} GB'


def when(stamp, now=None):
    """A short, human date for the History menu."""
    now = time.time() if now is None else now
    then, today = time.localtime(stamp), time.localtime(now)
    if (then.tm_year, then.tm_yday) == (today.tm_year, today.tm_yday):
        return time.strftime('%H:%M', then)
    yesterday = time.localtime(now - 86400)
    if (then.tm_year, then.tm_yday) == (yesterday.tm_year, yesterday.tm_yday):
        return 'Yesterday'
    return time.strftime('%d %b', then) if then.tm_year == today.tm_year else time.strftime('%d %b %Y', then)
