"""Synthetic tests for a stuck BLE worker and the NAS boundary."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from healthdb import withings_probe
from healthdb import withings_agent
from healthdb.storage import StorageError


class ProbeSupervisorTests(unittest.TestCase):
    def test_stuck_worker_is_killed_and_last_stage_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run_id = "0" * 32
            destination = root / "devices" / "discovery" / ("withings-probe-" + run_id + ".json")
            destination.parent.mkdir(parents=True)
            destination.write_text(json.dumps({"status": "connecting", "stage": "connecting",
                                               "device_info": {}, "frames": []}))
            child = Mock(returncode=-9)
            child.wait.side_effect = [subprocess.TimeoutExpired("synthetic", 81), -9]
            with patch.object(withings_probe, "data_root", return_value=root), \
                 patch.object(withings_probe, "require_nas_path", side_effect=Path), \
                 patch.object(withings_probe.uuid, "uuid4", return_value=Mock(hex=run_id)), \
                 patch.object(withings_probe.subprocess, "Popen", return_value=child) as launch:
                result = withings_probe.supervised_probe(1)
            child.kill.assert_called_once()
            self.assertEqual(child.wait.call_count, 2)
            self.assertEqual(result["status"], "worker_timeout")
            self.assertEqual(result["stage"], "connecting")
            self.assertEqual(json.loads((root / "devices" / "withings-probe.json").read_text()), result)
            command = launch.call_args.args[0]
            self.assertEqual(command[1:3], ["-m", "healthdb.withings_probe"])
            self.assertEqual(launch.call_args.kwargs["stdout"].name, str(destination.with_suffix(".log")))
            self.assertIs(launch.call_args.kwargs["stdout"], launch.call_args.kwargs["stderr"])

    def test_unavailable_nas_prevents_starting_bluetooth(self):
        with patch.object(withings_probe, "data_root", side_effect=StorageError("synthetic unavailable NAS")), \
             patch.object(withings_probe.subprocess, "Popen") as launch:
            with self.assertRaises(StorageError):
                withings_probe.supervised_probe(1)
            launch.assert_not_called()

    def test_timing_update_selects_only_the_scale_link(self):
        responses = [subprocess.CompletedProcess([], 0, stdout=(
            'LE 00:00:00:00:00:01 handle 12 state 1\n'
            'LE 00:00:00:00:00:02 handle 34 state 1\n'), stderr=''),
            subprocess.CompletedProcess([], 0, stdout='', stderr='')]
        with patch.object(withings_probe.subprocess, 'run', side_effect=responses) as run:
            result = withings_probe.adjust_link_timing('00:00:00:00:00:02')
        self.assertEqual(result['status'], 'updated')
        command = run.call_args_list[1].args[0]
        self.assertEqual(command[command.index('--handle') + 1], '34')

    def test_no_matching_link_does_not_change_another_connection(self):
        response = subprocess.CompletedProcess([], 0, stdout='LE 00:00:00:00:00:01 handle 12\n', stderr='')
        with patch.object(withings_probe.subprocess, 'run', return_value=response) as run:
            result = withings_probe.adjust_link_timing('00:00:00:00:00:02')
        self.assertEqual(result['status'], 'active_handle_not_found')
        self.assertEqual(run.call_count, 1)


class PairingStorageTests(unittest.TestCase):
    def test_pairing_rejects_a_service_restarted_since_nas_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'devices').mkdir()
            (root / 'devices' / 'bluetooth-storage-setup.json').write_text(json.dumps({
                'status': 'nas_bluetooth_storage_active', 'service_pid': 123}))
            response = subprocess.CompletedProcess([], 0, stdout='456\n', stderr='')
            with patch.object(withings_agent, 'require_nas_path', side_effect=Path), \
                 patch.object(withings_agent.subprocess, 'run', return_value=response):
                with self.assertRaises(RuntimeError):
                    withings_agent.require_pairing_storage(root)

    def test_pairing_accepts_the_same_verified_running_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'devices').mkdir()
            (root / 'devices' / 'bluetooth-storage-setup.json').write_text(json.dumps({
                'status': 'nas_bluetooth_storage_active', 'service_pid': 123}))
            response = subprocess.CompletedProcess([], 0, stdout='123\n', stderr='')
            with patch.object(withings_agent, 'require_nas_path', side_effect=Path), \
                 patch.object(withings_agent.subprocess, 'run', return_value=response):
                withings_agent.require_pairing_storage(root)


if __name__ == "__main__":
    unittest.main()
