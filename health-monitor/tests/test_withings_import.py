"""Synthetic checks for exact values, source identity and device-clock evidence."""

from contextlib import ExitStack, closing
from datetime import datetime, timezone
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from healthdb import store, withings_import
from healthdb.withings_import import metadata, parse_capture, prior_clock_anchor
from healthdb.withings_session import frame, tlv


EPOCH = 1767225600
ADDRESS = '00:00:00:00:00:01'


def capture(*groups, received=EPOCH + 10):
    payload = b''
    for uid, epoch, value, kind, exponent in groups:
        meta = struct.pack('>IBBIIIBI', uid, 0, 3, 0, 0, 0, 0, epoch)
        payload += tlv(278, meta) + tlv(299, b'\x00') + tlv(279, struct.pack('>iHh', value, kind, exponent))
    payload += tlv(256)
    return {'started_at': datetime.fromtimestamp(received, timezone.utc).isoformat(),
            'stored_capture_frames': [frame(271, payload).hex()]}


class WeightImportTests(unittest.TestCase):
    def test_idle_clock_repair_retains_original_bytes_and_before_state_and_remains_deduplicated(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as mocks:
            for name in ('require_nas_path', 'require_nas_source'):
                mocks.enter_context(patch.object(store, name, side_effect=Path))
            path = Path(directory)/'synthetic.sqlite3'
            with closing(store.connect(path)) as connection:
                document = capture((1, EPOCH, 71234, 1, -3))
                document['started_at'] = datetime.fromtimestamp(EPOCH-7200, timezone.utc).isoformat()
                document['advertised_at'] = datetime.fromtimestamp(EPOCH+5, timezone.utc).isoformat()
                old_document = dict(document);old_document.pop('advertised_at')
                old = parse_capture(old_document, address=ADDRESS, clock_anchor=EPOCH-8000)
                fixed = parse_capture(document, address=ADDRESS, clock_anchor=EPOCH-8000)
                raw = json.dumps(document).encode()
                store.import_parsed(connection, path, raw, 'synthetic', 'synthetic', old)
                with connection:
                    changed = withings_import.repair_idle_clock_validation(connection, 'synthetic', raw, document, fixed)
                self.assertEqual(changed, 1)
                self.assertEqual(connection.execute('SELECT original_bytes FROM sources').fetchone()[0], raw)
                before = json.loads(connection.execute('SELECT before_json FROM observation_corrections').fetchone()[0])
                self.assertIsNone(before['measured_at'])
                self.assertIn('device_clock_unverified', json.loads(before['flags_json']))
                current = connection.execute('SELECT * FROM observations').fetchone()
                self.assertEqual(current['measured_at'], fixed['observations'][0]['measured_at'])
                self.assertEqual(current['context_json'], before['context_json'])
                self.assertEqual(current['original_value'], before['original_value'])
                self.assertEqual(withings_import.repair_idle_clock_validation(connection, 'synthetic', raw, document, fixed), 0)
                reread = store.import_parsed(connection, path, raw+b' ', 'synthetic', 'synthetic', fixed)
                self.assertEqual(reread['new_observations'], 0)
                self.assertEqual(reread['linked_observations'], 1)

    def test_hours_of_idle_scanning_do_not_invalidate_a_new_weigh_in(self):
        document = capture((1, EPOCH, 71234, 1, -3))
        document['started_at'] = datetime.fromtimestamp(EPOCH-7200, timezone.utc).isoformat()
        document['advertised_at'] = datetime.fromtimestamp(EPOCH+5, timezone.utc).isoformat()
        result = parse_capture(document, address=ADDRESS, clock_anchor=EPOCH-8000)
        self.assertIsNotNone(result['observations'][0]['measured_at'])
        self.assertNotIn('device_clock_unverified', result['observations'][0]['flags'])

    def test_advertisement_does_not_validate_a_genuinely_future_clock(self):
        document = capture((1, EPOCH+7200, 71234, 1, -3))
        document['advertised_at'] = datetime.fromtimestamp(EPOCH+5, timezone.utc).isoformat()
        result = parse_capture(document, address=ADDRESS, clock_anchor=EPOCH-8000)
        self.assertIsNone(result['observations'][0]['measured_at'])

    def test_reconnect_imports_backlog_after_ack_disconnect_and_deduplicates_old_reading(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as mocks:
            root = Path(directory)
            database = root / 'health.sqlite3'
            discovery = root / 'devices' / 'discovery'
            discovery.mkdir(parents=True)
            (root / 'backups').mkdir()
            (root / 'devices' / 'withings-scale.json').write_text(json.dumps({'address': ADDRESS}))
            for module in (store, withings_import):
                mocks.enter_context(patch.object(module, 'require_nas_path', side_effect=Path))
            mocks.enter_context(patch.object(store, 'require_nas_source', side_effect=Path))
            mocks.enter_context(patch.object(withings_import, 'data_root', return_value=root))
            mocks.enter_context(patch.object(withings_import, 'default_database', return_value=database))
            store.connect(database).close()
            anchor = {'status': 'setup_complete', 'stage': 'finished', 'clock_sync': {'utc_epoch': EPOCH-60},
                      'started_at': datetime.fromtimestamp(EPOCH-60, timezone.utc).isoformat()}
            (discovery / 'withings-probe-anchor.json').write_text(json.dumps(anchor))
            first = capture((1, EPOCH, 71234, 1, -3))
            first.update(status='capture_complete', stage='finished')
            (discovery / 'withings-probe-one.json').write_text(json.dumps(first))
            self.assertEqual(withings_import.import_captures()['new_observations'], 1)
            # Complete NAS download; peer disconnects before sync acknowledgement.
            second = capture((1, EPOCH, 71234, 1, -3), (2, EPOCH+30, 71123, 1, -3), received=EPOCH+40)
            second.update(status='worker_timeout', stage='capture_durable_before_acknowledgement',
                          buffered_capture_complete=True, buffered_capture_durable=True)
            (discovery / 'withings-probe-two.json').write_text(json.dumps(second))
            result = withings_import.import_captures()
            self.assertEqual(result['new_observations'], 1)
            self.assertEqual(result['linked_observations'], 1)
            self.assertEqual(result['failed_captures'], 0)
            self.assertEqual(withings_import.import_captures()['captures_imported'], 0)
            with closing(store.read_only(database)) as connection:
                self.assertEqual(connection.execute('SELECT count(*) FROM observations').fetchone()[0], 2)
                self.assertEqual(connection.execute('SELECT count(*) FROM evidence').fetchone()[0], 3)

    def test_exact_decimal_and_unrecognised_source_user_are_preserved(self):
        result = parse_capture(capture((1, EPOCH, 71234, 1, -3)), address=ADDRESS, clock_anchor=EPOCH - 60)
        observation = result['observations'][0]
        self.assertEqual(observation['value'], '71.234')
        self.assertEqual(observation['unit'], 'kg')
        self.assertEqual(observation['measured_at'], '2026-01-01T00:00:00+00:00')
        self.assertEqual(observation['context']['wire_metadata']['user_ids'], [0, 0, 0])
        self.assertIn('device_user_unrecognised', observation['flags'])

    def test_missing_clock_evidence_does_not_invent_a_measurement_time(self):
        result = parse_capture(capture((1, EPOCH, 71234, 1, -3)), address=ADDRESS)
        self.assertIsNone(result['observations'][0]['measured_at'])
        self.assertEqual(result['observations'][0]['context']['wire_metadata']['device_epoch'], EPOCH)

    def test_repeated_values_at_distinct_record_ids_are_kept(self):
        result = parse_capture(capture((1, EPOCH, 71234, 1, -3), (2, EPOCH, 71234, 1, -3)),
                               address=ADDRESS, clock_anchor=EPOCH - 60)
        self.assertEqual(len(result['observations']), 2)
        self.assertNotEqual(*[row['record_id'] for row in result['observations']])

    def test_rereading_a_stored_record_keeps_identical_observation_fields(self):
        before = parse_capture(capture((1, EPOCH, 71234, 1, -3)), address=ADDRESS, clock_anchor=EPOCH - 60)
        after = parse_capture(capture((1, EPOCH, 71234, 1, -3), received=EPOCH + 30),
                              address=ADDRESS, clock_anchor=EPOCH - 20)
        self.assertEqual(before['observations'], after['observations'])

    def test_unmapped_wire_type_never_becomes_zero_or_a_guessed_metric(self):
        result = parse_capture(capture((1, EPOCH, 123, 9999, -2)), address=ADDRESS)
        self.assertEqual(result['observations'], [])
        self.assertEqual(result['issues'][0]['code'], 'unmapped_withings_value')

    def test_later_clock_sync_keeps_an_older_stored_reading_unchanged(self):
        original = capture((1, EPOCH, 71234, 1, -3))
        reread = capture((1, EPOCH, 71234, 1, -3), received=EPOCH + 100)
        start = lambda value: datetime.fromtimestamp(value, timezone.utc).isoformat()
        anchors = [(start(EPOCH - 60), EPOCH - 60), (start(EPOCH + 50), EPOCH + 50)]
        before = parse_capture(original, address=ADDRESS, clock_anchor=prior_clock_anchor(anchors, original['started_at']))
        after = parse_capture(reread, address=ADDRESS, clock_anchor=prior_clock_anchor(anchors, reread['started_at']))
        self.assertEqual(before['observations'], after['observations'])
        self.assertIsNotNone(after['observations'][0]['measured_at'])

    def test_old_metadata_layout_is_distinguished_from_counted_array(self):
        old = struct.pack('>IBIBI', 7, 1, 1234, 0, EPOCH)
        self.assertEqual(metadata(old)['user_ids'], [1234])
        with self.assertRaises(ValueError):
            metadata(old[:-1])
