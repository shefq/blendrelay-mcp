"""Runtime queue benchmark: idle poll, submit, dispatch and status read against N old receipts.

    python tools/benchmarks/bench_runtime.py OUT.json [WORK_DIR]

Uses a private temporary runtime data folder (never the user's runtime), synthetic
completed receipts with 4 KiB results, and a read counter that records every file
read inside the job folder. Requests go through Service.dispatch, as the socket
server's do (lock, audit log), without a socket.
"""
import builtins
import json
import pathlib
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
from blendrelay_runtime.service import Service  # noqa: E402

SIZES = (0, 100, 500, 1000)
REPEATS = 30


class ReadCounter:
    """Counts reads of files inside `folder` through Path.read_text/read_bytes and open()."""

    def __init__(self, folder):
        self.folder = str(Path(folder).resolve()).lower()
        self.reads = 0

    def _inside(self, path):
        try:
            return str(Path(path).resolve()).lower().startswith(self.folder)
        except (OSError, TypeError, ValueError):
            return False

    def __enter__(self):
        counter = self
        self.read_text, self.read_bytes, self.open = pathlib.Path.read_text, pathlib.Path.read_bytes, builtins.open

        def read_text(path, *args, **kwargs):
            if counter._inside(path):
                counter.reads += 1
            return counter.read_text(path, *args, **kwargs)

        def read_bytes(path, *args, **kwargs):
            if counter._inside(path):
                counter.reads += 1
            return counter.read_bytes(path, *args, **kwargs)

        def opener(file, mode='r', *args, **kwargs):
            if 'r' in mode and '+' not in mode and not isinstance(file, int) and counter._inside(file):
                counter.reads += 1
            return counter.open(file, mode, *args, **kwargs)

        pathlib.Path.read_text, pathlib.Path.read_bytes, builtins.open = read_text, read_bytes, opener
        return self

    def __exit__(self, *_):
        pathlib.Path.read_text, pathlib.Path.read_bytes, builtins.open = self.read_text, self.read_bytes, self.open


def percentile(values, share):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(share * (len(ordered) - 1))))]


def stats(values):
    return dict(p50_ms=round(statistics.median(values), 3), p95_ms=round(percentile(values, .95), 3),
                max_ms=round(max(values), 3), samples=len(values))


def seed_receipts(folder, count, instance='old-instance'):
    folder.mkdir(parents=True, exist_ok=True)
    now = time.time()
    payload = 'x' * 4096
    for index in range(count):
        job = dict(operation_id=f'old-{index:05d}', instance_id=instance, action='execute', arguments={'code': 'pass'},
                   fingerprint='f' * 64, status='complete', created_at=now - 60, poll_count=0,
                   result={'output': payload}, error=None, workspace_id=None, agent_run_id=None)
        (folder / f'old-{index:05d}.json').write_text(json.dumps(job), encoding='utf-8')


def timed(service, method, params, counter):
    before = counter.reads
    started = time.perf_counter()
    result = service.dispatch(method, params)
    return (time.perf_counter() - started) * 1000, counter.reads - before, result


def measure(size, work):
    data = work / f'runtime-{size}'
    if data.exists():
        shutil.rmtree(data)
    seed_receipts(data / 'blender_jobs', size)
    # Read every new file once first: the first read of a just-written file on Windows
    # includes an on-access malware scan, which is not the runtime's own cost.
    for path in (data / 'blender_jobs').glob('*.json'):
        path.read_bytes()
    counter = ReadCounter(data / 'blender_jobs')
    with counter:
        started = time.perf_counter()
        service = Service(data)
        startup_ms = (time.perf_counter() - started) * 1000
        startup_reads = counter.reads
        poll = dict(instance_id='bench', scene_name='Scene', filepath='', job_ack_ids=True,
                    allow_python_execution=True)
        service.dispatch('blender.poll', poll)  # Registers the live session.
        idle, idle_reads = [], []
        for _ in range(REPEATS):
            ms, reads, result = timed(service, 'blender.poll', poll, counter)
            assert result['command'] is None
            idle.append(ms); idle_reads.append(reads)
        submit, submit_reads, dispatch, dispatch_reads, status, status_reads = [], [], [], [], [], []
        for index in range(REPEATS):
            ms, reads, job = timed(service, 'blender.submit',
                                   dict(operation_id=f'new-{index:03d}', action='inspect', arguments={'limit': index},
                                        instance_id='bench'), counter)
            assert job['status'] == 'queued', job
            submit.append(ms); submit_reads.append(reads)
            ms, reads, result = timed(service, 'blender.poll', poll, counter)
            assert result['command']['operation_id'] == f'new-{index:03d}', result
            dispatch.append(ms); dispatch_reads.append(reads)
            command = result['command']
            service.dispatch('blender.ack', dict(instance_id='bench', operation_id=command['operation_id'],
                                                 result={'ok': True}, ack_id=command.get('ack_id')))
            ms, reads, read = timed(service, 'blender.job', dict(operation_id=command['operation_id'], internal=True), counter)
            assert read['status'] == 'complete', read
            status.append(ms); status_reads.append(reads)
        cleanup_started = time.perf_counter()
        before = counter.reads
        if hasattr(service, '_cleanup_jobs'):
            service._cleanup_jobs()
        cleanup_ms = (time.perf_counter() - cleanup_started) * 1000
        cleanup_reads = counter.reads - before
    shutil.rmtree(data, ignore_errors=True)
    return dict(receipts=size, startup_ms=round(startup_ms, 3), startup_reads=startup_reads,
                idle_poll=dict(stats(idle), reads_max=max(idle_reads), reads_total=sum(idle_reads)),
                submit=dict(stats(submit), reads_max=max(submit_reads), reads_total=sum(submit_reads)),
                dispatch=dict(stats(dispatch), reads_max=max(dispatch_reads), reads_total=sum(dispatch_reads)),
                status_read=dict(stats(status), reads_max=max(status_reads), reads_total=sum(status_reads)),
                cleanup_ms=round(cleanup_ms, 3), cleanup_reads=cleanup_reads)


def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / '.test-output' / 'bench' / 'runtime.json'
    work = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(tempfile.mkdtemp(prefix='br-bench-', dir=ROOT / '.test-output'))
    work.mkdir(parents=True, exist_ok=True)
    rows = [measure(size, work) for size in SIZES]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(dict(python=sys.version.split()[0], rows=rows), indent=2), encoding='utf-8')
    for row in rows:
        print(f"[bench-runtime] {row['receipts']:>5} receipts  idle p50 {row['idle_poll']['p50_ms']:>8.2f} p95 {row['idle_poll']['p95_ms']:>8.2f} "
              f"reads/poll {row['idle_poll']['reads_max']:>5}  submit p95 {row['submit']['p95_ms']:>8.2f} reads {row['submit']['reads_max']:>5}  "
              f"dispatch p95 {row['dispatch']['p95_ms']:>8.2f}  startup {row['startup_ms']:>8.1f} ms", flush=True)
    print('BENCH_RUNTIME_PASSED', flush=True)


if __name__ == '__main__':
    main()
