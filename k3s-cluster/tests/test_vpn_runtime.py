"""Synthetic runtime checks; no privileged operations or real network state."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
try:
    import fcntl
except ImportError:
    # Native Windows can validate pure helpers; runtime itself is Linux-only.
    import types
    sys.modules['fcntl'] = types.SimpleNamespace()
spec = importlib.util.spec_from_file_location('vpn_runtime', TOOLS / 'vpn_runtime.py')
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


def fixture():
    return {
        'uplink_interface': 'eno1', 'lan_ipv4_cidrs': ['192.168.50.0/24'],
        'internal_ipv4_cidrs': ['192.168.50.0/24', '10.42.0.0/16', '10.43.0.0/16'],
        'vpn_endpoints': [{'address': '1.1.1.1', 'port': 1194, 'protocol': 'udp'}],
        'update_host_cidr': '10.254.250.1/30', 'update_peer_cidr': '10.254.250.2/30',
        'update_dns': ['192.168.50.1'], 'dns_uid': 991,
        'allowed_ipv6_lan_cidrs': ['fd50::/64'],
    }


def result(stdout='', returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, '')


class RuntimeTests(unittest.TestCase):
    def test_firewall_semantics_ignore_counters_and_handles_but_not_deleted_rules(self):
        before = {'nftables': [{'metainfo': {'version': '1.1'}},
                  {'rule': {'handle': 7, 'expr': [{'counter': {'packets': 0, 'bytes': 0}}, {'reject': None}]}}]}
        after = {'nftables': [{'metainfo': {'version': '1.2'}},
                 {'rule': {'handle': 22, 'expr': [{'counter': {'packets': 300, 'bytes': 500}}, {'reject': None}]}}]}
        self.assertEqual(runtime._nft_semantics(before), runtime._nft_semantics(after))
        after['nftables'].pop()
        self.assertNotEqual(runtime._nft_semantics(before), runtime._nft_semantics(after))

    def test_missing_firewall_receipt_is_not_a_verified_guard(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(runtime, 'STATE', Path(temporary)), patch.object(runtime, 'run') as run:
                self.assertFalse(runtime.firewall_verified({'table_name': 'synthetic'}))
                run.assert_not_called()

    def test_remove_rules_preserves_selectors_instead_of_deleting_priority_only(self):
        config = runtime.validate_config(fixture())
        with patch.object(runtime, 'run', return_value=result(returncode=2)) as run:
            runtime.remove_rules(config)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertTrue(commands)
        for command in commands:
            self.assertIn('del', command)
            self.assertTrue('to' in command or 'fwmark' in command or 'lookup' in command or 'prohibit' in command)
        self.assertTrue(any('10.254.250.0/30' in c for c in commands))

    def test_rule_matches_rejects_restricted_source_and_wrong_mark_mask(self):
        direct = ['ip', 'rule', 'add', 'priority', '18004', 'fwmark', '0x10000000/0x10000000', 'lookup', 'main']
        actual = {'priority': 18004, 'fwmark': 268435456, 'fwmask': 268435456, 'table': 254, 'src': 'all'}
        self.assertTrue(runtime._rule_matches(direct, actual))
        self.assertFalse(runtime._rule_matches(direct, {**actual, 'src': '192.168.50.1/32'}))
        self.assertFalse(runtime._rule_matches(direct, {**actual, 'fwmask': 0xffffffff}))

    def test_iproute_split_destination_prefix_schema(self):
        command = ['ip', 'rule', 'add', 'priority', '18001', 'to', '10.42.0.0/16', 'lookup', 'main']
        actual = {'priority': 18001, 'src': 'all', 'dst': '10.42.0.0', 'dstlen': 16, 'table': 'main'}
        self.assertTrue(runtime._rule_matches(command, actual))
        self.assertFalse(runtime._rule_matches(command, {**actual, 'dstlen': 24}))
        command = ['ip', '-6', 'rule', 'add', 'priority', '18001', 'to', 'fe80::/10', 'lookup', 'main']
        self.assertTrue(runtime._rule_matches(command, {**actual, 'dst': 'fe80::', 'dstlen': 10}))

    def test_missing_permanent_unreachable_route_is_not_enforced(self):
        with patch.object(runtime, 'run', return_value=result('[]')):
            self.assertFalse(runtime.routing_verified(runtime.validate_config(fixture())))

    def test_complete_kernel_rule_set_verifies_and_missing_namespace_return_does_not(self):
        config = runtime.validate_config(fixture())
        by_family = {4: [], 6: []}
        for command in runtime.render_policy_routes(config):
            if 'priority' not in command:
                continue
            row = {'priority': int(command[command.index('priority') + 1]), 'src': 'all'}
            if 'to' in command:
                row['dst'] = command[command.index('to') + 1]
            if 'fwmark' in command:
                mark, mask = command[command.index('fwmark') + 1].split('/')
                row.update(fwmark=mark, fwmask=mask)
            if 'lookup' in command:
                row['table'] = command[command.index('lookup') + 1]
            else:
                row['action'] = 'prohibit'
            by_family[6 if '-6' in command else 4].append(row)

        def kernel(command, **kwargs):
            if 'route' in command:
                return result(json.dumps([{'type': 'unreachable', 'dst': 'default', 'metric': 32760}]))
            return result(json.dumps(by_family[6 if '-6' in command else 4]))

        with patch.object(runtime, 'run', side_effect=kernel):
            self.assertTrue(runtime.routing_verified(config))
            by_family[4] = [row for row in by_family[4] if row.get('dst') != '10.254.250.0/30']
            self.assertFalse(runtime.routing_verified(config))

    def test_boot_guard_does_not_require_uplink_to_exist(self):
        config = runtime.validate_config(fixture())
        with patch.object(runtime, 'firewall'), patch.object(runtime, 'atomic'), \
             patch.object(runtime, 'remove_rules'), patch.object(runtime, 'forwarding'), \
             patch.object(runtime.Path, 'exists', return_value=False), \
             patch.object(runtime, 'run', return_value=result()) as run:
            runtime.guard(config)
        commands = [call.args[0] for call in run.call_args_list]
        settings = [setting for cmd in commands if cmd[0] == 'sysctl' for setting in cmd]
        self.assertIn('net.ipv4.conf.default.rp_filter=2', settings)
        self.assertNotIn('net.ipv4.conf.eno1.rp_filter=2', settings)

    def test_guarded_status_rejects_table_presence_without_verified_routing(self):
        config = runtime.validate_config(fixture())
        with patch.object(runtime, 'firewall_verified', return_value=True), \
             patch.object(runtime, 'routing_verified', return_value=False), \
             patch.object(runtime, 'run', return_value=result(returncode=1)), \
             patch.object(runtime, 'atomic'):
            status = runtime.check_status(config)
        self.assertFalse(status['healthy'])
        self.assertFalse(status['guard_enforced'])

    def test_vpn_forward_accepts_follow_existing_kubernetes_network_policy(self):
        config = runtime.validate_config(fixture())

        def kernel(command, **kwargs):
            return result(returncode=1 if '-C' in command else 0)

        with patch.object(runtime, 'run', side_effect=kernel) as run:
            runtime.forwarding(config)
        commands = [call.args[0] for call in run.call_args_list]
        early = [command for command in commands if '-I' in command]
        tail = [command for command in commands if '-A' in command]
        self.assertEqual(len(early), 2)
        self.assertTrue(all('hvupd0' in command and 'hvpn0' not in command for command in early))
        self.assertEqual(len(tail), 2)
        self.assertTrue(all('hvpn0' in command for command in tail))


if __name__ == '__main__':
    unittest.main()
