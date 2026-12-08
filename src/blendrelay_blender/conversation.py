"""Explicit conversation IDs, scoped to a BlendRelay workspace and agent backend."""
import json
from pathlib import Path


def load(path):
    try: return json.loads(Path(path).read_text(encoding='utf8'))
    except (OSError, ValueError): return {}


def save(path, backend, identifier):
    path=Path(path)
    value=load(path)
    value[backend]=identifier
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value),encoding='utf8')
    tmp.replace(path)


def replace(path, value):
    """Set every backend's conversation at once (an earlier chat was opened, or a new one started)."""
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps({str(key):item for key,item in dict(value or {}).items() if item}),encoding='utf8')
    tmp.replace(path)


def event_id(line):
    try: data=json.loads(line)
    except ValueError: return None
    return (data.get('thread_id') if data.get('type')=='thread.started' else
            data.get('session_id') or data.get('sessionId') or data.get('sessionID') or
            data.get('step_update',{}).get('conversation_id') or data.get('result',{}).get('conversation_id'))
