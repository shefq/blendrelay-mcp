"""Real AI Editor generation runs, compared across versions of BlendRelay.

    python tools/benchmarks/generation_eval.py OUT_DIR NAME=SRC [NAME=SRC ...] [--only KEY,...] [--blender EXE]

Each NAME=SRC is a version to test: SRC is its src folder (for example a `git archive`
of the baseline commit, and this checkout's src). Every prompt runs once per version
in a disposable GUI Blender (window hidden) with its own runtime and data folder under
OUT_DIR, driven by tools/benchmarks/blender_generation_eval.py. The agent is the
installed Claude Code CLI with its default model; THIS SPENDS REAL MODEL USAGE.
Nothing touches the user's runtime, scenes or saved BlendRelay preferences.

Writes OUT_DIR/<name>/<key>/{result.json, result.blend, view-*.png, agent.json} and a
summary of all runs in OUT_DIR/summary.json and OUT_DIR/summary.md.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
PROMPTS = {
    'lamp': ('default', 'Create a studio product shot of a sculptural desk lamp. Give it a deep teal enamel\n'
                        'shade, brushed brass hinges, an ivory ceramic base and a warm diffuser. Stage it on a\n'
                        'charcoal plinth with soft lighting and a three-quarter camera. Keep the parts separately\n'
                        'editable in Blender.'),
    'chair': ('default', 'Create a wooden dining chair with four legs, a slatted backrest and a cushioned seat.'),
    'fox': ('default', 'Create a cute fox sitting on a mossy rock.'),
    'taller': ('chair', 'Make the selected chair 15% taller'),
}
TIMEOUT = 1200


def agent_report(root):
    """Tool calls, errors, turns, cost and model from the Claude Code stream-json logs of one run."""
    if __package__:
        from .session_usage import account_turn
    else:
        from session_usage import account_turn
    previous = {}
    runs = []
    for log in sorted(Path(root).glob('workspaces/*/agent_runs/*.log'), key=lambda p: p.stat().st_mtime):
        run = {'log': log.name, 'tools': {}, 'tool_errors': 0, 'error_samples': []}
        for line in log.read_text(encoding='utf-8', errors='replace').splitlines():
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            if data.get('type') == 'system' and data.get('subtype') == 'init':
                run['model'] = data.get('model')
            message = data.get('message') if isinstance(data.get('message'), dict) else {}
            for block in message.get('content') or ():
                if not isinstance(block, dict):
                    continue
                if data.get('type') == 'assistant' and block.get('type') == 'tool_use':
                    name = block.get('name', '?').replace('mcp__blendrelay__', '')
                    run['tools'][name] = run['tools'].get(name, 0) + 1
                if data.get('type') == 'user' and block.get('type') == 'tool_result' and block.get('is_error'):
                    run['tool_errors'] += 1
                    text = block.get('content')
                    text = text if isinstance(text, str) else json.dumps(text)[:300]
                    if len(run['error_samples']) < 5:
                        run['error_samples'].append(text[:300])
            if data.get('type') == 'result':
                usage = data.get('usage') or {}
                run.update(cost_usd=account_turn(data, previous).get('total_cost_usd'), duration_s=round((data.get('duration_ms') or 0) / 1000, 1),
                           turns=data.get('num_turns'), is_error=data.get('is_error'),
                           input_tokens=usage.get('input_tokens'), output_tokens=usage.get('output_tokens'),
                           cache_read_tokens=usage.get('cache_read_input_tokens'),
                           cache_write_tokens=usage.get('cache_creation_input_tokens'),
                           final=(data.get('result') or '')[:600])
        run['tool_calls'] = sum(run['tools'].values())
        runs.append(run)
    return runs


def run_one(name, src, key, out_dir, blender, python, claude):
    setup, prompt = PROMPTS[key]
    out = out_dir / name / key
    if out.exists():
        shutil.rmtree(out)
    root = out / 'data'
    root.mkdir(parents=True)
    env = dict(os.environ, PYTHONPATH=str(src), BLENDRELAY_DATA_DIR=str(root),
               BLENDRELAY_EVAL_SRC=str(src), BLENDRELAY_EVAL_PYTHON=python, BLENDRELAY_EVAL_ROOT=str(root),
               BLENDRELAY_EVAL_OUT=str(out), BLENDRELAY_EVAL_PROMPT=prompt, BLENDRELAY_EVAL_SETUP=setup,
               BLENDRELAY_EVAL_CLAUDE=claude, BLENDRELAY_EVAL_TIMEOUT=str(TIMEOUT))
    hidden = None
    if os.name == 'nt':
        hidden = subprocess.STARTUPINFO()
        hidden.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        hidden.wShowWindow = 0
    started = time.monotonic()
    with (out / 'runtime.log').open('w') as runtime_log, (out / 'blender.log').open('w', encoding='utf-8') as blender_log:
        runtime = subprocess.Popen([python, '-m', 'blendrelay_runtime.cli', '--data-dir', str(root), 'serve'],
                                   env=env, stdout=runtime_log, stderr=runtime_log, startupinfo=hidden)
        try:
            time.sleep(2)
            app = subprocess.Popen([blender, '--factory-startup', '--python', str(HERE / 'blender_generation_eval.py')],
                                   env=env, stdout=blender_log, stderr=blender_log, startupinfo=hidden)
            try:
                app.wait(timeout=TIMEOUT + 300)
            except subprocess.TimeoutExpired:
                app.kill()
        finally:
            runtime.terminate()
            try:
                runtime.wait(timeout=10)
            except subprocess.TimeoutExpired:
                runtime.kill()
    result_file = out / 'result.json'
    result = json.loads(result_file.read_text(encoding='utf-8')) if result_file.exists() else {'reason': 'no result.json'}
    agents = agent_report(root)
    (out / 'agent.json').write_text(json.dumps(agents, indent=1), encoding='utf-8')
    totals = result.get('after', {}).get('totals', {})
    summary = {'version': name, 'prompt': key, 'reason': result.get('reason'), 'wall_s': round(time.monotonic() - started, 1),
               'run_s': result.get('seconds'), 'agent_s': round(sum(a.get('duration_s') or 0 for a in agents), 1),
               'agent_runs': len(agents),
               'model': next((a.get('model') for a in agents if a.get('model')), None),
               'cost_usd': round(sum(a.get('cost_usd') or 0 for a in agents), 4),
               'turns': sum(a.get('turns') or 0 for a in agents),
               'tool_calls': sum(a['tool_calls'] for a in agents),
               'tool_errors': sum(a['tool_errors'] for a in agents),
               'tools': {t: sum(a['tools'].get(t, 0) for a in agents) for a in agents for t in a['tools']},
               'agent_error': any(a.get('is_error') for a in agents),
               'objects': totals.get('geometry_objects'), 'faces': totals.get('faces'),
               'materials': totals.get('materials'), 'lights': totals.get('lights'), 'cameras': totals.get('cameras'),
               'non_manifold_edges': totals.get('non_manifold_edges'), 'loose_vertices': totals.get('loose_vertices'),
               'zero_area_faces': totals.get('zero_area_faces'),
               'chair_before': result.get('chair_before'), 'chair_after': result.get('chair_after'),
               'errors': {k: result[k] for k in ('start_error', 'finish_error', 'stop_error') if k in result}}
    (out / 'summary.json').write_text(json.dumps(summary, indent=1), encoding='utf-8')
    print(json.dumps({k: summary[k] for k in ('version', 'prompt', 'reason', 'run_s', 'cost_usd', 'tool_calls', 'tool_errors')}), flush=True)
    return summary


def main():
    args = sys.argv[1:]
    only = None
    blender = r'C:\Program Files\Blender Foundation\Blender 5.2\blender.exe'
    if '--only' in args:
        i = args.index('--only'); only = args[i + 1].split(','); del args[i:i + 2]
    if '--blender' in args:
        i = args.index('--blender'); blender = args[i + 1]; del args[i:i + 2]
    out_dir = Path(args[0]).resolve()
    versions = [(spec.split('=', 1)[0], Path(spec.split('=', 1)[1]).resolve()) for spec in args[1:]]
    claude = shutil.which('claude') or 'claude'
    python = sys.executable
    for key in PROMPTS:
        if only and key not in only:
            continue
        for name, src in versions:  # Versions alternate per prompt, so time-of-day effects hit both alike.
            run_one(name, src, key, out_dir, blender, python, claude)
    summarize(out_dir)


def summarize(out_dir):
    """summary.json and summary.md from every run folder under out_dir (runs may come from several calls)."""
    summaries = []
    for path in sorted(out_dir.glob('*/*/summary.json')):
        summary = json.loads(path.read_text(encoding='utf-8'))
        agents = json.loads((path.parent / 'agent.json').read_text(encoding='utf-8'))
        summary.setdefault('agent_s', round(sum(a.get('duration_s') or 0 for a in agents), 1))
        summaries.append(summary)
    order = list(PROMPTS)
    summaries.sort(key=lambda s: (order.index(s['prompt']) if s['prompt'] in order else 99, s['version']))
    (out_dir / 'summary.json').write_text(json.dumps(summaries, indent=1), encoding='utf-8')
    columns = ('prompt', 'version', 'reason', 'run_s', 'agent_s', 'agent_runs', 'cost_usd', 'turns', 'tool_calls',
               'tool_errors', 'objects', 'faces', 'materials', 'non_manifold_edges', 'zero_area_faces')
    lines = ['| ' + ' | '.join(columns) + ' |', '|' + '---|' * len(columns)]
    lines += ['| ' + ' | '.join(str(s.get(c)) for c in columns) + ' |' for s in summaries]
    (out_dir / 'summary.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
