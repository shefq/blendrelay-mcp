import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from blendrelay_blender import setup_check


class SetupCheckTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix='blendrelay-setup-'))
        setup_check._state.update(agent='', configured='', rows=[], checked=0.0, job=None)

    def states(self, rows):
        return {row['key']: row['state'] for row in rows}

    def test_codex_registration_is_read_from_its_config(self):
        config = self.folder / 'config.toml'
        self.assertFalse(setup_check.codex_mcp_is_registered(config))
        config.write_text('[mcp_servers.blender]\ncommand = "x"\n', encoding='utf-8')
        self.assertFalse(setup_check.codex_mcp_is_registered(config))
        config.write_text('model = "x"\n\n[mcp_servers.blendrelay]\ncommand = "uvx"\nargs = ["blendrelay-mcp", "mcp"]\n',
                          encoding='utf-8')
        self.assertTrue(setup_check.codex_mcp_is_registered(config))
        config.write_text('this is = not [valid toml\n[mcp_servers.blendrelay]\n', encoding='utf-8')
        self.assertTrue(setup_check.codex_mcp_is_registered(config))

    def test_a_configured_program_is_found_by_path_or_by_name(self):
        program = self.folder / 'agent.exe'
        program.write_text('', encoding='utf-8')
        self.assertEqual(setup_check.find_executable(str(program)), str(program))
        self.assertEqual(setup_check.find_executable(str(self.folder / 'missing.exe')), '')
        self.assertEqual(setup_check.find_executable(''), '')

    def test_everything_ready_for_an_agent_that_needs_no_registration(self):
        rows = setup_check.build_rows('CLAUDE', 'Claude', 'claude', executable='C:/bin/claude.exe', server=True)
        self.assertEqual(self.states(rows), {'cli': 'ok', 'server': 'ok'})
        self.assertTrue(all(not row['actions'] for row in rows))

    def test_a_missing_program_offers_to_locate_it_and_blocks_registration(self):
        rows = setup_check.build_rows('CODEX', 'Codex', 'codex', executable='', server=True, registered=False)
        self.assertEqual(self.states(rows), {'cli': 'fail', 'server': 'ok', 'registered': 'fail'})
        self.assertEqual([action for action, _ in rows[0]['actions']], ['locate', 'guide'])
        self.assertEqual(rows[2]['actions'], [])

    def test_an_unregistered_agent_offers_to_register_and_shows_the_command(self):
        rows = setup_check.build_rows('OPENCODE', 'OpenCode', 'opencode', executable='/usr/bin/opencode',
                                      server=True, registered=False)
        self.assertEqual([action for action, _ in rows[2]['actions']], ['register', 'copy'])
        self.assertEqual(rows[2]['detail'], 'opencode mcp add blendrelay --global -- uvx blendrelay-mcp mcp')
        waiting = setup_check.build_rows('OPENCODE', 'OpenCode', 'opencode', executable='/usr/bin/opencode',
                                         server=True, registered=False, job=dict(agent='OPENCODE', state='running'))
        self.assertEqual(waiting[2]['state'], 'wait')
        failed = setup_check.build_rows('OPENCODE', 'OpenCode', 'opencode', executable='/usr/bin/opencode',
                                        server=True, registered=False,
                                        job=dict(agent='OPENCODE', state='failed', message='not signed in'))
        self.assertEqual(failed[2]['detail'], 'not signed in')

    def test_registering_runs_the_agents_own_command(self):
        ran = []

        def run(command):
            ran.append(command)
            return subprocess.CompletedProcess(command, 0, '', '')

        with mock.patch.object(setup_check, 'is_registered', return_value=True):
            self.assertTrue(setup_check.register('CODEX', 'codex', run=run, background=False))
        self.assertEqual(ran[0][:5], ['codex', 'mcp', 'add', 'blendrelay', '--'])
        self.assertEqual(ran[0][-1], 'mcp')
        self.assertEqual(setup_check._state['job']['state'], 'done')

    def test_a_failed_registration_keeps_the_reason(self):
        def run(command):
            return subprocess.CompletedProcess(command, 1, '', 'warning\nerror: not signed in\n')

        setup_check.register('CODEX', 'codex', run=run, background=False)
        self.assertEqual(setup_check._state['job'], dict(agent='CODEX', state='failed', message='error: not signed in'))

    def test_the_checklist_is_cached_until_the_agent_or_setting_changes(self):
        with mock.patch.object(setup_check, 'build_rows', return_value=[dict(key='cli', state='ok', detail='x')]):
            self.assertTrue(setup_check.due('CLAUDE', '', now=100.0))
            setup_check.refresh('CLAUDE', 'Claude', '', 'claude', now=100.0)
        self.assertFalse(setup_check.due('CLAUDE', '', now=101.0))
        self.assertTrue(setup_check.due('CLAUDE', '', now=100.0 + setup_check.REFRESH_SECONDS + 1))
        self.assertTrue(setup_check.due('CODEX', '', now=101.0))
        self.assertTrue(setup_check.due('CLAUDE', 'C:/other/claude.exe', now=101.0))
        self.assertTrue(setup_check.ready())
        self.assertEqual(setup_check.executable(), 'x')


if __name__ == '__main__':
    unittest.main()
