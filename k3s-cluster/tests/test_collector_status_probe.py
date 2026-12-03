"""Synthetic collector contract; no real health files, records or devices."""
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

spec = importlib.util.spec_from_file_location('collector_status_probe', Path(__file__).parents[1] / 'tools/collector_status_probe.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def status(**overrides):
    value = {'updated_at': datetime.fromtimestamp(1000, timezone.utc).isoformat(),
             'health': 'ready', 'status': 'listening', 'backlog_pending': False, 'consecutive_failures': 0,
             'last_success_at': '1970-01-01T00:00:01+00:00'}
    value.update(overrides)
    return value


class CollectorStatusTests(unittest.TestCase):
    def test_idle_with_old_measurement_is_healthy_when_publication_is_current(self):
        result = probe.normalise(status(), 1001)
        self.assertTrue(result['healthy'])
        self.assertEqual(result['timestamp'], 1000)

    def test_latched_warning_backlog_or_failure_never_becomes_healthy(self):
        for value in [status(health='needs_attention'), status(status='needs_attention'),
                      status(backlog_pending=True), status(consecutive_failures=1)]:
            with self.subTest(value=value):
                result = probe.normalise(value, 1001)
                self.assertFalse(result['healthy'])
                self.assertTrue(result['needs_attention'])
                self.assertTrue(result['source_fresh'])

    def test_publication_age_and_future_clock_are_not_blessed_by_poll_time(self):
        for now in [900, 1091]:
            result = probe.normalise(status(), now)
            self.assertFalse(result['healthy'])
            self.assertFalse(result['source_fresh'])
            self.assertEqual(result['timestamp'], 1000)

    def test_missing_or_malformed_contract_is_not_healthy(self):
        for value in [{}, [], status(updated_at='bad'), status(updated_at='1970-01-01T00:16:40'),
                      status(backlog_pending='false'), status(consecutive_failures=False)]:
            self.assertFalse(probe.normalise(value, 1001)['healthy'])

    def test_raw_payload_error_and_measurement_fields_are_never_copied(self):
        value = status(error='SYNTHETIC-PRIVATE-ERROR', measurement='SYNTHETIC-MEASUREMENT')
        result = probe.normalise(value, 1001)
        self.assertEqual(set(result), {'timestamp', 'healthy', 'source_fresh', 'needs_attention'})
        self.assertNotIn('SYNTHETIC', json.dumps(result))

    def test_reader_rejects_local_files_and_wrong_health_paths(self):
        with TemporaryDirectory() as directory:
            devices = Path(directory) / 'devices'; devices.mkdir()
            path = devices / 'withings-collector-status.json'; path.write_text(json.dumps(status()))
            with self.assertRaises(ValueError):
                probe.read_status(path)
            self.assertTrue(probe.read_status(path, guard=lambda _: None)['health'] == 'ready')
            with self.assertRaises(ValueError):
                probe.read_status(devices / 'health.sqlite3', guard=lambda _: None)

    def test_reader_rejects_symlink_and_unbounded_file(self):
        with TemporaryDirectory() as directory:
            devices = Path(directory) / 'devices'; devices.mkdir()
            target = Path(directory) / 'synthetic.json'; target.write_text(json.dumps(status()))
            path = devices / 'withings-collector-status.json'; path.symlink_to(target)
            with self.assertRaises(OSError):
                probe.read_status(path, guard=lambda _: None)
            path.unlink(); path.write_text('x' * 65537)
            with self.assertRaises(ValueError):
                probe.read_status(path, guard=lambda _: None)


if __name__ == '__main__':
    unittest.main()
