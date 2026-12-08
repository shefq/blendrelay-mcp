# SPDX-License-Identifier: GPL-3.0-or-later
"""Reading what an agent prints while it works.

Each agent CLI streams its run as lines of JSON in its own format. A `Reader` turns
those lines into the same few events for all of them, so the chat and the console can
show what the agent says and does as it happens. Nothing here imports Blender.

Events are dicts with a `kind`:
  print       console output: `text`, and `end` when the line is not finished
  text        something the agent said. Whether it was a note along the way or the
              answer is decided by what follows it, so the chat works that out
  tool        a tool call started: `text` is the tool's name, `label` what the agent
              said it is for (may be empty), `ref` identifies the call
  tool_label  the label of a call that was announced before its arguments were known
  tool_error  the call `ref` failed (`text` and `label` describe it when it is new)
  thinking    the agent is reasoning before its next step and sends nothing to show:
              `text` is how many tokens of it so far when the agent says, 'on' when it
              does not, and empty when the thinking is over
  error       the run reported a problem
  usage       tokens or cost of the run
"""
import json
import re

# Names people recognise for the tools agents use most. Anything else is derived from
# the tool's own name: `capture_focused_view` reads "Capture focused view".
TITLES = {
    'execute_blender_python': 'Run Python in Blender',
    'build_scene_batch': 'Build scene',
    'blendrelay_blender_job': 'Check on a job',
    'blendrelay_blender_sessions': 'Find Blender',
    'blendrelay_get_capabilities': 'Read capabilities',
    'blendrelay_read_artifact': 'Read a result file',
    'blendrelay_register_source': 'Register a source',
    'execute': 'Run code',
    'shell': 'Shell command',
    'run_command': 'Shell command',
    'command_execution': 'Shell command',
    'Bash': 'Shell command',
    'PowerShell': 'Shell command',
    'ToolSearch': 'Find tools',
    'search': 'Find tools',
    'call_mcp_tool': 'MCP tool',
}
NOISE = ('ERROR: logging before', 'Fetching available')  # Start-up chatter of a CLI runner.


def tool_title(name):
    """A tool's name as people read it: `mcp__blendrelay__inspect_scene` is "Inspect scene"."""
    name = str(name or '').strip()
    short = name.split('__')[-1] if name.startswith('mcp__') else name
    short = short.split('.')[-1]
    if short in TITLES:
        return TITLES[short]
    words = re.sub(r'(?<=[a-z0-9])(?=[A-Z])', ' ', short).replace('_', ' ').replace('-', ' ').split()
    if not words:
        return 'Tool'
    return ' '.join([words[0][:1].upper() + words[0][1:].lower(), *(word.lower() for word in words[1:])])


def tool_params(params):
    """Tool arguments for the console, each value shortened."""
    if not isinstance(params, dict):
        return str(params)[:80]
    parts = []
    for key, value in params.items():
        text = repr(value)
        parts.append(f"{key}={text[:57] + '...' if len(text) > 60 else text}")
    return ', '.join(parts)


def _label(arguments):
    """What the agent said a tool call is for; BlendRelay's edit tools take it as `label`."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return ''
    value = arguments.get('label') if isinstance(arguments, dict) else ''
    return ' '.join(value.split())[:120] if isinstance(value, str) else ''


def _event(kind, text='', **more):
    return dict(kind=kind, text=str(text if text is not None else ''), **more)


def _say(text, end='\n'):
    return _event('print', text, end=end)


class Reader:
    """Follows one agent run, line by line."""

    def __init__(self, agent):
        self.agent = agent
        self.answer = ''       # The newest thing the agent said; after the run, its answer.
        self._plain = []       # Output that is not JSON, kept as the answer of last resort.
        self._tools = set()    # Calls already announced, by ref.
        self._blocks = {}      # Claude: the kind of each content block that is open.
        self._step = None      # Antigravity: the step whose text is being collected.
        self._step_text = []
        self._midline = False  # The console is in the middle of a streamed line.

    def final(self):
        """The agent's answer, for when it did not write one to its output file."""
        return (self.answer or ''.join(self._plain)).strip()

    def read(self, line):
        """The events one line of agent output stands for."""
        clean = line.strip()
        if not clean:
            return []
        handler = {'Codex': self._codex, 'OpenCode': self._opencode,
                   'Antigravity': self._antigravity, 'Claude': self._claude}.get(self.agent)
        if handler and clean.startswith('{'):
            try:
                data = json.loads(clean)
            except ValueError:
                data = None
            if isinstance(data, dict):
                try:
                    return self._closed(handler(data))
                except (AttributeError, KeyError, TypeError, ValueError):
                    return self._closed([_say(f'[{self.agent}] {clean[:300]}')])
        if clean.startswith(NOISE):
            return []
        if self.agent not in ('Antigravity', 'Claude'):
            self._plain.append(line)
        return self._closed([_say(f'[{self.agent}] {clean}')])

    # ── Shared ────────────────────────────────────────────────────────────

    def _closed(self, events):
        """Keep streamed console text on lines of its own.

        Text that arrives in pieces is printed without a line end. Whatever is printed
        next first ends that line; an empty print means only that.
        """
        out = []
        for event in events:
            if event['kind'] == 'print':
                if event.get('end') == '':
                    if not event['text']:
                        continue
                    self._midline = True
                else:
                    if not event['text'] and not self._midline:
                        continue
                    if event['text'] and self._midline and not event['text'].startswith('\n'):
                        out.append(_say(''))
                    self._midline = False
            out.append(event)
        return out

    def _said(self, text):
        text = str(text or '').strip()
        if not text:
            return []
        self.answer = text
        return [_event('text', text)]

    def _tool(self, name, label='', ref=''):
        self._tools.add(ref)
        return _event('tool', name or 'tool', label=label, ref=ref)

    def _failed(self, name, label='', ref=''):
        return _event('tool_error', name or 'tool', label=label, ref=ref)

    # ── Codex ─────────────────────────────────────────────────────────────

    def _codex(self, event):
        kind, item = event.get('type'), event.get('item')
        item = item if isinstance(item, dict) else {}
        what = item.get('type')
        ref = str(item.get('id') or '')
        if kind == 'item.completed' and what == 'agent_message':
            message = item.get('text', '')
            return [_say(message), *self._said(message)]
        if what in ('mcp_tool_call', 'command_execution'):
            name = item.get('tool') if what == 'mcp_tool_call' else what
            label = _label(item.get('arguments'))
            failed = bool(item.get('error')) or item.get('status') == 'failed' or (
                what == 'command_execution' and item.get('exit_code') not in (None, 0))
            if kind == 'item.started':
                shown = f' · {label}' if label else ''
                return [_say(f'\n[Codex] Tool Call: {name}{shown}'), self._tool(name, label, ref)]
            if kind == 'item.completed':
                out = [] if ref in self._tools else [self._tool(name, label, ref)]
                if failed:
                    out += [_say(f'[Codex] Tool failed: {name}'), self._failed(name, label, ref)]
                return out
            return []
        if kind in ('error', 'turn.failed'):
            problem = str(event.get('message', event.get('error', event)))
            return [_say('[Codex] ' + problem), _event('error', problem)]
        return []

    # ── OpenCode ──────────────────────────────────────────────────────────

    def _opencode(self, data):
        kind = data.get('type')
        part = data.get('part') if isinstance(data.get('part'), dict) else {}
        if kind == 'text':
            # Each text part is a whole message; the newest one is the answer.
            text = part.get('text', '')
            return [_say(text), *self._said(text)] if text else []
        if kind == 'reasoning':
            text = ' '.join(str(part.get('text') or '').split())
            return [_say(f'[OpenCode] 💭 {text[:400]}')] if text else []
        if kind == 'tool_use':
            state = part.get('state') if isinstance(part.get('state'), dict) else {}
            status = state.get('status', '')
            if status not in ('completed', 'error'):
                return []
            tool = part.get('tool', 'tool')
            ref = str(part.get('id') or part.get('partID') or '')
            out = [_say(f"\n[OpenCode] Tool{' failed' if status == 'error' else ''}: {tool}"
                        f"({tool_params(state.get('input', {}))})")]
            # OpenCode can wrap MCP tools in one "execute" call; what it ran is listed inside.
            metadata = state.get('metadata') if isinstance(state.get('metadata'), dict) else {}
            inner = metadata.get('metadata') if isinstance(metadata.get('metadata'), dict) else {}
            calls = [call for call in inner.get('toolCalls') or () if isinstance(call, dict)]
            if not calls:
                calls = [dict(tool=tool, status=status, input=state.get('input'))]
            for index, call in enumerate(calls):
                name, label = call.get('tool', tool), _label(call.get('input'))
                make = self._failed if call.get('status') == 'error' else self._tool
                out.append(make(name, label, f'{ref}:{index}'))
            return out
        if kind == 'step_finish':
            if part.get('reason') != 'stop':
                return []
            tokens = part.get('tokens') if isinstance(part.get('tokens'), dict) else {}
            total = (tokens.get('input', 0) or 0) + (tokens.get('output', 0) or 0)
            cost = part.get('cost')
            cost_text = f' · ${cost:.4f}' if isinstance(cost, (int, float)) else ''
            return [_say(f'\n[OpenCode] Finished ({total:,} new tokens{cost_text})'),
                    _event('usage', f'{total:,} new tokens{cost_text}')]
        if kind == 'error':
            error = data.get('error', {})
            message = error.get('message') if isinstance(error, dict) else error
            return [_say(f'\n[OpenCode] ❌ {message}'), _event('error', message)]
        return []

    # ── Antigravity ───────────────────────────────────────────────────────

    def _step_done(self):
        """What the agent wrote in the step that just ended, as one message."""
        text, self._step_text, self._step = ''.join(self._step_text), [], None
        return self._said(text)

    def _antigravity(self, data):
        name = self.agent
        kind = data.get('event')
        if kind == 'init':
            return [_say(f"[{name}] 🚀 Session initialized · Model: {data.get('init', {}).get('model', '')}")]
        if kind == 'step_update':
            step = data.get('step_update', {})
            what, state, index = step.get('step_type'), step.get('state'), step.get('step_index')
            if what == 'tool':
                info = step.get('tool_info') if isinstance(step.get('tool_info'), dict) else {}
                params = info.get('parameters') if isinstance(info.get('parameters'), dict) else {}
                tool = step.get('tool_name', 'tool')
                label = ''
                if tool == 'call_mcp_tool':
                    # The real tool is named inside the call; so is what it is for.
                    tool = params.get('ToolName') or tool
                    label = _label(params.get('Arguments'))
                    params = params.get('Arguments') if isinstance(params.get('Arguments'), dict) else params
                ref = f'step:{index}'
                out = self._step_done()
                if state == 'ACTIVE':
                    return [*out, _say(f'\n[{name}] 🔧 Tool Call: {tool}({tool_params(params)})'),
                            self._tool(tool, label, ref)]
                if ref not in self._tools:
                    out.append(self._tool(tool, label, ref))
                took = step.get('duration_seconds', 0) or 0
                if state == 'ERROR':
                    return [*out, _say(f'[{name}] ✖ Tool {tool} failed ({took:.2f}s)'), self._failed(tool, label, ref)]
                if state == 'DONE':
                    result = info.get('output', '')
                    preview = f' -> {str(result)[:80]}...' if result else ''
                    return [*out, _say(f'[{name}] ✔ Tool {tool} completed ({took:.2f}s){preview}')]
                return out
            if what == 'agent_response':
                out = []
                if self._step is not None and index != self._step:
                    out += self._step_done()
                thought, delta = step.get('thought_delta', ''), step.get('text_delta', '')
                if thought:
                    out += [_say(f'[{name}] 💭 {thought}', end=''), _event('thinking', 'on')]
                if delta:
                    self._step = index
                    self._step_text.append(delta)
                    out.append(_say(delta, end=''))
                if state == 'DONE':
                    out += self._step_done()
                return out
            if what == 'error_message':
                problem = (step.get('error_message', '') or step.get('message', '') or str(step))[:300]
                return [_say(f'\n[{name}] ❌ Error: {problem}'), _event('error', problem)]
            return []
        if kind == 'result':
            result = data.get('result', {})
            out = self._step_done()
            # `response` repeats everything written during the run, notes included, as one
            # text. It is the answer only when nothing was streamed.
            response = str(result.get('response') or '').strip()
            if response and not self.answer:
                out += self._said(response)
            status = result.get('status', 'SUCCESS')
            took = result.get('duration_seconds', 0) or 0
            usage = result.get('usage') if isinstance(result.get('usage'), dict) else {}
            tokens = usage.get('total_tokens', 0) or 0
            problem = result.get('error', '') or result.get('error_message', '')
            if problem:
                out += [_say(f'\n[{name}] ❌ Task failed ({status} in {took:.1f}s): {str(problem)[:300]}'),
                        _event('error', f'Task failed: {str(problem)[:300]}')]
            else:
                token_text = f' · tokens: {tokens:,}' if tokens else ''
                out.append(_say(f'\n[{name}] ✨ Finished ({status} in {took:.1f}s{token_text})'))
            out.append(_event('usage', f'{tokens:,} tokens' if tokens else ''))
            return out
        return []

    # ── Claude ────────────────────────────────────────────────────────────

    def _claude(self, data):
        kind = data.get('type')
        if kind == 'system':
            if data.get('subtype') == 'init':
                return [_say(f"[Claude] Session initialized · Model: {data.get('model', '')}")]
            if data.get('subtype') == 'thinking_tokens':
                # The reasoning itself is not sent, only how much of it there is so far.
                tokens = data.get('estimated_tokens')
                return [_event('thinking', tokens if isinstance(tokens, int) and tokens > 0 else 'on')]
            return []
        if kind == 'stream_event':
            event = data.get('event', {})
            what, index = event.get('type'), event.get('index')
            if what == 'content_block_start':
                block = event.get('content_block', {})
                self._blocks[index] = block.get('type')
                if block.get('type') == 'tool_use':
                    name, ref = block.get('name', 'tool'), str(block.get('id') or '')
                    return [_say(f'\n[Claude] Tool Call: {name}'), self._tool(name, '', ref)]
                if block.get('type') == 'text':
                    return [_say('')]  # A note starts on a line of its own.
                if block.get('type') == 'thinking':
                    return [_event('thinking', 'on')]
            elif what == 'content_block_delta':
                delta = event.get('delta', {})
                if delta.get('type') == 'text_delta' and delta.get('text'):
                    return [_say(delta['text'], end='')]
            elif what == 'content_block_stop':
                ended = self._blocks.pop(index, None)
                if ended == 'text':
                    return [_say('')]
                if ended == 'thinking':
                    return [_event('thinking', '')]
            return []
        if kind == 'assistant':
            # A finished message: the whole text of a note, and the arguments of tool calls.
            message = data.get('message') if isinstance(data.get('message'), dict) else {}
            own = not data.get('parent_tool_use_id')  # Not a helper agent's chatter.
            out = []
            for block in message.get('content') or ():
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'text' and own:
                    out += self._said(block.get('text', ''))
                elif block.get('type') == 'tool_use':
                    name, ref, label = block.get('name', 'tool'), str(block.get('id') or ''), _label(block.get('input'))
                    if ref not in self._tools:
                        out += [_say(f'\n[Claude] Tool Call: {name}'), self._tool(name, label, ref)]
                    elif label:
                        out.append(_event('tool_label', name, label=label, ref=ref))
            return out
        if kind == 'user':
            message = data.get('message') if isinstance(data.get('message'), dict) else {}
            content = message.get('content')
            return [self._failed('tool', '', str(block.get('tool_use_id') or ''))
                    for block in (content if isinstance(content, list) else ())
                    if isinstance(block, dict) and block.get('type') == 'tool_result' and block.get('is_error')
                    and block.get('tool_use_id') in self._tools]
        if kind == 'result':
            cost = data.get('total_cost_usd')
            cost_text = f' · ${cost:.4f}' if isinstance(cost, (int, float)) else ''
            out = [_say(f"\n[Claude] Finished ({data.get('subtype', 'unknown')}{cost_text})")]
            if data.get('result'):
                out += self._said(data['result'])
            out.append(_event('usage', cost_text.strip(' ·')))
            return out
        return []
