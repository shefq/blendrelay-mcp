import json
from pathlib import Path
import tempfile
import unittest

from blendrelay_blender.agent_permissions import (
    BLENDRELAY_MCP_RULE, agent_failure, antigravity_mcp_is_allowed, codex_automatic_review_args,
    ensure_antigravity_mcp_permission,
    ensure_antigravity_mcp_server,
    record_job_outcome,
)


def run_jobs(*jobs):
    """Replay (action, error) Blender jobs of one agent run; return the run's failure."""
    state = {}
    for index, (action, error) in enumerate(jobs):
        record_job_outcome(state, action, f'op-{index}', error)
    failure = agent_failure(0, blender_errors=state.get('agent_job_errors', ()), expected_edit=True,
                            successful_edits=state.get('agent_successful_edits', 0))
    return failure, state


class RecoveredJobErrorTests(unittest.TestCase):
    SYNTAX = "Traceback\nSyntaxError: 'return' outside function"

    def test_error_fixed_by_a_later_edit_is_recovered(self):
        failure, state = run_jobs(('inspect', None), ('execute', self.SYNTAX), ('execute', None))
        self.assertIsNone(failure)
        self.assertEqual(state['agent_recovered_errors'], 1)
        self.assertEqual(state['agent_successful_edits'], 1)

    def test_error_after_the_last_edit_still_fails(self):
        failure, state = run_jobs(('execute', None), ('build_batch', 'Traceback\nValueError: bad op'))
        self.assertEqual(failure, 'Blender build_batch failed: ValueError: bad op')
        self.assertNotIn('agent_recovered_errors', state)

    def test_inspection_after_an_error_is_not_a_recovery(self):
        failure, _ = run_jobs(('execute', self.SYNTAX), ('inspect', None), ('screenshot', None))
        self.assertIn('SyntaxError', failure)

    def test_only_errors_after_the_last_edit_are_reported(self):
        failure, state = run_jobs(('execute', self.SYNTAX), ('mesh_edit', None), ('execute', 'Traceback\nKeyError: x'))
        self.assertEqual(failure, 'Blender execute failed: KeyError: x')
        self.assertEqual(state['agent_recovered_errors'], 1)
        self.assertEqual(len(state['agent_job_errors']), 1)


class AgentPermissionTests(unittest.TestCase):
    def test_codex_automatic_review_has_no_conflicting_sandbox_flag(self):
        args=codex_automatic_review_args()
        self.assertIn('--approve-for-me',args)
        self.assertNotIn('--sandbox',args)

    def test_adds_only_blendrelay_rule_and_preserves_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'settings.json'
            path.write_text(json.dumps({'verbosity':'low','permissions':{'allow':['command(git)']}}))
            changed,_=ensure_antigravity_mcp_permission(path)
            result=json.loads(path.read_text())
            self.assertTrue(changed)
            self.assertEqual(result['verbosity'],'low')
            self.assertEqual(result['permissions']['allow'],['command(git)',BLENDRELAY_MCP_RULE])
            self.assertTrue(antigravity_mcp_is_allowed(path))
            self.assertFalse(ensure_antigravity_mcp_permission(path)[0])

    def test_conflicting_higher_priority_rule_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'settings.json'
            path.write_text(json.dumps({'permissions':{'ask':['mcp(*)']}}))
            with self.assertRaises(RuntimeError):ensure_antigravity_mcp_permission(path)

    def test_zero_exit_permission_denial_is_failure(self):
        text='a tool required the "mcp" permission that headless mode cannot prompt for, so it was auto-denied'
        self.assertIn('denied',agent_failure(0,log_text=text).lower())
        self.assertIsNone(agent_failure(0,log_text='completed normally'))

    def test_expected_edit_requires_a_completed_blender_edit(self):
        self.assertIn('without completing', agent_failure(0, expected_edit=True, successful_edits=0))

    def test_an_agent_that_refuses_to_start_says_why(self):
        refused = 'Not inside a trusted directory and --skip-git-repo-check was not specified.\n'
        self.assertEqual(agent_failure(1, log_text=refused, agent='Codex'),
                         'Codex could not start: Not inside a trusted directory and --skip-git-repo-check '
                         'was not specified.')
        self.assertEqual(agent_failure(1, log_text=''), 'Agent exited with code 1.')
        working = '{"type":"thread.started"}\n{"type":"item.completed"}\nerror: stream closed\n'
        self.assertEqual(agent_failure(2, log_text=working, agent='Codex'), 'Agent exited with code 2.')
        self.assertEqual(agent_failure(3, log_text='\n'.join(f'line {n}' for n in range(40))), 'Agent exited with code 3.')
        self.assertIsNone(agent_failure(0, expected_edit=True, successful_edits=1))

    def test_claude_error_result_is_failure_even_with_zero_exit(self):
        log='{"type":"result","subtype":"error_during_execution","session_id":"x"}'
        self.assertIn('Claude Code', agent_failure(0, log_text=log))

    def test_opencode_error_event_is_failure_even_with_zero_exit(self):
        log='{"type":"error","sessionID":"ses_1","error":{"type":"provider.no-route","message":"Model unavailable"}}'
        self.assertIn('OpenCode', agent_failure(0, log_text=log, agent='OpenCode'))

    def test_opencode_retry_is_not_a_failure(self):
        log='{"type":"retry","sessionID":"ses_1","error":{"type":"provider.rate-limit","message":"limit"}}\n{"type":"step_finish","part":{"reason":"stop"}}'
        self.assertIsNone(agent_failure(0, log_text=log, agent='OpenCode'))

    def test_codex_error_event_is_not_reported_as_opencode(self):
        log='{"type":"error","message":"boom","thread_id":"thread-1"}'
        self.assertNotIn('OpenCode', str(agent_failure(0, log_text=log, agent='Codex')))

    def test_blender_job_error_overrides_zero_exit(self):
        failure=agent_failure(0,blender_errors=[{'action':'execute','error':'Traceback\nTypeError: bad argument'}])
        self.assertIn('TypeError: bad argument',failure)

    def test_adds_antigravity_server_and_preserves_others(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'mcp_config.json'
            path.write_text(json.dumps({'mcpServers': {
                'other': {'command': 'other.exe', 'args': []},
            }}))
            changed, _ = ensure_antigravity_mcp_server(path)
            result = json.loads(path.read_text())['mcpServers']
            self.assertTrue(changed)
            self.assertTrue(result['blendrelay']['command'])
            self.assertTrue(result['blendrelay']['args'])
            self.assertIn('other', result)
            self.assertFalse(ensure_antigravity_mcp_server(path)[0])

    def test_rejects_invalid_antigravity_server_map(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'mcp_config.json'
            path.write_text(json.dumps({'mcpServers': []}))
            with self.assertRaises(RuntimeError):
                ensure_antigravity_mcp_server(path)


if __name__=='__main__':unittest.main()
