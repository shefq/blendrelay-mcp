import json
import unittest

from blendrelay_blender import agent_stream
from blendrelay_blender.agent_stream import Reader, tool_title
from blendrelay_blender.workflow import TASK_RULES, instructions


def run(agent, *events):
    """Feed events (dicts or raw lines) to a new reader; return it and what it reported."""
    reader, out = Reader(agent), []
    for event in events:
        out += reader.read(event if isinstance(event, str) else json.dumps(event) + '\n')
    return reader, out


def shown(events):
    """The events meant for the chat, as (kind, text, label)."""
    return [(event['kind'], event['text'], event.get('label', '')) for event in events if event['kind'] != 'print']


def console(events):
    return ''.join(event['text'] + event.get('end', '\n') for event in events if event['kind'] == 'print')


class ToolTitleTests(unittest.TestCase):
    def test_tool_names_read_as_words(self):
        self.assertEqual(tool_title('mcp__blendrelay__inspect_scene'), 'Inspect scene')
        self.assertEqual(tool_title('blendrelay.capture_focused_view'), 'Capture focused view')
        self.assertEqual(tool_title('mcp__blendrelay__execute_blender_python'), 'Run Python in Blender')
        self.assertEqual(tool_title('get_scene_info'), 'Get scene info')
        self.assertEqual(tool_title('ToolSearch'), 'Find tools')
        self.assertEqual(tool_title('WebFetch'), 'Web fetch')
        self.assertEqual(tool_title(''), 'Tool')


class CodexTests(unittest.TestCase):
    def test_notes_tools_and_the_answer(self):
        call = dict(id='item_1', type='mcp_tool_call', server='blendrelay', tool='execute_blender_python',
                    arguments={'label': 'Build the  masonry envelope', 'code': 'import bpy'}, status='in_progress')
        reader, out = run(
            'Codex',
            {'type': 'thread.started', 'thread_id': 't'},
            {'type': 'item.completed', 'item': {'id': 'item_0', 'type': 'agent_message', 'text': 'I will check the scene.'}},
            {'type': 'item.started', 'item': call},
            {'type': 'item.completed', 'item': dict(call, status='completed')},
            {'type': 'item.completed', 'item': {'id': 'item_2', 'type': 'agent_message', 'text': 'The walls are built.'}},
        )
        self.assertEqual(shown(out), [('text', 'I will check the scene.', ''),
                                      ('tool', 'execute_blender_python', 'Build the masonry envelope'),
                                      ('text', 'The walls are built.', '')])
        self.assertEqual(reader.final(), 'The walls are built.')
        self.assertIn('[Codex] Tool Call: execute_blender_python · Build the masonry envelope', console(out))

    def test_a_failed_call_is_marked_on_the_same_call(self):
        call = dict(id='item_4', type='mcp_tool_call', tool='mesh_edit', arguments={}, status='in_progress')
        _, out = run('Codex', {'type': 'item.started', 'item': call},
                     {'type': 'item.completed', 'item': dict(call, status='failed', error={'message': 'no mesh'})})
        self.assertEqual([(event['kind'], event['ref']) for event in out if event['kind'] != 'print'],
                         [('tool', 'item_4'), ('tool_error', 'item_4')])

    def test_plain_output_is_the_answer_of_last_resort(self):
        reader, out = run('Codex', 'Not inside a trusted directory.\n', '\n')
        self.assertEqual(reader.final(), 'Not inside a trusted directory.')
        self.assertEqual(console(out), '[Codex] Not inside a trusted directory.\n')
        _, out = run('Codex', {'type': 'turn.failed', 'error': {'message': 'quota'}})
        self.assertEqual(shown(out)[0][0], 'error')


class ClaudeTests(unittest.TestCase):
    def stream(self, **event):
        return {'type': 'stream_event', 'event': event}

    def test_a_note_reaches_the_chat_and_the_result_is_the_answer(self):
        tool = {'type': 'tool_use', 'id': 'toolu_1', 'name': 'mcp__blendrelay__execute_blender_python'}
        reader, out = run(
            'Claude',
            {'type': 'system', 'subtype': 'init', 'model': 'claude'},
            self.stream(type='content_block_start', index=0, content_block={'type': 'text', 'text': ''}),
            self.stream(type='content_block_delta', index=0, delta={'type': 'text_delta', 'text': 'Adding '}),
            self.stream(type='content_block_delta', index=0, delta={'type': 'text_delta', 'text': 'lights.'}),
            self.stream(type='content_block_stop', index=0),
            {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'Adding lights.'}]}},
            self.stream(type='content_block_start', index=1, content_block=dict(tool, input={})),
            {'type': 'assistant', 'message': {'content': [dict(tool, input={'label': 'Build softbox lighting', 'code': 'x'})]}},
            {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': 'ok'}]}},
            {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'The studio is lit.'}]}},
            {'type': 'result', 'subtype': 'success', 'result': 'The studio is lit.', 'total_cost_usd': 0.3519},
        )
        self.assertEqual(shown(out), [
            ('text', 'Adding lights.', ''),
            ('tool', 'mcp__blendrelay__execute_blender_python', ''),
            ('tool_label', 'mcp__blendrelay__execute_blender_python', 'Build softbox lighting'),
            ('text', 'The studio is lit.', ''),
            ('text', 'The studio is lit.', ''),     # The chat shows an answer it already has once.
            ('usage', '$0.3519', ''),
        ])
        self.assertEqual(reader.final(), 'The studio is lit.')
        # The streamed note has a line to itself; the tool call does not run into it.
        self.assertIn('Adding lights.\n\n[Claude] Tool Call: mcp__blendrelay__execute_blender_python\n', console(out))

    def test_long_reasoning_is_reported_while_it_lasts(self):
        _, out = run(
            'Claude',
            self.stream(type='content_block_start', index=0, content_block={'type': 'thinking', 'thinking': ''}),
            self.stream(type='content_block_delta', index=0, delta={'type': 'thinking_delta', 'thinking': '', 'estimated_tokens': 100}),
            {'type': 'system', 'subtype': 'thinking_tokens', 'estimated_tokens': 10600, 'estimated_tokens_delta': 100},
            {'type': 'system', 'subtype': 'status'},
            self.stream(type='content_block_stop', index=0),
        )
        self.assertEqual([(event['kind'], event['text']) for event in out], [('thinking', 'on'), ('thinking', '10600'), ('thinking', '')])
        _, out = run('Antigravity', {'event': 'step_update', 'step_update': {
            'step_index': 1, 'state': 'ACTIVE', 'step_type': 'agent_response', 'thought_delta': 'Planning the room'}})
        self.assertEqual(shown(out), [('thinking', 'on', '')])

    def test_without_partial_messages_tools_are_still_shown_with_their_label(self):
        _, out = run('Claude', {'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'id': 'toolu_9', 'name': 'mcp__blendrelay__capture_viewport', 'input': {}},
            {'type': 'tool_use', 'id': 'toolu_10', 'name': 'mcp__blendrelay__create_scene_checkpoint',
             'input': {'label': 'Before the roof'}}]}})
        self.assertEqual(shown(out), [('tool', 'mcp__blendrelay__capture_viewport', ''),
                                      ('tool', 'mcp__blendrelay__create_scene_checkpoint', 'Before the roof')])

    def test_a_failed_result_marks_its_call_and_helper_chatter_is_left_out(self):
        _, out = run(
            'Claude',
            {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 'toolu_2', 'name': 'Read', 'input': {}}]}},
            {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'toolu_2', 'is_error': True}]}},
            {'type': 'assistant', 'parent_tool_use_id': 'toolu_7',
             'message': {'content': [{'type': 'text', 'text': 'helper agent talking'}]}},
            {'type': 'user', 'message': {'content': 'a plain reminder'}},
        )
        self.assertEqual([(event['kind'], event['ref']) for event in out if event['kind'] != 'print'],
                         [('tool', 'toolu_2'), ('tool_error', 'toolu_2')])


class AntigravityTests(unittest.TestCase):
    def step(self, **step):
        return {'event': 'step_update', 'step_update': step}

    def test_each_step_of_text_is_its_own_message(self):
        call = {'name': 'call_mcp_tool', 'parameters': {'ServerName': 'blendrelay', 'ToolName': 'execute_blender_python',
                                                       'Arguments': {'label': 'Model the bottle', 'code': 'x'}}}
        reader, out = run(
            'Antigravity',
            {'event': 'init', 'init': {'model': 'gemini'}},
            self.step(step_index=1, state='ACTIVE', step_type='agent_response', text_delta='I will model '),
            self.step(step_index=1, state='ACTIVE', step_type='agent_response', text_delta='the bottle.'),
            self.step(step_index=1, state='DONE', step_type='agent_response'),
            self.step(step_index=2, state='ACTIVE', step_type='tool', tool_name='call_mcp_tool', tool_info=call),
            self.step(step_index=2, state='DONE', step_type='tool', tool_name='call_mcp_tool', tool_info=call,
                      duration_seconds=1.5),
            self.step(step_index=3, state='ACTIVE', step_type='agent_response', text_delta='The bottle is done.'),
            # As the real CLI does: the response repeats the notes and the answer as one text.
            {'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'I will model the bottle.\nThe bottle is done.\n',
                                           'duration_seconds': 9, 'usage': {'total_tokens': 1234}}},
        )
        self.assertEqual(shown(out), [('text', 'I will model the bottle.', ''),
                                      ('tool', 'execute_blender_python', 'Model the bottle'),
                                      ('text', 'The bottle is done.', ''),
                                      ('usage', '1,234 tokens', '')])
        self.assertEqual(reader.final(), 'The bottle is done.')
        self.assertIn('I will model the bottle.\n[Antigravity] 🔧 Tool Call: execute_blender_python(', console(out))

    def test_the_result_carries_the_answer_when_no_text_was_streamed(self):
        reader, out = run('Antigravity', {'event': 'result', 'result': {'status': 'ERROR', 'response': 'Half built.',
                                                                         'error': 'UNAVAILABLE (code 503)'}})
        self.assertEqual([event[:2] for event in shown(out)[:2]],
                         [('text', 'Half built.'), ('error', 'Task failed: UNAVAILABLE (code 503)')])
        self.assertEqual(reader.final(), 'Half built.')

    def test_a_failed_tool_step_is_reported(self):
        info = {'name': 'run_command', 'parameters': {'CommandLine': 'dir'}}
        _, out = run('Antigravity',
                     self.step(step_index=4, state='ACTIVE', step_type='tool', tool_name='run_command', tool_info=info),
                     self.step(step_index=4, state='ERROR', step_type='tool', tool_name='run_command', tool_info=info))
        self.assertEqual([(event['kind'], event['ref']) for event in out if event['kind'] != 'print'],
                         [('tool', 'step:4'), ('tool_error', 'step:4')])


class OpenCodeTests(unittest.TestCase):
    def tool(self, name, status='completed', calls=None, **given):
        state = {'status': status, 'input': given}
        if calls is not None:
            state['metadata'] = {'metadata': {'toolCalls': calls}}
        return {'type': 'tool_use', 'part': {'id': 'call-' + name, 'tool': name, 'state': state}}

    def test_wrapped_calls_are_shown_as_the_tools_they_ran(self):
        reader, out = run(
            'OpenCode',
            {'type': 'text', 'part': {'type': 'text', 'text': 'I will inspect the scene.'}},
            self.tool('execute', code='return await tools.blendrelay.x()', calls=[
                {'tool': 'blendrelay.inspect_scene', 'status': 'completed', 'input': {'limit': 5}},
                {'tool': 'blendrelay.execute_blender_python', 'status': 'error', 'input': {'label': 'Check mesh datablocks'}}]),
            self.tool('shell', command='dir'),
            self.tool('grep', status='error', pattern='x'),
            self.tool('glob', status='running'),
            {'type': 'reasoning', 'part': {'type': 'reasoning', 'text': 'thinking it over'}},
            {'type': 'text', 'part': {'type': 'text', 'text': 'Done.'}},
            {'type': 'step_finish', 'part': {'reason': 'tool-calls', 'tokens': {'input': 5, 'output': 1}}},
            {'type': 'step_finish', 'part': {'reason': 'stop', 'cost': 0, 'tokens': {'input': 900, 'output': 100}}},
        )
        self.assertEqual(shown(out), [('text', 'I will inspect the scene.', ''),
                                      ('tool', 'blendrelay.inspect_scene', ''),
                                      ('tool_error', 'blendrelay.execute_blender_python', 'Check mesh datablocks'),
                                      ('tool', 'shell', ''),
                                      ('tool_error', 'grep', ''),
                                      ('text', 'Done.', ''),
                                      ('usage', '1,000 new tokens · $0.0000', '')])
        self.assertEqual(reader.final(), 'Done.')
        self.assertIn('[OpenCode] 💭 thinking it over', console(out))   # Shown in the console only.


class ReaderTests(unittest.TestCase):
    def test_damaged_and_unknown_lines_never_stop_a_run(self):
        for agent in ('Codex', 'Claude', 'Antigravity', 'OpenCode', 'Someone else'):
            reader, out = run(agent, '{"type": "item.started", "item": 5}\n', '{broken\n', '[1, 2]\n', '{"event": "step_update"}\n',
                              '{"type": "stream_event", "event": {"type": "content_block_start"}}\n',
                              '{"type": "tool_use", "part": []}\n', 'ERROR: logging before flag.Parse\n')
            self.assertNotIn('logging before', console(out))
            self.assertIsInstance(reader.final(), str)


class InstructionTests(unittest.TestCase):
    def test_every_task_asks_for_progress_notes_and_labels(self):
        for mode in TASK_RULES:
            text = instructions(mode, 'instance', None, True, False)
            self.assertIn('one short sentence', text)
            self.assertIn('`label`', text)
        self.assertIn('Do not spend a tool call reporting it', text)   # Notes are text, not tool calls.


if __name__ == '__main__':
    unittest.main()
