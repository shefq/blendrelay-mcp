# SPDX-License-Identifier: GPL-3.0-or-later
"""What the chosen agent needs before a first message can run.

The chat's welcome screen shows these as a short checklist with a fix beside each
item that is not ready. Every check reads a file or looks on PATH, so the list is
cheap to refresh; registering BlendRelay with an agent runs that agent's own
command in a background thread. Nothing here imports Blender.
"""
import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time

try:
    import tomllib
except ImportError:  # Python before 3.11
    tomllib = None

from . import agent_permissions

REFRESH_SECONDS = 3.0
INSTALL_GUIDES = {
    'CLAUDE': 'https://code.claude.com/docs/en/setup',
    'CODEX': 'https://github.com/openai/codex',
    'OPENCODE': 'https://opencode.ai',
    'ANTIGRAVITY': 'https://antigravity.google',
}
UV_GUIDE = 'https://docs.astral.sh/uv/getting-started/installation/'
# These agents read their MCP servers from their own configuration; the others get
# BlendRelay's server handed to them with every run.
REGISTERED_BY_USER = ('CODEX', 'OPENCODE')

_lock = threading.Lock()
_state = {'agent': '', 'configured': '', 'rows': [], 'checked': 0.0, 'job': None}


def find_executable(configured):
    """The program behind a configured path or command name, or '' when there is none."""
    value = str(configured or '').strip()
    if not value:
        return ''
    try:
        if Path(value).is_file():
            return value
    except OSError:
        return ''
    return shutil.which(value) or ''


def codex_config_path():
    return Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'config.toml'


def codex_mcp_is_registered(path=None):
    """True when Codex's configuration lists a server named blendrelay."""
    try:
        text = Path(path or codex_config_path()).read_text(encoding='utf-8')
    except (OSError, ValueError):
        return False
    if tomllib:
        try:
            servers = tomllib.loads(text).get('mcp_servers', {})
            return isinstance(servers, dict) and isinstance(servers.get('blendrelay'), dict)
        except (tomllib.TOMLDecodeError, AttributeError):
            pass  # A config Codex itself would reject: fall back to looking for the section.
    return bool(re.search(r'^\s*\[mcp_servers\.("?)blendrelay\1\]', text, re.MULTILINE))


def is_registered(agent):
    if agent == 'CODEX':
        return codex_mcp_is_registered()
    if agent == 'OPENCODE':
        return agent_permissions.opencode_mcp_is_registered()
    return True


def server_available():
    """True when the command that starts BlendRelay's MCP server can be run."""
    if shutil.which('blendrelay-mcp') or shutil.which('uvx'):
        return True
    try:
        return importlib.util.find_spec('blendrelay_mcp') is not None
    except (ImportError, ValueError):
        return False


def registration_commands(agent, executable):
    """The agent's own commands that register BlendRelay's server, in order."""
    server = agent_permissions.default_blendrelay_server()
    target = [server['command'], *server['args']]
    if agent == 'CODEX':
        return [[executable, 'mcp', 'add', 'blendrelay', '--', *target]]
    if agent == 'OPENCODE':
        return [[executable, 'mcp', 'add', 'blendrelay', '--global', '--', *target], [executable, 'reload']]
    return []


def command_text(agent, executable=''):
    """The registration command as a person would type it."""
    name = Path(executable).stem if executable else agent.lower()
    if agent == 'CODEX':
        return f'{name} mcp add blendrelay -- uvx blendrelay-mcp mcp'
    if agent == 'OPENCODE':
        return f'{name} mcp add blendrelay --global -- uvx blendrelay-mcp mcp'
    return ''


def build_rows(agent, name, configured, job=None, executable=None, server=None, registered=None):
    """The checklist for one agent. Each row: key, state (ok, fail or wait), label, detail, actions.

    `executable`, `server` and `registered` override what is found on this computer.
    """
    executable = find_executable(configured) if executable is None else executable
    server = server_available() if server is None else server
    rows = [dict(
        key='cli', state='ok' if executable else 'fail',
        label=f'{name} is installed' if executable else f'{name} was not found',
        detail=executable or f'Install {name} and sign in, or show BlendRelay where it is.',
        actions=[] if executable else [('locate', 'Locate…'), ('guide', 'Install guide')])]
    rows.append(dict(
        key='server', state='ok' if server else 'fail',
        label='BlendRelay server is available' if server else 'BlendRelay server command was not found',
        detail='' if server else 'Install uv, or run: pip install blendrelay-mcp',
        actions=[] if server else [('uv_guide', 'Install uv')]))
    if agent in REGISTERED_BY_USER:
        registered = is_registered(agent) if registered is None else registered
        command = command_text(agent, executable)
        running = bool(job and job.get('agent') == agent and job.get('state') == 'running')
        failed = job.get('message', '') if job and job.get('agent') == agent and job.get('state') == 'failed' else ''
        if registered:
            row = dict(state='ok', label=f'BlendRelay is registered with {name}', detail='', actions=[])
        elif running:
            row = dict(state='wait', label=f'Registering BlendRelay with {name}…', detail=command, actions=[])
        elif not (executable and server):
            row = dict(state='fail', label=f'BlendRelay is not registered with {name}',
                       detail='Fix the item above first.', actions=[])
        else:
            row = dict(state='fail', label=f'BlendRelay is not registered with {name}', detail=failed or command,
                       actions=[('register', 'Register'), ('copy', 'Copy command')])
        rows.append(dict(key='registered', **row))
    return rows


def due(agent, configured, now=None):
    """True when the cached checklist is for another agent or setting, or has gone stale."""
    now = time.time() if now is None else now
    with _lock:
        return (_state['agent'] != agent or _state['configured'] != str(configured)
                or now - _state['checked'] > REFRESH_SECONDS)


def refresh(agent, name, configured, fallback='', now=None):
    """Check again. `configured` is the user's setting; `fallback` is where the agent is usually found."""
    rows = build_rows(agent, name, configured or fallback, job=_state['job'])
    with _lock:
        _state.update(agent=agent, configured=str(configured), rows=rows,
                      checked=time.time() if now is None else now)
    return rows


def invalidate():
    with _lock:
        _state['checked'] = 0.0


def rows():
    with _lock:
        return list(_state['rows'])


def ready():
    """True when nothing is known to be missing (also before the first check)."""
    with _lock:
        return all(row['state'] == 'ok' for row in _state['rows'])


def executable():
    with _lock:
        return next((row['detail'] for row in _state['rows'] if row['key'] == 'cli' and row['state'] == 'ok'), '')


def _run(command):
    return subprocess.run(command, capture_output=True, text=True, encoding='utf-8', errors='replace',
                          timeout=90, stdin=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def register(agent, program, run=_run, background=True):
    """Register BlendRelay's server with the agent. Returns False when one is already running."""
    with _lock:
        if _state['job'] and _state['job'].get('state') == 'running':
            return False
        _state['job'] = dict(agent=agent, state='running', message='')
        _state['checked'] = 0.0

    def work():
        message = ''
        try:
            commands = registration_commands(agent, program)
            done = run(commands[0])
            if done.returncode:
                lines = [line.strip() for line in (done.stderr or done.stdout or '').splitlines() if line.strip()]
                message = (lines[-1] if lines else f'The command ended with code {done.returncode}')[:160]
            else:
                for extra in commands[1:]:
                    try:
                        run(extra)  # Reloading a service that is not running is not a failure.
                    except (OSError, subprocess.SubprocessError):
                        pass
        except (OSError, subprocess.SubprocessError, IndexError) as error:
            message = str(error)[:160] or 'The command could not be run'
        if not message and not is_registered(agent):
            message = 'The command ran, but BlendRelay is still not listed'
        with _lock:
            _state['job'] = dict(agent=agent, state='failed' if message else 'done', message=message)
            _state['checked'] = 0.0

    if background:
        threading.Thread(target=work, daemon=True).start()
    else:
        work()
    return True
