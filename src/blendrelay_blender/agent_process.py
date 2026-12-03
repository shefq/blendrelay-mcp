"""Start and stop agent CLI processes, including every process they start.

On Windows, CLIs installed with npm are `.cmd` shims, so the process BlendRelay
starts is `cmd.exe` and the agent is its child. Stopping only the direct child
leaves the agent running and still editing the scene, so Cancel stops the whole
process tree.
"""
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time


GRACE_SECONDS = 3.0


def popen_options():
    """Extra `subprocess.Popen` options that let `stop_tree` reach every child."""
    if sys.platform == 'win32':
        return {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)}
    # A process group of its own, so the agent and its children can be signalled together.
    return {'start_new_session': True}


def windows_tree_kill_command(pid):
    return ['taskkill', '/PID', str(int(pid)), '/T', '/F']


def stop_tree(process, grace=GRACE_SECONDS):
    """Stop `process` and all of its descendants. Returns once they are gone or `grace` has passed."""
    if process is None or process.poll() is not None:
        return
    if sys.platform == 'win32':
        try:
            subprocess.run(
                windows_tree_kill_command(process.pid),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=max(grace, 5.0),
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
        except (OSError, subprocess.SubprocessError):
            pass
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        return
    try:
        group = os.getpgid(process.pid)
    except OSError:
        group = None
    if group is None or group == os.getpgid(0):
        # Not in a group of its own (started without popen_options); never signal Blender's own group.
        process.terminate()
        try:
            process.wait(grace)
        except subprocess.TimeoutExpired:
            process.kill()
        return
    try:
        os.killpg(group, signal.SIGTERM)
    except OSError:
        return
    try:
        process.wait(grace)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(group, signal.SIGKILL)
    except OSError:
        pass


def opencode_interrupt_command(executable, session_id):
    """Ask the OpenCode service to stop a session.

    `opencode run` is only a client; the model loop and the MCP tools run in the
    OpenCode background service, so ending the client process is not enough.
    """
    return [str(executable), 'api', 'POST', f'/api/session/{session_id}/interrupt']


def interrupt_opencode(executable, session_id, timeout=10.0):
    if not executable or not session_id:
        return False
    try:
        result = subprocess.run(
            opencode_interrupt_command(executable, session_id),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def cancel(process, backend='', session_id='', executable='', grace=GRACE_SECONDS, wait=False):
    """Stop an agent run: interrupt its OpenCode session first when there is one, then the process tree.

    Runs on a background thread unless `wait` is true, so Blender's UI does not freeze.
    """
    def work():
        if str(backend).upper() == 'OPENCODE' and session_id:
            interrupt_opencode(executable, session_id)
            # The client notices the interrupted session and exits by itself.
            deadline = time.monotonic() + grace
            while process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
        stop_tree(process, grace)

    if wait:
        work()
        return None
    thread = threading.Thread(target=work, name='blendrelay-cancel-agent', daemon=True)
    thread.start()
    return thread


def resolve_npm_shim(path):
    """Return the real OpenCode binary behind npm's `opencode.cmd` shim, or `path` unchanged.

    Starting the binary directly avoids an extra `cmd.exe` between Blender and the agent.
    """
    path = Path(path)
    if path.suffix.lower() not in ('.cmd', '.ps1', '') or path.stem.lower() != 'opencode':
        return path
    binary = path.parent / 'node_modules' / '@opencode' / 'cli' / 'bin' / (
        'opencode.exe' if sys.platform == 'win32' else 'opencode')
    return binary if binary.is_file() else path
