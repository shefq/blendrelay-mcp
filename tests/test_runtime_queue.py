"""Runtime job queue: per-instance FIFO, no history scans, durable receipts and restart safety."""
import json
import pathlib
import tempfile
import time
import unittest
from unittest import mock

from blendrelay_runtime import bridge
from blendrelay_runtime.errors import BlendRelayError
from blendrelay_runtime.service import Service


class ReceiptReads:
    """Counts receipt reads (Path.read_text inside the job folder)."""

    def __init__(self, folder):
        self.folder, self.paths = pathlib.Path(folder).resolve(), []

    def __enter__(self):
        original = pathlib.Path.read_text
        counter = self

        def read_text(path, *args, **kwargs):
            if pathlib.Path(path).resolve().parent == counter.folder:
                counter.paths.append(pathlib.Path(path).name)
            return original(path, *args, **kwargs)

        self.patch = mock.patch.object(pathlib.Path, 'read_text', read_text)
        self.patch.start()
        return self

    def __exit__(self, *_):
        self.patch.stop()


def finished_receipts(folder, count, created_at=None, instance='old'):
    folder.mkdir(parents=True, exist_ok=True)
    created_at = time.time() - 60 if created_at is None else created_at
    for index in range(count):
        job = dict(operation_id=f'old-{index:04d}', instance_id=instance, action='execute', arguments={},
                   fingerprint='f', status='complete', created_at=created_at, result={'output': 'x' * 4096})
        (folder / f'old-{index:04d}.json').write_text(json.dumps(job), encoding='utf-8')


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.service = Service(self.tmp.name)
        for instance in ('a', 'b'):
            self.poll(instance)

    def tearDown(self):
        self.service.store.close()
        self.tmp.cleanup()

    def poll(self, instance, **extra):
        response = self.service.dispatch('blender.poll', {'instance_id': instance, 'allow_python_execution': True,
                                                          'job_ack_ids': True, **extra})
        return response['command']

    def submit(self, op, instance, action='inspect', **arguments):
        return self.service.dispatch('blender.submit', {'operation_id': op, 'action': action, 'instance_id': instance,
                                                        'arguments': arguments})

    def finish(self, command, **ack):
        return self.service.dispatch('blender.ack', {'instance_id': command['instance_id'], 'ack_id': command.get('ack_id'),
                                                     'operation_id': command['operation_id'], 'result': {'ok': 1}, **ack})

    def drain(self, instance):
        order = []
        while True:
            command = self.poll(instance)
            if not command:
                return order
            order.append(command['operation_id'])
            self.finish(command)

    def test_each_instance_keeps_its_own_fifo(self):
        for op, instance in (('a1', 'a'), ('b1', 'b'), ('a2', 'a'), ('b2', 'b'), ('a3', 'a')):
            self.submit(op, instance)
        self.assertEqual(self.drain('b'), ['b1', 'b2'])
        self.assertEqual(self.drain('a'), ['a1', 'a2', 'a3'])

    def test_status_reads_do_not_change_dispatch_order(self):
        self.submit('first', 'a')
        time.sleep(.01)
        self.submit('second', 'a')
        for _ in range(3):  # Each agent status read rewrites the receipt (its poll count).
            self.service.dispatch('blender.job', {'operation_id': 'first'})
            time.sleep(.01)
        self.assertEqual(self.drain('a'), ['first', 'second'])

    def test_an_old_queue_entry_never_takes_a_replacement_job(self):
        self.submit('shared', 'a')
        self.service.dispatch('blender.cancel', {'operation_id': 'shared'})
        replacement = self.submit('shared', 'b')  # Finished in another instance: the ID is free there.
        self.assertEqual((replacement['instance_id'], replacement['status']), ('b', 'queued'))
        self.assertIsNone(self.poll('a'), 'instance a dispatched instance b\'s job through its old entry')
        self.assertEqual(self.poll('b')['operation_id'], 'shared')

    def test_cancelled_job_is_never_dispatched(self):
        self.submit('keep', 'a')
        self.submit('drop', 'a')
        self.assertEqual(self.service.dispatch('blender.cancel', {'operation_id': 'drop'})['status'], 'cancelled')
        self.assertEqual(self.drain('a'), ['keep'])

    def test_stale_acknowledgement_is_ignored(self):
        self.submit('job', 'a')
        command = self.poll('a')
        stale = self.finish(dict(command, ack_id='ack-old'))
        self.assertTrue(stale['ignored'])
        self.assertEqual(self.service.dispatch('blender.job', {'operation_id': 'job'})['status'], 'running')
        self.assertEqual(self.finish(command)['status'], 'complete')
        self.assertFalse(self.service._busy('a'))

    def test_failed_writes_change_no_index(self):
        real = self.service._write_job
        with mock.patch.object(self.service, '_write_job', side_effect=OSError('disk full')):
            with self.assertRaises(Exception):
                self.submit('lost', 'a')
        self.assertIsNone(self.poll('a'))
        self.submit('kept', 'a')
        with mock.patch.object(self.service, '_write_job', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.poll('a')
        self.service._write_job = real
        self.assertEqual(self.poll('a')['operation_id'], 'kept', 'a failed dispatch write must keep the job first in line')

    def unreadable(self, op, error):
        """Reading `op`'s receipt raises `error`; every other receipt reads normally."""
        real = pathlib.Path.read_text

        def read_text(path, *args, **kwargs):
            if path.name == op + '.json':
                raise error
            return real(path, *args, **kwargs)
        return mock.patch.object(pathlib.Path, 'read_text', read_text)

    def test_a_passing_read_failure_keeps_the_job_and_its_place(self):
        self.submit('first', 'a')
        self.submit('second', 'a')
        with self.unreadable('first', PermissionError('locked by a scanner')):
            for _ in range(5):
                self.assertIsNone(self.poll('a'), 'the job behind must not overtake a job that is only locked')
        self.assertEqual(self.service.dispatch('blender.job', {'operation_id': 'first'})['status'], 'queued')
        self.assertEqual(self.drain('a'), ['first', 'second'])

    def test_a_lasting_read_failure_fails_the_job_without_running_it(self):
        self.submit('locked', 'a')
        self.submit('next', 'a')
        with self.unreadable('locked', PermissionError('locked')):
            for _ in range(bridge.READ_RETRIES):
                self.assertIsNone(self.poll('a'))
            command = self.poll('a')
        self.assertEqual(command['operation_id'], 'next')
        job = self.service.dispatch('blender.job', {'operation_id': 'locked'})
        self.assertEqual(job['status'], 'failed')
        self.assertIn('was not run', job['error'])
        self.finish(command)
        self.assertIsNone(self.poll('a'))

    def test_a_damaged_receipt_fails_at_once_and_the_queue_goes_on(self):
        self.submit('damaged', 'a')
        self.submit('fine', 'a')
        (pathlib.Path(self.tmp.name) / 'blender_jobs' / 'damaged.json').write_text('{not json', encoding='utf-8')
        self.assertEqual(self.poll('a')['operation_id'], 'fine')
        self.assertEqual(self.service.dispatch('blender.job', {'operation_id': 'damaged'})['status'], 'failed')

    def test_an_unreadable_job_that_cannot_be_failed_does_not_block_the_line(self):
        self.submit('stuck', 'a')
        self.submit('free', 'a')
        real_write = self.service._write_job

        def write(job):
            if job['operation_id'] == 'stuck':
                raise OSError('still locked')
            return real_write(job)
        with self.unreadable('stuck', PermissionError('locked')), mock.patch.object(self.service, '_write_job', write):
            for _ in range(bridge.READ_RETRIES):
                self.poll('a')
            self.assertEqual(self.poll('a')['operation_id'], 'free')
            self.assertIsNone(self.poll('a'), 'a stuck job alone ends the poll instead of spinning')
        self.assertEqual(self.drain('a'), ['stuck'], 'once readable again it still runs')

    def test_asset_jobs_join_the_same_queue(self):
        self.submit('before', 'a')
        with self.service.lock:
            self.service._enqueue(dict(operation_id='asset-1', instance_id='a', action='asset_import', arguments={},
                                       fingerprint='asset', status='queued', created_at=time.time()))
        self.submit('after', 'a')
        self.assertEqual(self.drain('a'), ['before', 'asset-1', 'after'])

    def test_mismatched_instance_lookup_is_refused(self):
        self.submit('mine', 'a')
        with self.assertRaises(BlendRelayError) as raised:
            self.service.dispatch('blender.job', {'operation_id': 'mine', 'instance_id': 'b'})
        self.assertEqual(raised.exception.code, 'WRONG_INSTANCE')
        self.assertEqual(self.service.dispatch('blender.job', {'operation_id': 'mine', 'instance_id': 'a'})['status'], 'queued')

    def test_finished_id_in_another_scene_is_an_explicit_conflict(self):
        scene_a, scene_b = 'a' * 32, 'b' * 32
        self.poll('a', workspace_id=scene_a)
        self.submit('edit', 'a', action='execute', code='x')
        self.finish(self.poll('a', workspace_id=scene_a))
        self.assertEqual(self.submit('edit', 'a', action='execute', code='x')['status'], 'complete')  # Retry: same answer.
        self.poll('a', workspace_id=scene_b)
        with self.assertRaises(BlendRelayError) as raised:
            self.submit('edit', 'a', action='execute', code='x')
        self.assertEqual(raised.exception.code, 'ID_CONFLICT')
        self.assertIsNone(self.poll('a', workspace_id=scene_b), 'the edit must not be replayed in the other scene')

    def test_refused_id_is_reused_and_dispatched_once(self):
        self.submit('again', 'a')
        self.finish(self.poll('a'), result={'refused': True}, error='Scene closed')
        self.assertEqual(self.submit('again', 'a')['status'], 'queued')
        self.assertEqual(self.drain('a'), ['again'])

    def test_clear_resets_the_queue(self):
        self.submit('pending', 'a')
        self.service.dispatch('clear_data', {})
        self.poll('a')
        self.assertIsNone(self.poll('a'))
        self.submit('fresh', 'a')
        self.assertEqual(self.drain('a'), ['fresh'])

    def test_restart_marks_uncertain_work_and_keeps_order_afterwards(self):
        self.submit('running', 'a')
        self.poll('a')
        self.submit('waiting', 'a')
        self.service.store.close()
        self.service = Service(self.tmp.name)
        for op in ('running', 'waiting'):
            self.assertEqual(self.service.dispatch('blender.job', {'operation_id': op})['status'], 'interrupted')
        self.poll('a')
        self.assertFalse(self.service._busy('a'))
        self.submit('n1', 'a')
        self.submit('n2', 'a')
        self.assertEqual(self.drain('a'), ['n1', 'n2'])


class HistoryTests(unittest.TestCase):
    def test_no_unrelated_receipt_is_read_with_a_thousand_finished_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp) / 'blender_jobs'
            finished_receipts(folder, 1000)
            (folder / 'junk.json').write_text('{not json')
            with ReceiptReads(folder) as reads:
                service = Service(tmp)
                self.assertEqual(len(reads.paths), 1001, 'startup reads each receipt once')
                poll = {'instance_id': 'live', 'job_ack_ids': True}
                reads.paths.clear()
                for _ in range(5):
                    self.assertIsNone(service.dispatch('blender.poll', poll)['command'])
                self.assertEqual(reads.paths, [], 'an idle poll read old receipts')
                service.dispatch('blender.submit', {'operation_id': 'new', 'action': 'inspect', 'instance_id': 'live'})
                self.assertEqual(reads.paths, [], 'a new submission read old receipts')
                command = service.dispatch('blender.poll', poll)['command']
                self.assertEqual(reads.paths, ['new.json'], 'dispatch reads only the job it dispatches')
                reads.paths.clear()
                service.dispatch('blender.ack', {'instance_id': 'live', 'operation_id': 'new', 'ack_id': command['ack_id'],
                                                 'result': {}})
                self.assertEqual(reads.paths, ['new.json'])
            service.store.close()

    def test_old_receipts_expire_in_bounded_batches(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp) / 'blender_jobs'
            finished_receipts(folder, 40, created_at=time.time() - bridge.RECEIPT_SECONDS + 30)
            service = Service(tmp)
            self.assertEqual(len(list(folder.glob('*.json'))), 40, 'not yet a day old')
            service.dispatch('blender.poll', {'instance_id': 'live'})
            later = time.time() + 60
            with mock.patch.object(bridge.time, 'time', return_value=later):
                service.dispatch('blender.poll', {'instance_id': 'live'})
                service.dispatch('blender.submit', {'operation_id': 'n1', 'action': 'inspect', 'instance_id': 'live'})
                self.assertEqual(len(list(folder.glob('old-*.json'))), 40 - bridge.EXPIRE_BATCH)
                service.dispatch('blender.submit', {'operation_id': 'n2', 'action': 'inspect', 'instance_id': 'live'})
                self.assertEqual(list(folder.glob('old-*.json')), [])
            self.assertTrue((folder / 'n1.json').is_file() and (folder / 'n2.json').is_file())
            service.store.close()

    def test_a_reused_id_is_not_expired_by_its_old_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp) / 'blender_jobs'
            folder.mkdir(parents=True)
            old = dict(operation_id='reuse', instance_id='gone', action='inspect', arguments={}, fingerprint='f',
                       status='complete', created_at=time.time() - bridge.RECEIPT_SECONDS + 30, result={})
            (folder / 'reuse.json').write_text(json.dumps(old))
            service = Service(tmp)
            service.dispatch('blender.poll', {'instance_id': 'live'})
            service.dispatch('blender.submit', {'operation_id': 'reuse', 'action': 'inspect', 'instance_id': 'live'})
            with mock.patch.object(bridge.time, 'time', return_value=time.time() + 60):
                service.dispatch('blender.submit', {'operation_id': 'other', 'action': 'inspect', 'instance_id': 'live'})
            self.assertEqual(service.dispatch('blender.job', {'operation_id': 'reuse'})['instance_id'], 'live')
            service.store.close()


if __name__ == '__main__':
    unittest.main()
