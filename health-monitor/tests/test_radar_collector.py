"""Synthetic API reports and temporary fake NAS; no live sensor or personal data."""
import asyncio
import base64
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from healthdb import radar_collector as collector, radar_esphome, store


@dataclass
class SensorInfo:
    key: int = 1
    object_id: str = 'synthetic_heart'
    unit_of_measurement: str = 'bpm'


@dataclass
class SensorState:
    key: int = 1
    state: float = 72.0
    missing_state: bool = False


def profile(**changes):
    result = radar_esphome.profile_template()
    result.update(model_confirmed=True, factory_esphome_confirmed=True,
        metadata_identification_allowed=True, expected_name='synthetic-radar',
        expected_mac='aabbccddeeff', host='192.168.50.40',
        api_noise_psk=base64.b64encode(bytes(range(32))).decode(),
        collector_schema=collector.SCHEMA, health_capture_allowed=True,
        entity_bindings=[{'key': 1, 'object_id': 'synthetic_heart', 'kind': 'sensor', 'role': 'heart_rate'}])
    result.update(changes); return result


def metadata(mode='encrypted'):
    bindings = collector.bind_entities([collector.model_record(SensorInfo())], profile()['entity_bindings'])
    return {'schema': collector.SCHEMA, 'device_info': {'name': 'synthetic-radar', 'mac_address': 'aabbccddeeff'},
            'bindings': bindings, 'connection_mode': mode}


def event(sequence=1, state=72.0, *, minute='2026-01-02T03:04:00+00:00', missing=False, initial=False):
    return {'kind': 'state', 'model_type': 'SensorState',
            'fields': {'key': 1, 'state': radar_esphome.metadata_value(state), 'missing_state': missing},
            'sequence': sequence, 'received_at': minute, 'monotonic_ns': sequence * 1000000000,
            'initial_state': initial}


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='synthetic-radar-')
        self.root = Path(self.temporary.name).resolve()
        self.guard = patch.object(collector, 'require_nas_path', side_effect=lambda path: Path(path).resolve())
        self.store_guard = patch.object(store, 'require_nas_path', side_effect=lambda path: Path(path).resolve())
        self.source_guard = patch.object(store, 'require_nas_source', side_effect=lambda path: Path(path).resolve())
        self.guard.start(); self.store_guard.start(); self.source_guard.start(); self.fence = Mock(return_value=None)

    def tearDown(self):
        self.guard.stop(); self.store_guard.stop(); self.source_guard.stop(); self.temporary.cleanup()

    def journal(self): return collector.MinuteJournal(self.root, metadata(), self.fence, session_id='a' * 32)

    def seal(self, events):
        journal = self.journal()
        journal.append_batch([(item, collector.encoded(item)) for item in events])
        return journal.seal()

    def test_capture_permission_and_plaintext_mode_are_explicit_without_mixed_key(self):
        self.assertTrue(all(collector.profile_gates(profile()).values()))
        self.assertFalse(all(collector.profile_gates(profile(health_capture_allowed=False)).values()))
        plain = profile(connection_mode='plaintext-lan-capture', api_noise_psk='', plaintext_capture_allowed=True)
        self.assertTrue(all(collector.profile_gates(plain).values()))
        self.assertFalse(all(collector.profile_gates({**plain, 'plaintext_capture_allowed': False}).values()))
        self.assertFalse(all(collector.profile_gates({**plain, 'api_noise_psk': profile()['api_noise_psk']}).values()))
        metadata_only = profile(connection_mode='plaintext-identification-only', api_noise_psk='', plaintext_metadata_allowed=True)
        self.assertFalse(all(collector.profile_gates(metadata_only).values()))

    def test_bindings_require_exact_key_object_and_domain(self):
        with self.assertRaises(ValueError):
            collector.bind_entities([collector.model_record(SensorInfo(object_id='other'))], profile()['entity_bindings'])
        with self.assertRaises(ValueError):
            collector.bind_entities([], profile()['entity_bindings'])
        self.assertFalse(collector.profile_gates(profile(entity_bindings=[{'key': 1, 'role': []}]))['explicit_entity_bindings'])

    def test_raw_is_fsynced_before_sealing_and_summary_keeps_missing_zero_and_source_time_unknown(self):
        journal = self.journal(); events = [event(1, 75.0, initial=True), event(2, 0.0)]
        with patch.object(collector.os, 'fsync', wraps=collector.os.fsync) as synced:
            journal.append_batch([(item, collector.encoded(item)) for item in events])
            self.assertGreater(synced.call_count, 0)
        self.assertTrue(journal.partial.exists()); self.assertFalse((self.root / journal.final_ref).exists())
        marker = journal.seal()
        day, digest, manifest, parsed = collector.summarize_minute(self.root, marker)
        observation = parsed['observations'][0]
        self.assertEqual(day, '2026-01-02'); self.assertEqual(observation['value'], '0.0')
        self.assertIsNone(observation['measured_at'])
        self.assertIn('rate_unavailable_or_invalid', observation['flags'])
        self.assertIn('contains_initial_or_reconnect_state', observation['flags'])
        self.assertEqual(observation['context']['api_report_count'], 2)
        self.assertEqual(observation['context']['zero_report_count'], 1)
        self.assertNotIn('"model_type":"SensorState"', manifest.decode())
        self.assertEqual(hashlib.sha256((self.root / journal.final_ref).read_bytes()).hexdigest(), digest)
        self.assertFalse(Path(observation['context']['raw']['path']).is_absolute())

    def test_missing_placeholder_does_not_become_numeric_zero_and_nonfinite_is_preserved(self):
        marker = self.seal([event(1, 0.0, missing=True)])
        observation = collector.summarize_minute(self.root, marker)[3]['observations'][0]
        self.assertEqual((observation['value'], observation['value_type']), ('missing', 'text'))
        self.assertEqual(observation['context']['finite_api_report_statistics']['count'], 0)
        (self.root / 'other').mkdir()
        journal = collector.MinuteJournal(self.root / 'other', metadata(), self.fence)
        value = event(1, float('nan')); journal.append_batch([(value, collector.encoded(value))])
        item = collector.summarize_minute(self.root / 'other', journal.seal())[3]['observations'][0]
        self.assertEqual(item['value'], 'nan'); self.assertIn('nonfinite_state', item['flags'])

    def test_minute_rollover_and_bounded_inbox(self):
        journal = self.journal(); first, second = event(), event(2, 73, minute='2026-01-02T03:05:00+00:00')
        sealed = journal.append_batch([(first, collector.encoded(first)), (second, collector.encoded(second))])
        self.assertEqual(len(sealed), 1); self.assertIsNotNone(journal.seal())
        queue = collector.BoundedInbox(max_events=1)
        queue.put(first)
        with self.assertRaises(OverflowError): queue.put(second)
        self.assertEqual(len(queue.drain()), 1); self.assertEqual(queue.byte_count, 0)

    def test_idle_minute_is_sealed_without_fabricating_new_reports(self):
        journal = self.journal(); item = event(initial=True)
        journal.append_batch([(item, collector.encoded(item))])
        marker = journal.seal_elapsed('2026-01-02T03:05:01+00:00')
        self.assertIsNotNone(marker)
        observation = collector.summarize_minute(self.root, marker)[3]['observations'][0]
        self.assertEqual(observation['context']['api_report_count'], 1)
        self.assertIn('last_report_is_initial_or_reconnect_state', observation['flags'])

    def test_fence_or_nas_failure_stops_without_import_or_local_fallback(self):
        journal = self.journal(); self.fence.side_effect = RuntimeError('synthetic lease lost')
        with self.assertRaises(RuntimeError): journal.append_batch([(event(), collector.encoded(event()))])
        self.assertIsNone(journal.handle)
        self.fence.side_effect = None
        with patch.object(collector.os, 'fsync', side_effect=OSError('synthetic NAS loss')):
            with self.assertRaises(OSError):
                journal.append_batch([(event(), collector.encoded(event()))])
        journal.close_partial()
        self.assertFalse(list(self.root.rglob('*.sqlite3')))

    def test_daily_shard_has_compact_manifest_and_replay_is_idempotent(self):
        marker = self.seal([event(1, 71), event(2, 73)])
        marker_raw = marker.read_bytes(); writer = collector.DayShardWriter(self.root, self.fence)
        try:
            result = writer.import_minute(marker); self.assertEqual(result['new_observations'], 1)
            self.assertFalse(marker.exists())
            marker.write_bytes(marker_raw)
            self.assertEqual(writer.import_minute(marker)['status'], 'already_imported')
            self.assertEqual(writer.connection.execute('SELECT count(*) FROM observations').fetchone()[0], 1)
            source = writer.connection.execute('SELECT original_bytes FROM sources').fetchone()[0]
            self.assertNotIn(b'"monotonic_ns"', source)
            self.assertIn(b'"sha256"', source)
        finally: writer.close()
        self.assertTrue((self.root / 'daily/2026-01-02.sqlite3').exists())

    def test_lease_loss_during_snapshot_cannot_publish_or_ack_the_new_minute(self):
        owned = True
        def fence():
            if not owned: raise RuntimeError('synthetic lease expired during snapshot fsync')
        journal = collector.MinuteJournal(self.root, metadata(), fence)
        first = event(); journal.append_batch([(first, collector.encoded(first))]); first_marker = journal.seal()
        writer = collector.DayShardWriter(self.root, fence)
        try:
            writer.import_minute(first_marker)
            database = self.root / 'daily/2026-01-02.sqlite3'; before = database.read_bytes()
            second = event(2, 75, minute='2026-01-02T03:05:00+00:00')
            journal.append_batch([(second, collector.encoded(second))]); second_marker = journal.seal()
            original_snapshot = store._save_snapshot
            def slow_snapshot(path, payload, before_publish=None):
                def expired_publication():
                    nonlocal owned
                    owned = False
                    return before_publish()
                return original_snapshot(path, payload, before_publish=expired_publication)
            with patch.object(store, '_save_snapshot', side_effect=slow_snapshot):
                with self.assertRaises(RuntimeError): writer.import_minute(second_marker)
            self.assertEqual(database.read_bytes(), before)
            self.assertEqual(writer.connection.execute('SELECT count(*) FROM observations').fetchone()[0], 1)
            self.assertTrue(second_marker.exists())
        finally: writer.close()

    def test_restart_recovers_complete_prefix_without_altering_partial_original(self):
        journal = self.journal(); item = event(); journal.append_batch([(item, collector.encoded(item))])
        partial = journal.partial; journal.close_partial(); original = partial.read_bytes()
        with partial.open('ab') as output: output.write(b'{"partial')
        preserved = partial.read_bytes()
        writer = collector.DayShardWriter(self.root, self.fence)
        try:
            self.assertEqual(writer.replay_pending(), 1)
            self.assertEqual(partial.read_bytes(), preserved)
            row = writer.connection.execute('SELECT flags_json FROM observations').fetchone()
            self.assertIn('recovered_after_interruption', row[0])
        finally: writer.close()

    def test_daily_rollover_closes_previous_writer_and_recovery_hook_is_scoped(self):
        journal = self.journal()
        first, second = event(minute='2026-01-02T23:59:01+00:00'), event(2, 74, minute='2026-01-03T00:00:01+00:00')
        markers = journal.append_batch([(first, collector.encoded(first)), (second, collector.encoded(second))])
        markers.append(journal.seal()); recover = Mock()
        writer = collector.DayShardWriter(self.root, self.fence, before_open=recover)
        try:
            for marker in markers: writer.import_minute(marker)
            self.assertEqual(recover.call_count, 2)
            for call in recover.call_args_list:
                self.assertEqual(call.args[0].parent, self.root / 'daily')
            self.assertFalse((self.root / 'daily/2026-01-02.sqlite3.writer-lock').exists())
            self.assertTrue((self.root / 'daily/2026-01-03.sqlite3.writer-lock').exists())
        finally: writer.close()

    def test_injected_recovery_failure_preserves_pending_raw_without_opening_db(self):
        marker = self.seal([event()]); factory = Mock()
        writer = collector.DayShardWriter(self.root, self.fence,
            before_open=Mock(side_effect=RuntimeError('synthetic lifetime lock missing')), writer_factory=factory)
        with self.assertRaises(RuntimeError): writer.import_minute(marker)
        factory.assert_not_called(); self.assertTrue(marker.exists())

    def test_oversized_daily_shard_is_not_loaded_into_ram_and_raw_stays_pending(self):
        marker = self.seal([event()]); daily = self.root / 'daily'; daily.mkdir()
        shard = daily / '2026-01-02.sqlite3'
        with shard.open('wb') as output: output.truncate(collector.MAX_SHARD_BYTES + 1)
        factory = Mock(); writer = collector.DayShardWriter(self.root, self.fence, writer_factory=factory)
        with self.assertRaises(ValueError): writer.import_minute(marker)
        factory.assert_not_called(); self.assertTrue(marker.exists())

    def test_orphan_intent_is_a_durable_gap_not_an_endless_replay_or_zero(self):
        pending = self.root / 'pending'; pending.mkdir()
        marker = pending / 'synthetic-orphan.json'
        marker.write_bytes(collector.encoded({'schema': collector.SCHEMA, 'raw': 'raw/missing.jsonl', 'partial': 'raw/missing.jsonl.partial'}))
        writer = collector.DayShardWriter(self.root, self.fence)
        self.assertEqual(writer.replay_pending(), 1)
        self.assertEqual(writer.gaps, 1); self.assertIsNone(writer.connection)
        self.assertTrue((self.root / 'gaps/synthetic-orphan.json').exists()); self.assertFalse(marker.exists())

    def test_references_cannot_escape_or_redirect_to_another_device(self):
        for reference in ('../elsewhere', '/outside', 'C:/outside', '..\\outside'):
            with self.subTest(reference=reference), self.assertRaises(ValueError):
                collector.relative_path(self.root, reference)


class ConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_identity_failure_stops_before_subscription_and_encryption_never_falls_back(self):
        client = Mock(); client.connect = AsyncMock(); client.device_info = AsyncMock(return_value={'name': 'wrong'})
        factory = Mock(return_value=client)
        with tempfile.TemporaryDirectory(prefix='synthetic-radar-connection-') as temporary, \
             patch.object(collector, 'require_nas_path', side_effect=lambda path: Path(path).resolve()):
            with self.assertRaises(ValueError):
                await collector.capture_connection(profile(), device_dir=Path(temporary), assert_owner=lambda: None,
                    stop_event=asyncio.Event(), client_factory=factory, runtime_check=lambda: None)
        self.assertEqual(factory.call_count, 1)
        self.assertEqual(factory.call_args.kwargs['noise_psk'], profile()['api_noise_psk'])
        self.assertFalse(factory.call_args.kwargs['provide_time'])
        client.subscribe_states.assert_not_called(); client.force_disconnect.assert_called_once()

    async def test_explicit_plaintext_subscription_records_before_one_minute_import(self):
        stop = asyncio.Event(); client = Mock(); client.connect = AsyncMock()
        client.device_info = AsyncMock(return_value={'name': 'synthetic-radar', 'mac_address': 'aabbccddeeff'})
        client.list_entities_services = AsyncMock(return_value=([SensorInfo()], []))
        def subscribe(callback): callback(SensorState()); callback(SensorState(state=0.0)); stop.set()
        client.subscribe_states.side_effect = subscribe
        plain = profile(connection_mode='plaintext-lan-capture', api_noise_psk='', plaintext_capture_allowed=True)
        progress = []
        with tempfile.TemporaryDirectory(prefix='synthetic-radar-plain-') as temporary, \
             patch.object(collector, 'require_nas_path', side_effect=lambda path: Path(path).resolve()), \
             patch.object(store, 'require_nas_path', side_effect=lambda path: Path(path).resolve()), \
             patch.object(store, 'require_nas_source', side_effect=lambda path: Path(path).resolve()):
            root = Path(temporary)
            result = await collector.capture_connection(plain, device_dir=root, assert_owner=lambda: None,
                stop_event=stop, client_factory=Mock(return_value=client), runtime_check=lambda: None,
                progress=lambda **counts: progress.append(counts))
            self.assertEqual(result['raw_states_received'], 2)
            self.assertEqual(len(list((root / 'raw').rglob('*.jsonl'))), 1)
            self.assertEqual(len(list((root / 'daily').glob('*.sqlite3'))), 1)
            self.assertFalse(list((root / 'pending').glob('*.json')))
            self.assertEqual(progress[-1]['durable_reports'], 2)
            self.assertEqual(progress[-1]['minute_imports'], 1)
            self.assertEqual(set(progress[-1]), {'state', 'durable_reports', 'minute_imports', 'capture_gaps'})
            self.assertNotIn('aabbccddeeff', json.dumps(progress)); self.assertNotIn('bpm', json.dumps(progress))

    async def test_inbox_overflow_disconnects_and_records_gap_after_preserving_accepted_reports(self):
        client = Mock(); client.connect = AsyncMock()
        client.device_info = AsyncMock(return_value={'name': 'synthetic-radar', 'mac_address': 'aabbccddeeff'})
        client.list_entities_services = AsyncMock(return_value=([SensorInfo()], []))
        def subscribe(callback):
            for _ in range(514): callback(SensorState())
        client.subscribe_states.side_effect = subscribe
        with tempfile.TemporaryDirectory(prefix='synthetic-radar-overflow-') as temporary, \
             patch.object(collector, 'require_nas_path', side_effect=lambda path: Path(path).resolve()), \
             patch.object(store, 'require_nas_path', side_effect=lambda path: Path(path).resolve()), \
             patch.object(store, 'require_nas_source', side_effect=lambda path: Path(path).resolve()):
            root = Path(temporary)
            with self.assertRaises(OverflowError):
                await collector.capture_connection(profile(), device_dir=root, assert_owner=lambda: None,
                    stop_event=asyncio.Event(), client_factory=Mock(return_value=client), runtime_check=lambda: None)
            gaps = list((root / 'gaps').glob('*-inbox.json')); self.assertEqual(len(gaps), 1)
            self.assertEqual(json.loads(gaps[0].read_bytes())['unpreserved_report_count_at_least'], 2)
            self.assertEqual(len(list((root / 'raw').rglob('*.jsonl'))), 1)
        self.assertGreater(client.force_disconnect.call_count, 0)

    async def test_runtime_or_ownership_failure_prevents_client_construction(self):
        factory = Mock()
        for argument in ('runtime_check', 'assert_owner'):
            options = {'runtime_check': lambda: None, 'assert_owner': lambda: None}
            options[argument] = Mock(side_effect=RuntimeError('synthetic guard rejected'))
            with self.assertRaises(RuntimeError):
                await collector.capture_connection(profile(), stop_event=asyncio.Event(), client_factory=factory, **options)
        factory.assert_not_called()


if __name__ == '__main__': unittest.main()
