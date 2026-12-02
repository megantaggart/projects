"""Synthetic fail-closed tests for a NAS-first, non-deleting setup exchange."""

import asyncio
import struct
import unittest

from healthdb.withings_session import finish_setup, capture_measurements, frame, tlv


class SetupTests(unittest.IsolatedAsyncioTestCase):
    async def test_partial_backlog_never_acknowledges_sync(self):
        calls, record = [], {}
        async def exchange(command, payload=b'', **kwargs):
            calls.append(command)
            if payload == tlv(276, b'\x01\x00'):
                return [frame(271, tlv(278, b'one') + tlv(256))]
            return [frame(271, tlv(277, struct.pack('>hib', 2, 1234, 0)))]
        with self.assertRaises(ValueError):
            await capture_measurements(exchange, record, lambda stage: None)
        self.assertEqual(record['buffered_measurements_received'], 1)
        self.assertTrue(record['stored_capture_frames'])
        self.assertNotIn(277, calls)
        self.assertFalse(record.get('buffered_capture_durable'))

    async def test_async_nas_checkpoint_finishes_before_sync_acknowledgement(self):
        stages, record = [], {}
        async def checkpoint(stage):
            await asyncio.sleep(0)
            stages.append(stage)
        async def exchange(command, payload=b'', **kwargs):
            if command == 277:
                self.assertIn('stored_measurements_preserved', stages)
                self.assertTrue(record['buffered_capture_durable'])
                raise ConnectionError('Synthetic link loss after durable download')
            return [frame(271, tlv(277, struct.pack('>hib', 0, 0, 0)))]
        with self.assertRaises(ConnectionError):
            await capture_measurements(exchange, record, checkpoint)
        self.assertTrue(record['buffered_capture_complete'])
        self.assertTrue(record['buffered_capture_durable'])

    async def test_stored_capture_is_durable_before_clock_or_sync_and_never_deleted(self):
        calls, stages = [], []
        record = {}

        async def exchange(command, payload=b'', **kwargs):
            calls.append((command, payload))
            if command in (1281, 277, 275):
                self.assertIn('stored_measurements_preserved', stages)
                self.assertTrue(record.get('capture_saved_before_clock_sync'))
            if command == 271:
                if payload == tlv(276, b'\x01\x00'):
                    return [frame(271, tlv(278, b'synthetic metadata') + tlv(256))]
                return [frame(271, tlv(277, struct.pack('>hib', 1, 1234, 0)))]
            return [frame(command)]

        await finish_setup(exchange, record, stages.append)
        self.assertEqual(record['status'], 'setup_complete')
        self.assertTrue(record['setup_acknowledged'])
        self.assertTrue(record['stored_capture_frames'])
        self.assertNotIn((271, tlv(276, b'\x02\x00')), calls)
        self.assertLess([c for c, _ in calls].index(277), [c for c, _ in calls].index(275))

    async def test_nas_save_failure_prevents_all_config_and_acknowledgements(self):
        calls = []

        async def exchange(command, payload=b'', **kwargs):
            calls.append(command)
            return [frame(271, tlv(277, struct.pack('>hib', 0, 0, 1)))]

        def checkpoint(stage):
            if stage == 'stored_measurements_preserved':
                raise OSError('Synthetic unavailable NAS')

        with self.assertRaises(OSError):
            await finish_setup(exchange, {}, checkpoint)
        self.assertEqual(calls, [271])

    async def test_wifi_must_be_confirmed_disabled_before_acknowledgement(self):
        calls = []

        async def exchange(command, payload=b'', **kwargs):
            calls.append(command)
            if command == 271:
                return [frame(271, tlv(277, struct.pack('>hib', 0, 0, 1)))]
            return [frame(command)]

        with self.assertRaises(RuntimeError):
            await finish_setup(exchange, {}, lambda stage: None)
        self.assertEqual(calls, [271, 265, 271])

    async def test_truncated_measurement_list_prevents_acknowledgement(self):
        calls = []

        async def exchange(command, payload=b'', **kwargs):
            calls.append(command)
            if payload == tlv(276, b'\x01\x00'):
                return [frame(271, tlv(278, b'synthetic incomplete list'))]
            return [frame(271, tlv(277, struct.pack('>hib', 1, 1234, 0)))]

        with self.assertRaises(ValueError):
            await finish_setup(exchange, {}, lambda stage: None)
        self.assertEqual(calls, [271, 271])
