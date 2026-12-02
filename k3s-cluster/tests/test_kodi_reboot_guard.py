"""Synthetic maintenance decisions; no HTTP, actual reboot, or host API calls."""

import importlib.util
import json
from pathlib import Path
import stat
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("kodi_reboot_guard", Path(__file__).parents[1] / "tools/kodi_reboot_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def config():
    return {"other_api_servers": ["https://voter-a.example.invalid:6443", "https://voter-b.example.invalid:6443"],
            "kodi_url": "http://127.0.0.1:8080/jsonrpc", "kubeconfig": "/synthetic/kubeconfig",
            "kodi_auth": {"username": "synthetic-user", "password": "synthetic-password"},
            "local_node_name": "synthetic-kodi"}


def synthetic_voters():
    return {"items": [{"metadata": {"name": name, "labels": {"node-role.kubernetes.io/etcd": "true"}},
                      "status": {"conditions": [{"type": "EtcdIsVoter", "status": "True"}],
                                 "addresses": [{"type": "InternalIP", "address": address}]}}
                     for name, address in (("synthetic-kodi", "192.0.2.2"),
                                           ("synthetic-a", "192.0.2.1"), ("synthetic-b", "192.0.2.3"))]}


class RebootGuardTests(unittest.TestCase):
    def setUp(self):
        def resolve(host, port, **kwargs):
            address = "192.0.2.1" if host.startswith("voter-a") else "192.0.2.3"
            return [(2, 1, 6, "", (address, port))]
        mocked = patch.object(guard.socket, "getaddrinfo", side_effect=resolve)
        mocked.start()
        self.addCleanup(mocked.stop)

    def runner(self, clock="yes", peer_codes=(0, 0)):
        calls, codes = [], iter(peer_codes)
        def run(command, **kwargs):
            calls.append(command)
            if command[0] == "timedatectl":
                return subprocess.CompletedProcess(command, 0, clock, "")
            if command[0] == "systemctl":
                return subprocess.CompletedProcess(command, 0, "", "")
            if "nodes" in command:
                return subprocess.CompletedProcess(command, 0, json.dumps(synthetic_voters()), "")
            return subprocess.CompletedProcess(command, next(codes), "ok", "")
        return calls, run

    def test_no_request_does_not_probe_or_reboot(self):
        def unexpected(*args, **kwargs):
            self.fail("No checks/actions needed without pending request")
        state, code = guard.attempt(config(), True, run=unexpected, probe=unexpected, requested=lambda: False)
        self.assertEqual((state["status"], code), ("not_needed", 0))

    def test_active_playback_is_deferred_even_in_apply_mode_at_maintenance_time(self):
        calls, run = self.runner()
        state, code = guard.attempt(config(), True, run=run, probe=lambda config: False, requested=lambda: True)
        self.assertEqual((state["reason"], code), ("playback_active", 10))
        self.assertFalse(any(command[0] == "systemctl" for command in calls))

    def test_missing_clock_sync_prevents_reboot(self):
        calls, run = self.runner(clock="no")
        state, code = guard.attempt(config(), True, run=run, probe=lambda config: True, requested=lambda: True)
        self.assertEqual((state["reason"], code), ("clock_not_synchronized", 10))
        self.assertEqual(len(calls), 1)

    def test_either_other_voter_failure_blocks_reboot_and_both_are_checked(self):
        calls, run = self.runner(peer_codes=(0, 1))
        state, code = guard.attempt(config(), True, run=run, probe=lambda config: True, requested=lambda: True)
        self.assertEqual((state["reason"], code), ("other_voters_not_ready", 10))
        self.assertEqual(sum("--raw=/readyz" in command for command in calls), 2)
        self.assertFalse(any(command[0] == "systemctl" for command in calls))

    def test_new_playback_during_api_checks_blocks_reboot(self):
        calls, run = self.runner()
        idle = iter((True, False))
        state, code = guard.attempt(config(), True, run=run, probe=lambda config: next(idle), requested=lambda: True)
        self.assertEqual((state["reason"], code), ("playback_active", 10))
        self.assertFalse(any(command[0] == "systemctl" for command in calls))

    def test_uncertain_kodi_response_never_reboots(self):
        calls, run = self.runner()
        def unavailable(config):
            raise OSError("synthetic unavailable endpoint")
        state, code = guard.attempt(config(), True, run=run, probe=unavailable, requested=lambda: True)
        self.assertEqual((state["reason"], code), ("kodi_unavailable", 10))
        self.assertFalse(any(command[0] == "systemctl" for command in calls))

    def test_default_check_reports_ready_without_mutation(self):
        calls, run = self.runner()
        state, code = guard.attempt(config(), run=run, probe=lambda config: True, requested=lambda: True)
        self.assertEqual((state["status"], code), ("ready", 0))
        self.assertFalse(any(command[0] == "systemctl" for command in calls))

    def test_apply_reboots_only_after_all_guards_and_request_recheck(self):
        calls, run = self.runner()
        requests = []
        def requested():
            requests.append(True)
            return True
        state, code = guard.attempt(config(), True, run=run, probe=lambda config: True, requested=requested)
        self.assertEqual((state["status"], code), ("reboot_requested", 0))
        self.assertEqual(len(requests), 2)
        self.assertEqual(calls[-1], ["systemctl", "reboot"])

    def test_failed_pre_reboot_state_write_prevents_reboot(self):
        calls, run = self.runner()
        def unavailable(state):
            raise OSError("synthetic state storage unavailable")
        with self.assertRaises(OSError):
            guard.attempt(config(), True, run=run, probe=lambda config: True,
                          requested=lambda: True, before_reboot=unavailable)
        self.assertFalse(any(command[0] == "systemctl" for command in calls))

    def test_cleared_request_prevents_reboot_after_guard_checks(self):
        calls, run = self.runner()
        requested = iter((True, False))
        state, code = guard.attempt(config(), True, run=run, probe=lambda config: True,
                                   requested=lambda: next(requested))
        self.assertEqual((state["reason"], code), ("request_cleared", 0))
        self.assertFalse(any(command[0] == "systemctl" for command in calls))

    def test_configuration_rejects_duplicate_voters_and_remote_kodi_credentials(self):
        for change in ({"other_api_servers": ["https://same.invalid:6443", "https://same.invalid:6444"]},
                       {"other_api_servers": ["https://127.0.0.1:6443", "https://other.invalid:6443"]},
                       {"kodi_url": "http://remote.example.invalid/jsonrpc"},
                       {"kodi_url": "http://user:password@127.0.0.1/jsonrpc"}):
            with self.subTest(change=change), self.assertRaises(guard.GuardError):
                guard.validate_config(dict(config(), **change))

    def test_explicit_request_marker_requires_root_regular_nonwritable_file(self):
        for info in (SimpleNamespace(st_uid=1000, st_mode=stat.S_IFREG | 0o600),
                     SimpleNamespace(st_uid=0, st_mode=stat.S_IFLNK | 0o777),
                     SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o666)):
            self.assertFalse(guard.valid_marker(info))
        self.assertTrue(guard.valid_marker(SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o644)))

    def test_two_dns_aliases_of_one_voter_cannot_approve_reboot(self):
        calls, run = self.runner()
        same = lambda host, port, **kwargs: [(2, 1, 6, "", ("192.0.2.1", port))]
        with patch.object(guard.socket, "getaddrinfo", side_effect=same):
            state, code = guard.attempt(config(), True, run=run, probe=lambda config: True, requested=lambda: True)
        self.assertEqual((state["reason"], code), ("other_voter_identity_uncertain", 10))
        self.assertFalse(any(command[0] == "systemctl" for command in calls))

    def test_this_nodes_dns_alias_cannot_count_as_another_voter(self):
        calls, run = self.runner()
        self_address = lambda host, port, **kwargs: [(2, 1, 6, "", ("192.0.2.2", port))]
        with patch.object(guard.socket, "getaddrinfo", side_effect=self_address):
            state, code = guard.attempt(config(), True, run=run, probe=lambda config: True, requested=lambda: True)
        self.assertEqual((state["reason"], code), ("other_voter_identity_uncertain", 10))
        self.assertFalse(any(command[0] == "systemctl" for command in calls))


class KodiResponseTests(unittest.TestCase):
    def response(self, payload):
        response = SimpleNamespace(status=200, read=lambda size: json.dumps(payload).encode())
        context = unittest.mock.MagicMock()
        context.__enter__.return_value = response
        return context

    def test_only_explicit_empty_active_players_is_idle(self):
        for payload, expected in (({"jsonrpc": "2.0", "id": 1, "result": []}, True),
                                  ({"jsonrpc": "2.0", "id": 1, "result": [{"playerid": 1}]}, False)):
            opener = SimpleNamespace(open=lambda *args, **kwargs: self.response(payload))
            with patch.object(guard, "build_opener", return_value=opener):
                self.assertEqual(guard.kodi_idle(config()), expected)
        for payload in ({"result": []}, {"jsonrpc": "2.0", "id": 1, "result": None},
                        {"jsonrpc": "2.0", "id": 1, "error": {"code": -1}}):
            opener = SimpleNamespace(open=lambda *args, **kwargs: self.response(payload))
            with patch.object(guard, "build_opener", return_value=opener), self.assertRaises(guard.GuardError):
                guard.kodi_idle(config())


if __name__ == "__main__":
    unittest.main()
