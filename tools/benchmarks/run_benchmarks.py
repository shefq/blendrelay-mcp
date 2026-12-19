"""Run every AI-generation benchmark and write the results under .test-output/bench/LABEL/.

    python tools/benchmarks/run_benchmarks.py LABEL [--blender PATH ...]

Each Blender benchmark runs in a fresh `--background --factory-startup` process with a
private BLENDRELAY_DATA_DIR inside the output folder. Defaults to the Windows install
paths of Blender 4.5 and 5.2; missing executables are reported, not hidden.
"""
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BLENDERS = [Path(r'C:\Program Files\Blender Foundation\Blender 4.5\blender.exe'),
                    Path(r'C:\Program Files\Blender Foundation\Blender 5.2\blender.exe')]


def run(args, env, marker):
    started = time.monotonic()
    process = subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True, encoding='utf-8', errors='replace')
    output = process.stdout + process.stderr
    ok = process.returncode == 0 and marker in output
    return ok, round(time.monotonic() - started, 1), output


def main():
    label = sys.argv[1] if len(sys.argv) > 1 else 'latest'
    blenders = [Path(p) for p in sys.argv[sys.argv.index('--blender') + 1:]] if '--blender' in sys.argv else DEFAULT_BLENDERS
    out = ROOT / '.test-output' / 'bench' / label
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, BLENDRELAY_DATA_DIR=str(out / 'runtime-env'), PYTHONPATH=str(ROOT / 'src'))
    commit = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(['git', 'status', '--porcelain', '--untracked-files=no'], cwd=ROOT,
                                capture_output=True, text=True).stdout.strip())
    sys.path.insert(0, str(ROOT / 'src'))
    from blendrelay_mcp import server
    tools_list = json.dumps(server.handle({'method': 'tools/list'}, None), ensure_ascii=True)
    execute_description = server.TOOLS['execute_blender_python']['description']
    summary = dict(label=label, commit=commit, tracked_changes=dirty, os=platform.platform(),
                   python=sys.version.split()[0], tools_list_bytes=len(tools_list.encode('utf-8')),
                   execute_tool_description_bytes=len(execute_description.encode('utf-8')), runs=[])
    ok, seconds, output = run([sys.executable, 'tools/benchmarks/bench_runtime.py', str(out / 'runtime.json'), str(out / 'runtime-work')],
                              env, 'BENCH_RUNTIME_PASSED')
    summary['runs'].append(dict(name='runtime', ok=ok, seconds=seconds))
    (out / 'runtime.log').write_text(output, encoding='utf-8')
    for blender in blenders:
        if not blender.is_file():
            summary['runs'].append(dict(name=f'blender {blender}', ok=False, missing=True))
            continue
        version = blender.parent.name.replace('Blender ', '')
        for name, marker, extra in (('prompts', 'BENCH_PROMPTS_PASSED', [str(out / f'prompt-data-{version}')]),
                                    ('extrude', 'BENCH_EXTRUDE_PASSED', [])):
            target = out / f'{name}-{version}.json'
            ok, seconds, output = run([str(blender), '--background', '--factory-startup', '--python-exit-code', '1',
                                       '--python', f'tools/benchmarks/blender_bench_{name}.py', '--', str(target), *extra],
                                      env, marker)
            (out / f'{name}-{version}.log').write_text(output, encoding='utf-8')
            summary['runs'].append(dict(name=f'{name} {version}', ok=ok, seconds=seconds))
            print(f'[bench] {name} {version}: {"ok" if ok else "FAILED"} ({seconds}s)', flush=True)
    (out / 'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    print(json.dumps(summary, indent=2))
    return 0 if all(run.get('ok') for run in summary['runs']) else 1


if __name__ == '__main__':
    sys.exit(main())
