from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

from blendrelay_blender import agent_process


# A parent that starts a child, like npm's opencode.cmd starting opencode.exe. The child
# touches a heartbeat file until it is stopped.
PARENT = textwrap.dedent('''
    import subprocess, sys, time
    child = subprocess.Popen([sys.executable, '-c', """
    import os, sys, time
    from pathlib import Path
    beat = Path(sys.argv[1])
    temp = beat.with_suffix('.tmp')
    while True:
        try:
            temp.write_text(str(time.time()))
            os.replace(temp, beat)  # Atomic, so a reader never sees an empty file.
        except OSError:
            pass  # Windows refuses the replace while the test reads the file.
        time.sleep(0.05)
    """, sys.argv[1]])
    print('started', flush=True)
    child.wait()
''')


def wait_for(condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


class StopTreeTests(unittest.TestCase):
    def test_stop_tree_also_stops_the_child_of_the_started_process(self):
        with tempfile.TemporaryDirectory() as directory:
            beat = Path(directory) / 'beat.txt'
            process = subprocess.Popen(
                [sys.executable, '-c', PARENT, str(beat)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                **agent_process.popen_options(),
            )
            try:
                self.assertEqual(process.stdout.readline().strip(), 'started')
                self.assertTrue(wait_for(beat.exists), 'child never started')

                agent_process.stop_tree(process, grace=2.0)

                self.assertTrue(wait_for(lambda: process.poll() is not None), 'parent still running')
                time.sleep(0.3)  # Let a write in flight finish.
                last = beat.read_text()
                time.sleep(0.5)
                self.assertEqual(beat.read_text(), last, 'child kept running after stop_tree')
            finally:
                if process.poll() is None:
                    process.kill()
                process.stdout.close()

    def test_stop_tree_ignores_a_finished_process(self):
        process = subprocess.Popen([sys.executable, '-c', 'pass'], **agent_process.popen_options())
        process.wait()
        agent_process.stop_tree(process)  # Must not raise.
        agent_process.stop_tree(None)


class CommandTests(unittest.TestCase):
    def test_windows_tree_kill_includes_children_and_forces(self):
        self.assertEqual(agent_process.windows_tree_kill_command(42), ['taskkill', '/PID', '42', '/T', '/F'])

    def test_opencode_interrupt_uses_the_session_interrupt_route(self):
        self.assertEqual(
            agent_process.opencode_interrupt_command('opencode', 'ses_1'),
            ['opencode', 'api', 'POST', '/api/session/ses_1/interrupt'],
        )

    def test_posix_agents_get_their_own_process_group(self):
        options = agent_process.popen_options()
        if sys.platform == 'win32':
            self.assertIn('creationflags', options)
        else:
            self.assertTrue(options.get('start_new_session'))


class CancelTests(unittest.TestCase):
    def finished_process(self):
        process = mock.Mock()
        process.poll.return_value = 0
        return process

    def test_opencode_session_is_interrupted_before_the_process_is_stopped(self):
        calls = []
        process = self.finished_process()
        with mock.patch.object(agent_process, 'interrupt_opencode', side_effect=lambda *a: calls.append(('interrupt', a))), \
             mock.patch.object(agent_process, 'stop_tree', side_effect=lambda p, g: calls.append(('stop', p))):
            agent_process.cancel(process, backend='OPENCODE', session_id='ses_1', executable='oc', wait=True)
        self.assertEqual(calls, [('interrupt', ('oc', 'ses_1')), ('stop', process)])

    def test_other_agents_only_stop_the_process_tree(self):
        process = self.finished_process()
        with mock.patch.object(agent_process, 'interrupt_opencode') as interrupt, \
             mock.patch.object(agent_process, 'stop_tree') as stop:
            agent_process.cancel(process, backend='CODEX', session_id='thread-1', executable='codex', wait=True)
        interrupt.assert_not_called()
        stop.assert_called_once()

    def test_opencode_without_a_session_yet_still_stops_the_process(self):
        process = self.finished_process()
        with mock.patch.object(agent_process, 'interrupt_opencode') as interrupt, \
             mock.patch.object(agent_process, 'stop_tree') as stop:
            agent_process.cancel(process, backend='OPENCODE', session_id='', executable='oc', wait=True)
        interrupt.assert_not_called()
        stop.assert_called_once()


class NpmShimTests(unittest.TestCase):
    def test_npm_shim_resolves_to_the_real_binary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shim = root / 'opencode.cmd'
            shim.write_text('@echo off\n')
            binary = root / 'node_modules' / '@opencode' / 'cli' / 'bin' / (
                'opencode.exe' if sys.platform == 'win32' else 'opencode')
            binary.parent.mkdir(parents=True)
            binary.write_text('')
            self.assertEqual(agent_process.resolve_npm_shim(shim), binary)

    def test_other_paths_are_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            shim = Path(directory) / 'opencode.cmd'  # No binary next to it.
            self.assertEqual(agent_process.resolve_npm_shim(shim), shim)
            exe = Path(directory) / 'opencode.exe'
            self.assertEqual(agent_process.resolve_npm_shim(exe), exe)
            self.assertEqual(agent_process.resolve_npm_shim(Path(directory) / 'codex.cmd'), Path(directory) / 'codex.cmd')


if __name__ == '__main__':
    unittest.main()
