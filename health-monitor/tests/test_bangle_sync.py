"""Synthetic sync transactions, durability, clock scope and bounded UART I/O."""

import asyncio
import base64
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
import zlib

from healthdb import bangle_capture, bangle_sync as sync, store


OLD = '0123456789abcdef'
NEW = 'fedcba9876543210'
EPOCH = 1735689600


def profile():
    return {'model': 'Bangle.js 2', 'model_confirmed': True, 'device_id': 'synthetic-watch',
            'address': '00:00:00:00:00:01', 'adapter_controller_address': '00:00:00:00:00:02',
            'confirmed_firmware': '2v29', 'confirmed_logger_version': 'healthmon-2',
            'automatic_sync_allowed': True, 'temporary_backlog_allowed': True, 'clock_sync_allowed': True}


def log(session=OLD, epoch=EPOCH * 1000, *, health=True):
    records = [{'type': 'start', 'payload': {}},
               *([{'type': 'health', 'payload': {'bpm': 72, 'bpmConfidence': 95, 'steps': 0}}] if health else [])]
    return b''.join(b'HMON1 ' + json.dumps({'kind': 'event', 'record': {
        'schema': 'bangle-health-v1', 'logger_version': 'healthmon-2', 'hardware': 'BANGLEJS2',
        'firmware': '2v29', 'session_id': session, 'seq': index,
        'device_time_ms': epoch + index * 600000, **item}}, separators=(',', ':')).encode() + b'\n'
        for index, item in enumerate(records))


def clock():
    return {'verified': True, 'epoch_seconds': EPOCH,
            'checked_at_utc': datetime.fromtimestamp(EPOCH, timezone.utc).isoformat()}


class FakeRPC:
    def __init__(self, *, session=OLD, raw=None):
        self.session = session
        self.epoch = EPOCH
        self.files = {'hmon-' + session + '.log': log(session) if raw is None else raw}
        self.active = 'hmon-' + session + '.log'
        self.calls, self.acks = [], []
        self.next_session = NEW
        self.before_clock = self.before_ack = lambda: None
        self.partial = self.changed = self.bad_clock = self.lost_ack = False
        self.list_count = 0
        self.info_changes = {}
        self.final_info_changes = {}

    def info(self):
        return {'kind': 'info', 'schema': 'bangle-health-v1', 'hardware': 'BANGLEJS2',
                'firmware': '2v29', 'logger_version': 'healthmon-2', 'session_id': self.session,
                'next_seq': 2, 'watch_epoch_ms': self.epoch * 1000,
                'mode': 'bounded_backlog_and_live', 'trusted_host_configured': True, 'time_sync_enabled': True,
                'link_security': {key: True for key in ('connected', 'encrypted', 'mitm_protected', 'bonded')},
                'max_files': 64, 'max_backlog_bytes': 1048576,
                'backlog_bytes': sum(len(raw) for raw in self.files.values()), 'file_count': len(self.files),
                'backlog_stopped': False, 'backlog_unstored_events': 0, **self.info_changes,
                **(self.final_info_changes if self.acks else {})}

    async def request(self, action, **options):
        self.calls.append((action, options))
        if action == 'info':
            return self.info()
        if action == 'syncTime':
            self.before_clock()
            previous = self.session
            self.epoch = options['epoch_seconds']
            self.session = self.next_session
            self.active = 'hmon-' + self.session + '.log'
            self.files[self.active] = log(self.session, self.epoch * 1000, health=False)
            return {'kind': 'time_sync', 'previous_session_id': previous, 'session_id': self.session,
                    'watch_epoch_ms': self.epoch * 1000 + (60000 if self.bad_clock else 0),
                    'first_seq': 0, 'last_seq': 0, 'next_seq': 1}
        if action == 'list':
            self.list_count += 1
            return {'kind': 'manifest', 'files': [{'name': name, 'length': len(raw),
                     'active': name == self.active or self.changed and self.list_count > 1}
                    for name, raw in self.files.items()]}
        if action == 'read':
            raw = self.files[options['name']][options['offset']:options['offset'] + options['length']]
            if self.partial:
                raw = raw[:-1]
            return {'kind': 'chunk', 'name': options['name'], 'offset': options['offset'],
                    'data_b64': base64.b64encode(raw).decode()}
        if action == 'ack':
            self.before_ack()
            self.acks.append(options)
            if self.lost_ack:
                self.lost_ack = False
                raise TimeoutError('synthetic interrupted ACK')
            self.assert_exact_ack(options)
            del self.files[options['name']]
            return {'kind': 'ack', **options, 'status': 'erased'}
        raise AssertionError('Unrecognised synthetic sync command')

    def assert_exact_ack(self, options):
        raw = self.files[options['name']]
        if (options['name'] == self.active or len(raw) != options['length']
                or zlib.crc32(raw) & 0xffffffff != options['crc32']):
            raise ValueError('Synthetic watch rejected changed/active backlog')


class MeasuredClock:
    def __init__(self):
        self.wall, self.ticks = float(EPOCH), 0.0

    def advance(self, seconds):
        self.wall += seconds
        self.ticks += seconds

    def probe(self):
        return dict(clock(), epoch_seconds=self.wall)

    def monotonic(self):
        return self.ticks


class DelayedRPC(FakeRPC):
    """Only synthetic time passes: BLE delivery, flash emission and NAS fsync."""
    def __init__(self, timeline):
        super().__init__()
        self.timeline, self.offset = timeline, 0.0
        self.bad_after_info = False

    def info(self):
        result = super().info()
        result['watch_epoch_ms'] = round((self.timeline.wall + self.offset) * 1000)
        if self.bad_after_info and self.session != OLD:
            result['watch_epoch_ms'] += 60000
        return result

    async def request(self, action, **options):
        if action == 'info':
            self.calls.append((action, options))
            self.timeline.advance(1)  # Delivery before the actual watch sample.
            result = self.info()
            self.timeline.advance(3)  # Reply delivery and durable notification writes.
            return result
        if action == 'syncTime':
            self.calls.append((action, options)); self.before_clock()
            self.timeline.advance(1)
            previous = self.session
            self.epoch = options['epoch_seconds']
            self.offset = self.epoch - self.timeline.wall
            self.session, self.active = self.next_session, 'hmon-' + self.next_session + '.log'
            self.files[self.active] = log(self.session, self.epoch * 1000, health=False)
            self.timeline.advance(3)  # begin() persists/emits its start before sampling the reply.
            return {'kind': 'time_sync', 'previous_session_id': previous,
                    'session_id': self.session,
                    'watch_epoch_ms': round((self.timeline.wall + self.offset) * 1000)
                                      + (60000 if self.bad_clock else 0),
                    'first_seq': 0, 'last_seq': 0, 'next_seq': 1}
        return await super().request(action, **options)


class SyncCycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='synthetic-bangle-sync-')
        self.addCleanup(temporary.cleanup)
        self.root, self.counter = Path(temporary.name), 0
        self.database = self.root / 'health.sqlite3'
        for module in (sync, bangle_capture, store):
            guard = patch.object(module, 'require_nas_path', side_effect=Path)
            guard.start(); self.addCleanup(guard.stop)
        guard = patch.object(store, 'require_nas_source', side_effect=Path)
        guard.start(); self.addCleanup(guard.stop)
        database = patch.object(sync, 'default_database', return_value=self.database)
        database.start(); self.addCleanup(database.stop)

    def directory(self):
        self.counter += 1
        return self.root / ('cycle-' + str(self.counter))

    async def cycle(self, rpc, directory=None, **kwargs):
        return await sync.sync_cycle(rpc, self.root, profile(), directory or self.directory(),
                                     clock_probe=kwargs.pop('clock_probe', clock), **kwargs)

    async def test_nas_source_database_and_receipt_are_durable_before_exact_ack(self):
        rpc, directory = FakeRPC(), self.directory()
        original = rpc.files['hmon-' + OLD + '.log']

        def before_clock():
            receipt = json.loads((directory / 'clock-receipt.json').read_text())
            self.assertFalse(receipt['verified'])
            self.assertEqual(receipt['before']['session_id'], OLD)

        def before_ack():
            source = directory / ('hmon-' + OLD + '.log')
            self.assertEqual(source.read_bytes(), original)
            receipt = json.loads(source.with_name(source.name + '.receipt.json').read_text())
            self.assertTrue(receipt['database_committed'])
            self.assertFalse(receipt['acknowledged'])
            self.assertEqual(receipt['sha256'], hashlib.sha256(original).hexdigest())
            with closing(store.read_only(self.database)) as connection:
                self.assertEqual(connection.execute('SELECT count(*) FROM observations').fetchone()[0], 2)
                self.assertEqual(connection.execute('SELECT original_bytes FROM sources').fetchone()[0], original)
        rpc.before_clock, rpc.before_ack = before_clock, before_ack
        result = await self.cycle(rpc, directory)
        self.assertEqual(result['files_acknowledged'], 1)
        self.assertEqual(set(rpc.files), {'hmon-' + NEW + '.log'})
        self.assertEqual(rpc.acks[0]['crc32'], zlib.crc32(original) & 0xffffffff)
        self.assertEqual((directory / ('hmon-' + OLD + '.log')).read_bytes(), original)

    async def test_partial_export_preserves_received_prefix_without_ack_or_import(self):
        rpc, directory = FakeRPC(), self.directory()
        rpc.partial = True
        importer = Mock()
        with self.assertRaises(ValueError):
            await self.cycle(rpc, directory, importer=importer)
        importer.assert_not_called()
        self.assertEqual(rpc.acks, [])
        self.assertEqual((directory / ('hmon-' + OLD + '.log.partial')).read_bytes(),
                         rpc.files['hmon-' + OLD + '.log'][:255])
        self.assertFalse((directory / ('hmon-' + OLD + '.log.receipt.json')).exists())

    async def test_active_or_changed_manifest_never_reaches_import_or_ack(self):
        rpc = FakeRPC(); rpc.changed = True
        importer = Mock()
        with self.assertRaises(ValueError):
            await self.cycle(rpc, importer=importer)
        importer.assert_not_called(); self.assertEqual(rpc.acks, [])

    async def test_import_failure_keeps_complete_nas_source_and_watch_copy(self):
        rpc, directory = FakeRPC(), self.directory()
        with self.assertRaises(OSError):
            await self.cycle(rpc, directory, importer=Mock(side_effect=OSError('synthetic NAS DB failure')))
        self.assertTrue((directory / ('hmon-' + OLD + '.log')).is_file())
        self.assertIn('hmon-' + OLD + '.log', rpc.files)
        self.assertEqual(rpc.acks, [])

    async def test_nas_receipt_failure_after_import_withholds_ack(self):
        rpc, directory = FakeRPC(), self.directory()
        real_save = sync.save_json
        def save(path, document):
            if str(path).endswith('.log.receipt.json'):
                raise OSError('synthetic NAS receipt failure')
            return real_save(path, document)
        with patch.object(sync, 'save_json', side_effect=save), self.assertRaises(OSError):
            await self.cycle(rpc, directory)
        self.assertEqual(rpc.acks, [])
        self.assertTrue(self.database.is_file())

    async def test_two_closed_logs_share_one_six_hour_backup_pair_under_writer_lease(self):
        rpc = FakeRPC()
        second = '0011223344556677'
        rpc.files['hmon-' + second + '.log'] = log(second)
        real_backup = store.backup
        def backup(database, destination):
            self.assertTrue(database.with_name(database.name + '.writer-lock').is_dir())
            return real_backup(database, destination)
        with patch.object(sync, 'backup_bucket', return_value='20260101T00Z'), \
                patch.object(store, 'backup', side_effect=backup) as copies:
            result = await self.cycle(rpc)
        self.assertEqual(result['files_imported'], 2)
        self.assertEqual(copies.call_count, 2)
        directory = self.root / 'backups/bangle-sync/20260101T00Z'
        self.assertEqual(len(list(directory.glob('*.sqlite3'))), 2)
        marker = json.loads((directory / 'complete.json').read_text())
        self.assertEqual(marker['status'], 'complete')
        for name in ('before', 'after'):
            raw = (directory / (name + '.sqlite3')).read_bytes()
            self.assertEqual(marker[name], {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()})

    async def test_next_six_hour_bucket_creates_new_pair_without_replacing_old_backups(self):
        rpc = FakeRPC()
        with patch.object(sync, 'backup_bucket', return_value='20260101T00Z'):
            await self.cycle(rpc)
        first = self.root / 'backups/bangle-sync/20260101T00Z'
        original = {path.name: path.read_bytes() for path in first.iterdir()}
        rpc.next_session = '0011223344556677'
        with patch.object(sync, 'backup_bucket', return_value='20260101T06Z'):
            await self.cycle(rpc)
        self.assertEqual(len(list((self.root / 'backups/bangle-sync').glob('*/*.sqlite3'))), 4)
        self.assertEqual({path.name: path.read_bytes() for path in first.iterdir()}, original)

    async def test_required_backup_failure_withholds_ack_and_retry_completes_one_pair(self):
        for failed_copy in (1, 2):
            with self.subTest(failed_copy=failed_copy):
                rpc = FakeRPC()
                bucket = '2026010' + str(failed_copy) + 'T00Z'
                backup = store.backup
                count = 0
                def interrupted(database, destination):
                    nonlocal count
                    count += 1
                    if count == failed_copy:
                        raise OSError('synthetic required backup failure')
                    return backup(database, destination)
                with patch.object(sync, 'backup_bucket', return_value=bucket):
                    with patch.object(store, 'backup', side_effect=interrupted), self.assertRaises(OSError):
                        await self.cycle(rpc)
                    directory = self.root / 'backups/bangle-sync' / bucket
                    self.assertEqual(rpc.acks, [])
                    self.assertFalse((directory / 'complete.json').exists())
                    rpc.next_session = '0011223344556677' if failed_copy == 1 else '8899aabbccddeeff'
                    await self.cycle(rpc)
                self.assertTrue((directory / 'complete.json').is_file())
                self.assertEqual(len(list(directory.glob('*.sqlite3'))), 2)

    async def test_corrupted_complete_backup_or_partial_file_is_never_overwritten(self):
        rpc = FakeRPC()
        with patch.object(sync, 'backup_bucket', return_value='20260101T00Z'):
            await self.cycle(rpc)
            directory = self.root / 'backups/bangle-sync/20260101T00Z'
            marker = (directory / 'complete.json').read_bytes()
            before = directory / 'before.sqlite3'
            before.write_bytes(b'synthetic corruption')
            rpc.next_session = '0011223344556677'
            old_acks = len(rpc.acks)
            with self.assertRaises(ValueError):
                await self.cycle(rpc)
        self.assertEqual(len(rpc.acks), old_acks)
        self.assertEqual(before.read_bytes(), b'synthetic corruption')
        self.assertEqual((directory / 'complete.json').read_bytes(), marker)
        partial = self.root / 'backups/bangle-sync/20260101T06Z'
        partial.mkdir()
        (partial / 'before.sqlite3').write_bytes(b'synthetic partial backup')
        with patch.object(sync, 'backup_bucket', return_value='20260101T06Z'):
            rpc = FakeRPC()
            with self.assertRaises(ValueError):
                await self.cycle(rpc)
        self.assertEqual((partial / 'before.sqlite3').read_bytes(), b'synthetic partial backup')
        self.assertFalse((partial / 'complete.json').exists())

    async def test_unsynchronized_host_prevents_all_clock_and_backlog_mutations(self):
        rpc = FakeRPC()
        with self.assertRaises(RuntimeError):
            await sync.sync_cycle(rpc, self.root, profile(), self.directory(),
                                  clock_probe=Mock(side_effect=RuntimeError('synthetic unsynced host')))
        self.assertEqual(rpc.calls, [])

    async def test_slow_nas_and_reply_emission_get_real_uncertainty_and_next_session_times(self):
        timeline = MeasuredClock(); rpc = DelayedRPC(timeline)
        real_save = sync.save_json
        def delayed_save(path, document):
            real_save(path, document)
            if (Path(path).name == 'clock-receipt.json' and document.get('requested_epoch_seconds') is not None
                    and not document.get('verified') and 'reply' not in document):
                timeline.advance(2.5)  # Durable intent before the clock request.
            if Path(path).name == 'after-clock-info.json':
                timeline.advance(2)  # A later metadata write must not become a sample time.
        first = self.directory()
        with patch.object(sync, 'save_json', side_effect=delayed_save):
            await self.cycle(rpc, first, clock_probe=timeline.probe, monotonic=timeline.monotonic)
            receipt = json.loads((first / 'clock-receipt.json').read_text())
            self.assertTrue(receipt['verified'])
            self.assertGreater(receipt['max_skew_ms'], 2000)
            self.assertLessEqual(receipt['max_skew_ms'], sync.MAX_CLOCK_WINDOW_MS)
            self.assertEqual(receipt['clock_windows']['after_info']['monotonic_elapsed_ms'], 4000)
            self.assertEqual(receipt['watch_epoch_ms'], receipt['after']['watch_epoch_ms'])
            self.assertLess(receipt['session_started_watch_epoch_ms'], receipt['watch_epoch_ms'] - 2000)
            start = receipt['session_started_watch_epoch_ms']
            rpc.files[rpc.active] = log(NEW, start)
            timeline.advance(600); rpc.next_session = '0011223344556677'
            await self.cycle(rpc, clock_probe=timeline.probe, monotonic=timeline.monotonic)
        with closing(store.read_only(self.database)) as database:
            old = database.execute('SELECT measured_at FROM observations WHERE record_id LIKE ?', ('bangle2:' + OLD + ':%',)).fetchall()
            new = database.execute('SELECT measured_at FROM observations WHERE record_id LIKE ?', ('bangle2:' + NEW + ':%',)).fetchall()
        self.assertTrue(old); self.assertTrue(all(row[0] is None for row in old))
        self.assertTrue(new); self.assertTrue(all(row[0] is not None for row in new))

    async def test_slow_transport_still_rejects_bad_clock_and_never_backfills_failed_session(self):
        timeline = MeasuredClock(); rpc = DelayedRPC(timeline); rpc.bad_clock = True
        with self.assertRaises(ValueError):
            await self.cycle(rpc, clock_probe=timeline.probe, monotonic=timeline.monotonic)
        self.assertFalse((self.root / 'devices/bangle2/clock-anchors.json').exists())
        self.assertEqual(rpc.acks, [])
        rpc.bad_clock = False
        rpc.files[rpc.active] = log(NEW, round(rpc.epoch * 1000))
        timeline.advance(600); rpc.next_session = '0011223344556677'
        await self.cycle(rpc, clock_probe=timeline.probe, monotonic=timeline.monotonic)
        with closing(store.read_only(self.database)) as database:
            failed = database.execute('SELECT measured_at FROM observations WHERE record_id LIKE ?', ('bangle2:' + NEW + ':%',)).fetchall()
        self.assertTrue(failed); self.assertTrue(all(row[0] is None for row in failed))

    async def test_slow_transport_rejects_bad_post_info_clock_without_anchor_or_ack(self):
        timeline = MeasuredClock(); rpc = DelayedRPC(timeline); rpc.bad_after_info = True
        with self.assertRaises(ValueError):
            await self.cycle(rpc, clock_probe=timeline.probe, monotonic=timeline.monotonic)
        self.assertFalse((self.root / 'devices/bangle2/clock-anchors.json').exists())
        self.assertEqual(rpc.acks, [])

    async def test_initial_info_host_clock_step_is_not_treated_as_an_old_watch_error(self):
        timeline = MeasuredClock()
        class SteppedRPC(DelayedRPC):
            async def request(self, action, **options):
                result = await super().request(action, **options)
                if action == 'info':
                    self.timeline.wall += 60  # UTC steps; monotonic does not.
                return result
        rpc = SteppedRPC(timeline)
        with self.assertRaises(sync.HostClockWindowError):
            await self.cycle(rpc, clock_probe=timeline.probe, monotonic=timeline.monotonic)
        self.assertEqual([action for action, _ in rpc.calls], ['info'])
        self.assertEqual(rpc.acks, [])
        self.assertFalse((self.root / 'devices/bangle2/clock-anchors.json').exists())

    async def test_bad_clock_reply_preserves_before_after_and_creates_no_anchor(self):
        rpc, directory = FakeRPC(), self.directory(); rpc.bad_clock = True
        with self.assertRaises(ValueError):
            await self.cycle(rpc, directory)
        receipt = json.loads((directory / 'clock-receipt.json').read_text())
        self.assertFalse(receipt['verified'])
        self.assertIn('before', receipt); self.assertIn('after', receipt); self.assertIn('reply', receipt)
        self.assertFalse((self.root / 'devices/bangle2/clock-anchors.json').exists())
        self.assertEqual(rpc.acks, [])

    async def test_insecure_actual_link_prevents_clock_or_reads(self):
        for field in ('connected', 'encrypted', 'mitm_protected', 'bonded'):
            rpc = FakeRPC()
            rpc.info_changes['link_security'] = dict(rpc.info()['link_security'], **{field: False})
            with self.subTest(field=field), self.assertRaises(ValueError):
                await self.cycle(rpc)
            self.assertEqual([name for name, _ in rpc.calls], ['info'])

    async def test_initial_authenticated_callback_runs_only_after_full_info_proof_before_clock(self):
        rpc=FakeRPC();released=False
        async def release():
            nonlocal released
            self.assertEqual([name for name,_ in rpc.calls],['info'])
            released=True
        rpc.before_clock=lambda:self.assertTrue(released)
        await self.cycle(rpc,handshake_complete=release)
        for field in ('connected','encrypted','mitm_protected','bonded'):
            rejected=FakeRPC();rejected.info_changes['link_security']=dict(rejected.info()['link_security'],**{field:False})
            callback=AsyncMock()
            with self.subTest(field=field),self.assertRaises(ValueError):
                await self.cycle(rejected,handshake_complete=callback)
            callback.assert_not_awaited()

    async def test_scope_anchor_validates_future_session_only_and_keeps_old_unknown_time(self):
        rpc = FakeRPC()
        await self.cycle(rpc)
        rpc.files[rpc.active] = log(NEW)
        rpc.next_session = '0011223344556677'
        rpc.epoch = EPOCH + 600
        await self.cycle(rpc, clock_probe=lambda: dict(clock(), epoch_seconds=rpc.epoch))
        with closing(store.read_only(self.database)) as connection:
            old = connection.execute('SELECT measured_at FROM observations WHERE record_id LIKE ?',
                                     ('bangle2:' + OLD + ':%',)).fetchall()
            new = connection.execute('SELECT measured_at FROM observations WHERE record_id LIKE ?',
                                     ('bangle2:' + NEW + ':%',)).fetchall()
        self.assertEqual(len(old), 2); self.assertTrue(all(row[0] is None for row in old))
        self.assertEqual(len(new), 2); self.assertTrue(all(row[0] is not None for row in new))

    async def test_interrupted_ack_retry_deduplicates_committed_observations(self):
        rpc = FakeRPC(); rpc.lost_ack = True
        with self.assertRaises(TimeoutError):
            await self.cycle(rpc)
        rpc.next_session = '0011223344556677'
        await self.cycle(rpc)
        with closing(store.read_only(self.database)) as connection:
            self.assertEqual(connection.execute('SELECT count(*) FROM observations').fetchone()[0], 2)
        self.assertNotIn('hmon-' + OLD + '.log', rpc.files)

    async def test_invalid_or_gapped_session_source_is_retained_without_ack(self):
        raw = log().replace(b'"seq":1', b'"seq":3')
        rpc, directory = FakeRPC(raw=raw), self.directory()
        with self.assertRaises(ValueError):
            await self.cycle(rpc, directory)
        self.assertEqual((directory / ('hmon-' + OLD + '.log')).read_bytes(), raw)
        self.assertEqual(rpc.acks, [])

    async def test_zero_hr_estimate_retains_quality_issue_and_steps_without_stalling_sync(self):
        raw = log().replace(b'"bpm":72', b'"bpm":0')
        rpc, directory = FakeRPC(raw=raw), self.directory()
        self.assertEqual((await self.cycle(rpc, directory))['status'], 'sync_complete')
        self.assertEqual(len(rpc.acks), 1)
        review = json.loads((directory / ('hmon-' + OLD + '.log.review.json')).read_text())
        self.assertEqual(review['issues'][0]['code'], 'no_heart_rate_estimate')
        with closing(store.read_only(self.database)) as connection:
            observations = connection.execute('SELECT metric,original_value FROM observations').fetchall()
            self.assertEqual([tuple(row) for row in observations], [('Steps', '0')])
            self.assertEqual(connection.execute('SELECT count(*) FROM issues').fetchone()[0], 1)
            self.assertEqual(connection.execute('SELECT review_state FROM imports').fetchone()[0], 'needs_review')

    async def test_new_capacity_loss_during_export_cannot_be_reported_as_complete(self):
        for changes in ({'backlog_stopped': True},):
            with self.subTest(changes=changes):
                rpc, directory = FakeRPC(), self.directory()
                rpc.final_info_changes = changes
                with self.assertRaises(ValueError):
                    await self.cycle(rpc, directory)
                self.assertEqual(len(rpc.acks), 1)  # Already-durable old files are safe to free.
                self.assertTrue((directory / 'final-info.json').is_file())
                self.assertFalse((directory / 'result.json').exists())

    async def test_known_loss_stays_latched_after_watch_restart_and_successful_reconnect(self):
        rpc = FakeRPC(); rpc.final_info_changes = {'backlog_unstored_events': 1}
        result = await self.cycle(rpc)
        self.assertTrue(result['loss_review_required'])
        status = sync.update_status(self.root, {}, success=result)
        self.assertEqual(status['health'], 'needs_attention')
        self.assertTrue(status['loss_review_required'])
        self.assertIn('last_success_at', status)
        # A reboot zeroes the watch's RAM counter; the NAS loss proof remains.
        rpc.final_info_changes = {}
        rpc.next_session = '0011223344556677'
        result = await self.cycle(rpc)
        status = sync.update_status(self.root, status, success=result)
        self.assertEqual(status['health'], 'needs_attention')
        self.assertTrue(status['loss_review_required'])
        latch = self.root / 'devices/bangle2/sync-loss-review.json'
        evidence = json.loads(latch.read_text())
        self.assertTrue(Path(evidence['first_evidence']).is_file())
        # Only an explicit reviewed NAS marker clears this separate warning.
        latch.write_text(json.dumps(dict(evidence, review_required=False, reviewed_at='synthetic-review')))
        status = sync.update_status(self.root, status, success=result)
        self.assertEqual(status['health'], 'ready')
        self.assertFalse(status['loss_review_required'])

    async def test_offline_clock_jump_imports_exact_bytes_with_unknown_times(self):
        for backwards in (False, True):
            with self.subTest(backwards=backwards):
                # Separate fixture roots keep stable IDs distinct across cases.
                session = 'aaaaaaaaaaaaaaaa' if backwards else 'bbbbbbbbbbbbbbbb'
                rpc = FakeRPC()
                rpc.next_session = session
                await self.cycle(rpc)
                shifted = EPOCH * 1000 + (9000000 if not backwards else -9000000)
                rpc.files[rpc.active] = log(session, shifted)
                rpc.epoch = EPOCH + 600
                rpc.next_session = 'cccccccccccccccc' if backwards else 'dddddddddddddddd'
                await self.cycle(rpc, clock_probe=lambda: dict(clock(), epoch_seconds=rpc.epoch))
                with closing(store.read_only(self.database)) as connection:
                    rows = connection.execute('SELECT measured_at FROM observations WHERE record_id LIKE ?',
                                              ('bangle2:' + session + ':%',)).fetchall()
                self.assertEqual(len(rows), 2)
                self.assertTrue(all(row[0] is None for row in rows))

    async def test_sticky_failure_survives_heartbeats_until_full_success(self):
        failed = sync.update_status(self.root, {'last_success_at': 'synthetic'}, error=OSError())
        heartbeat = sync.update_status(self.root, failed)
        self.assertEqual(heartbeat['health'], 'needs_attention')
        self.assertTrue(heartbeat['backlog_pending'])
        self.assertEqual(heartbeat['last_success_at'], 'synthetic')
        success = sync.update_status(self.root, heartbeat, success={'status': 'sync_complete'})
        self.assertEqual(success['health'], 'ready'); self.assertFalse(success['backlog_pending'])


class IdleMonitorTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_idle_monitor_drains_before_and_after_each_bounded_sleep(self):
        elapsed=[0.0];sleeps=[]
        async def sleep(seconds):sleeps.append(seconds);elapsed[0]+=seconds
        monitor=SimpleNamespace(discard_idle=AsyncMock(return_value=False))
        loop=SimpleNamespace(time=lambda:elapsed[0])
        with patch.object(sync.asyncio,'get_running_loop',return_value=loop),\
             patch.object(sync.asyncio,'sleep',side_effect=sleep):
            await sync._idle_pause(2.4,monitor)
        self.assertEqual(monitor.discard_idle.await_count,6)
        self.assertEqual(len(sleeps),3);self.assertTrue(all(0<seconds<=1 for seconds in sleeps))
        self.assertAlmostEqual(sum(sleeps),2.4)

    async def test_default_reader_keeps_one_original_sleep(self):
        with patch.object(sync.asyncio,'sleep',new_callable=AsyncMock) as sleep:
            await sync._idle_pause(7)
        sleep.assert_awaited_once_with(7)


class SyncPolicyTests(unittest.TestCase):
    def test_backup_bucket_uses_six_hour_utc_boundaries(self):
        for hour, expected in ((0, '00'), (5, '00'), (6, '06'), (11, '06'),
                               (12, '12'), (17, '12'), (18, '18'), (23, '18')):
            with self.subTest(hour=hour):
                self.assertEqual(sync.backup_bucket(datetime(2026, 1, 1, hour, 59, tzinfo=timezone.utc)),
                                 '20260101T' + expected + 'Z')
        with self.assertRaises(ValueError):
            sync.backup_bucket(datetime(2026, 1, 1))

    def test_sync_lease_reclaims_only_provably_dead_owner_on_same_gateway(self):
        current = {'gateway': 'synthetic-gateway', 'hostname': 'synthetic-host', 'boot_id': 'new-boot'}
        old = {**current, 'pid': 42, 'start': '123'}
        self.assertFalse(sync.previous_owner_dead(old, current, lambda pid: '123'))
        self.assertTrue(sync.previous_owner_dead(old, current, lambda pid: '456'))
        self.assertTrue(sync.previous_owner_dead(dict(old, boot_id='old-boot'), current,
                                                Mock(side_effect=AssertionError('Do not inspect a previous boot PID'))))
        self.assertTrue(sync.previous_owner_dead(old, current, Mock(side_effect=FileNotFoundError())))
        for changes in ({'gateway': 'foreign'}, {'hostname': 'foreign'}, {'start': ''}, {'pid': True}):
            with self.subTest(changes=changes), self.assertRaises(RuntimeError):
                sync.previous_owner_dead(dict(old, **changes), current, lambda pid: '456')
        with self.assertRaises(PermissionError):
            sync.previous_owner_dead(old, current, Mock(side_effect=PermissionError()))

    def test_each_explicit_permission_is_required_before_any_sync(self):
        sync.validate_profile(profile())
        for field in ('automatic_sync_allowed', 'temporary_backlog_allowed', 'clock_sync_allowed'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                sync.validate_profile(dict(profile(), **{field: False}))

    def test_commands_are_bounded_and_ack_matches_only_owned_file_identity(self):
        probe=sync.build_command('security','a'*32)
        self.assertIn(b'NRF.getSecurityStatus()',probe)
        for forbidden in (b'Storage',b'HMON.',b'setTime',b'setSecurity',b'setServices',b'erase'):
            self.assertNotIn(forbidden,probe)
        with self.assertRaises(ValueError):sync.build_command('security','a'*32,unexpected='argument')
        for action in ('info', 'list', 'seal'):
            self.assertIn(('HMON.' + action).encode(), sync.build_command(action, 'a' * 32))
        self.assertIn(b'HMON.ack(', sync.build_command('ack', 'a' * 32,
                                                     name='hmon-' + OLD + '.log', length=1, crc32=0))
        for action, options in (('eraseAll', {}), ('reset', {}),
                                ('ack', {'name': 'health.json', 'length': 1, 'crc32': 0}),
                                ('ack', {'name': 'hmon-' + OLD + '.log', 'length': 1, 'crc32': -1}),
                                ('read', {'name': 'hmon-' + OLD + '.log', 'offset': 0, 'length': 257}),
                                ('syncTime', {'epoch_seconds': float('nan')})):
            with self.subTest(action=action, options=options), self.assertRaises(ValueError):
                sync.build_command(action, 'a' * 32, **options)

    def test_chrony_requires_selected_source_normal_leap_and_bounded_offset(self):
        tracking = 'Stratum : 2\nSystem time : 0.001 seconds slow of NTP time\nRoot dispersion : 0.01 seconds\nLeap status : Normal\n'
        def run(command, **kwargs):
            return subprocess.CompletedProcess(command, 0, stdout=tracking if command[-1] == 'tracking' else '^* 10.0.0.1 1 6 377 10 0.1ms\n')
        self.assertTrue(sync.host_time_status(run=run, clock=lambda: EPOCH)['verified'])
        for bad in (tracking.replace('Normal', 'Not synchronised'), tracking.replace('0.001', '30'),
                    tracking.replace('Stratum : 2', 'Stratum : 0')):
            def invalid(command, **kwargs):
                return subprocess.CompletedProcess(command, 0, stdout=bad if command[-1] == 'tracking' else '^* selected\n')
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                sync.host_time_status(run=invalid, clock=lambda: EPOCH)

    def test_clock_windows_preserve_wire_epoch_and_account_for_transport_uncertainty(self):
        before, after = dict(clock(), epoch_seconds=EPOCH), dict(clock(), epoch_seconds=EPOCH + 6)
        result = sync.clock_window(EPOCH * 1000 + 3000, before, after, 10, 16)
        self.assertEqual(result['watch_epoch_ms'], EPOCH * 1000 + 3000)
        self.assertEqual(result['watch_minus_host_interval_ms'], [-3000, 3000])
        self.assertEqual(result['max_skew_ms'], 5000)
        self.assertEqual(result['measurement_uncertainty_ms'], 5000)
        self.assertEqual(result['monotonic_elapsed_ms'], 6000)

    def test_clock_windows_reject_host_steps_negative_or_excessive_latency_and_bad_watch(self):
        before = clock()
        for seconds, monotonic_end, watch_delta in ((4, 1, 1000), (-1, 1, 0),
                                                     (16, 16, 1000), (1, -1, 0),
                                                     (4, 4, 60000), (4, 4, -60000)):
            after = dict(clock(), epoch_seconds=EPOCH + seconds)
            with self.subTest(seconds=seconds, end=monotonic_end, watch_delta=watch_delta), self.assertRaises(ValueError):
                sync.clock_window(EPOCH * 1000 + watch_delta, before, after, 0, monotonic_end)

    def test_manifest_rejects_unknown_duplicate_and_excessive_files(self):
        item = {'name': 'hmon-' + OLD + '.log', 'length': 10, 'active': False}
        for files in ([dict(item, name='other.log')], [item, item], [item] * 65,
                      [dict(item, length=True)], [dict(item, length=1048577)]):
            with self.subTest(files=files), self.assertRaises(ValueError):
                sync._manifest({'kind': 'manifest', 'files': files})


class UARTDurabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_notification_and_receive_clock_are_durable_before_frame_decode(self):
        with tempfile.TemporaryDirectory(prefix='synthetic-watch-uart-') as temporary:
            directory = Path(temporary) / 'transport'
            outgoing = bytearray()
            class Client:
                async def start_notify(self, _name, callback):
                    self.callback = callback
                async def stop_notify(self, _name):
                    pass
                async def write_gatt_char(self, _name, raw, response):
                    outgoing.extend(raw)
                    if outgoing.endswith(b'\n'):
                        request_id = re.search(rb'info\("([a-f0-9]+)"\)', outgoing)[1].decode()
                        self.callback(None, b'HMON1 ' + json.dumps({'kind': 'info', 'request_id': request_id,
                                                                  'next_seq': 1}).encode() + b'\n')
            client = Client()
            decoder = sync.FrameDecoder()
            def feed(raw):
                retained = json.loads((directory / 'uart.jsonl').read_text().splitlines()[-1])
                self.assertEqual(bytes.fromhex(retained['raw_hex']), raw)
                self.assertTrue(retained['received_at_utc']); self.assertIsInstance(retained['monotonic_ns'], int)
                return decoder.feed(raw)
            with patch.object(sync, 'require_nas_path', side_effect=Path):
                uart = sync.DurableUART(client, directory, AsyncMock())
                await uart.start()
                try:
                    with patch.object(uart.decoder, 'feed', side_effect=feed):
                        result = await uart.request('info')
                    self.assertEqual(result['next_seq'], 1)
                finally:
                    await uart.close()

    async def test_notification_persistence_failure_prevents_rpc_completion(self):
        with tempfile.TemporaryDirectory(prefix='synthetic-watch-uart-failure-') as temporary:
            class Client:
                async def start_notify(self, _name, callback):
                    self.callback = callback
                async def stop_notify(self, _name):
                    pass
                async def write_gatt_char(self, _name, raw, response):
                    self.callback(None, b'synthetic bytes')
            with patch.object(sync, 'require_nas_path', side_effect=Path):
                uart = sync.DurableUART(Client(), Path(temporary) / 'transport', AsyncMock())
                await uart.start()
                try:
                    with patch.object(uart, '_persist', side_effect=OSError('synthetic NAS write failure')):
                        with self.assertRaises(OSError):
                            await uart.request('info')
                finally:
                    with self.assertRaises(OSError):
                        await uart.close()


if __name__ == '__main__':
    unittest.main()
