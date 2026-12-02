"""Synthetic reconnect, sticky failure and worker watchdog regression tests."""

from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from healthdb import withings_collector
from healthdb.withings_collector import completed, failure, listening
from healthdb.withings_probe import worker_stalled
from healthdb.withings_recovery import recovery_due, other_connections
from healthdb.dashboard import collector_status


class ReliabilityTests(unittest.TestCase):
    def test_restart_retains_failure_without_counting_it_as_another_attempt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            discovery = root / 'devices' / 'discovery'
            discovery.mkdir(parents=True)
            state = {'health': 'needs_attention', 'consecutive_failures': 2,
                     'last_success_at': '2026-01-01T01:00:00+00:00', 'last_failure_at': '2026-01-01T02:00:00+00:00'}
            (root/'devices'/'withings-collector-status.json').write_text(json.dumps(state))
            (discovery/'withings-probe-synthetic.json').write_text(json.dumps({
                'status': 'connection_check_failed', 'started_at': state['last_failure_at']}))
            with patch.object(withings_collector, 'require_nas_path', side_effect=Path):
                restored = withings_collector.restore_status(root)
            self.assertEqual(restored['health'], 'needs_attention')
            self.assertEqual(restored['consecutive_failures'], 2)

    def test_active_unrelated_bluetooth_device_prevents_adapter_recovery(self):
        target = '/org/bluez/hci0/dev_00_00_00_00_00_01'
        other = '/org/bluez/hci0/dev_00_00_00_00_00_02'
        connected = {'org.bluez.Device1': {'Connected': SimpleNamespace(value=True)}}
        managed = {target: connected, other: connected, '/org/bluez/hci0': {}}
        self.assertEqual(other_connections(managed, target), [other])
        managed[other]['org.bluez.Device1']['Connected'] = SimpleNamespace(value=False)
        self.assertEqual(other_connections(managed, target), [])

    def test_idle_scanning_and_restarts_cannot_clear_a_failed_sync(self):
        state = {}
        failure(state, {"status": "connection_check_failed", "error_type": "TimeoutError"})
        listening(state, {"stage": "discovering"})
        completed(state, {"status": "not_advertising"}, None)
        self.assertEqual(state["health"], "needs_attention")
        self.assertEqual(state["status"], "needs_attention")
        self.assertTrue(state["backlog_pending"])
        self.assertEqual(state["consecutive_failures"], 1)

    def test_success_requires_complete_session_and_successful_database_import(self):
        state = {}
        failure(state, {"status": "connection_check_failed"})
        completed(state, {"status": "capture_complete"}, {"failed_captures": 1})
        self.assertEqual(state["health"], "needs_attention")
        completed(state, {"status": "connection_check_failed"}, {"failed_captures": 0})
        self.assertEqual(state["health"], "needs_attention")
        completed(state, {"status": "capture_complete"}, {"failed_captures": 0})
        self.assertEqual(state["health"], "ready")
        self.assertEqual(state["consecutive_failures"], 0)
        self.assertFalse(state["backlog_pending"])

    def test_idle_worker_lives_with_heartbeat_but_dead_or_stuck_worker_expires(self):
        iso = lambda epoch: datetime.fromtimestamp(epoch, timezone.utc).isoformat()
        now = 10000
        self.assertFalse(worker_stalled({"updated_at": iso(now-5)}, 0, now))
        self.assertTrue(worker_stalled({"updated_at": iso(now-46)}, 0, now))
        self.assertTrue(worker_stalled({"updated_at": iso(now), "advertised_at": iso(now-181)}, 0, now))
        self.assertFalse(worker_stalled({}, now-40, now))
        self.assertTrue(worker_stalled({}, now-46, now))

    def test_radio_recovery_is_bounded_and_not_triggered_by_one_failure(self):
        self.assertFalse(recovery_due({"consecutive_failures": 1}, 1000))
        self.assertTrue(recovery_due({"consecutive_failures": 2}, 1000))
        self.assertFalse(recovery_due({"consecutive_failures": 9, "last_recovery_epoch": 800}, 1000))

    def test_dashboard_exposes_only_operational_status_and_detects_stale_reader(self):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        result = collector_status({"updated_at": "2025-12-31T23:58:59+00:00", "health": "ready",
                                   "error": "synthetic private identifier", "frames": ["private"]}, now)
        self.assertTrue(result["offline"])
        self.assertNotIn("error", result)
        self.assertNotIn("frames", result)
        self.assertTrue(collector_status({}, now)["offline"])
