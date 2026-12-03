"""Synthetic security invariants for the VPN renderer, not a live network test."""
import copy
import importlib.util
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location("vpn_policy", Path(__file__).parents[1] / "tools" / "vpn_policy.py")
vpn_policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vpn_policy)


def fixture():
    return {
        "uplink_interface": "eno1", "lan_ipv4_cidrs": ["192.168.50.0/24"],
        "internal_ipv4_cidrs": ["192.168.50.0/24", "10.42.0.0/16", "10.43.0.0/16"],
        "vpn_endpoints": [{"address": "1.1.1.1", "port": 1194, "protocol": "udp"}],
        "update_host_cidr": "10.254.250.1/30", "update_peer_cidr": "10.254.250.2/30",
        "update_dns": ["192.168.50.1"], "dns_uid": 991,
        "allowed_ipv6_lan_cidrs": ["fd50::/64"],
    }


class PolicyTests(unittest.TestCase):
    def test_untrusted_identifiers_cannot_inject_nft(self):
        for key in ["table_name", "tunnel_interface", "uplink_interface", "update_namespace"]:
            c = fixture()
            c[key] = 'eth0"; flush ruleset; #'
            with self.subTest(key=key), self.assertRaises(ValueError):
                vpn_policy.render_nft(c)

    def test_no_unrestricted_internal_bypass(self):
        c = fixture()
        c["internal_ipv4_cidrs"].append("0.0.0.0/0")
        with self.assertRaises(ValueError):
            vpn_policy.validate_config(c)

    def test_public_and_non_rfc1918_internal_exemptions_are_rejected(self):
        for cidr in ['1.1.1.0/24', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16', '10.0.0.0/7']:
            c = fixture()
            c['internal_ipv4_cidrs'].append(cidr)
            with self.subTest(cidr=cidr), self.assertRaises(ValueError):
                vpn_policy.validate_config(c)

    def test_namespace_does_not_overlap_cluster_or_lan(self):
        c = fixture()
        c["update_host_cidr"], c["update_peer_cidr"] = "10.42.0.1/30", "10.42.0.2/30"
        with self.assertRaises(ValueError):
            vpn_policy.validate_config(c)

    def test_namespace_requires_usable_distinct_same_subnet_addresses(self):
        for host, peer in [("10.254.250.0/30", "10.254.250.2/30"),
                           ("10.254.250.1/30", "10.254.250.1/30"),
                           ("10.254.250.1/30", "10.254.251.2/30")]:
            c = fixture()
            c["update_host_cidr"], c["update_peer_cidr"] = host, peer
            with self.subTest(host=host, peer=peer), self.assertRaises(ValueError):
                vpn_policy.validate_config(c)

    def test_update_dns_is_internal_only(self):
        c = fixture()
        c["update_dns"] = ["8.8.8.8"]
        with self.assertRaises(ValueError):
            vpn_policy.validate_config(c)

    def test_root_is_not_a_direct_dns_bypass(self):
        c = fixture()
        c["dns_uid"] = 0
        with self.assertRaises(ValueError):
            vpn_policy.validate_config(c)

    def test_vpn_mark_avoids_kubernetes_low_mark_bits(self):
        c = fixture()
        c["direct_mark"] = "0x4000"
        with self.assertRaises(ValueError):
            vpn_policy.validate_config(c)

    def test_global_transport_endpoints_are_numeric_and_valid(self):
        for endpoint in [{"address": "vpn.example", "port": 1194, "protocol": "udp"},
                         {"address": "192.168.50.1", "port": 1194, "protocol": "udp"},
                         {"address": "1.1.1.1", "port": 70000, "protocol": "udp"}]:
            c = fixture()
            c["vpn_endpoints"] = [endpoint]
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                vpn_policy.validate_config(c)

    def test_nft_owns_one_table_and_does_not_flush_other_rules(self):
        output = vpn_policy.render_nft(fixture())
        self.assertTrue(output.startswith("table inet homelab_vpn {"))
        self.assertNotIn("flush ruleset", output)
        self.assertNotIn("ct state established,related accept\n  ip daddr", output)
        self.assertEqual(output.count("counter reject with icmpx type admin-prohibited"), 4)

    def test_update_namespace_has_narrow_direct_exception_and_no_incoming_access(self):
        output = vpn_policy.render_nft(fixture())
        self.assertIn('iifname "hvupd0" ip saddr 10.254.250.2 oifname "eno1" tcp dport { 80, 443 } accept', output)
        self.assertIn('oifname "hvupd0" ip daddr 10.254.250.2 ct state established,related accept', output)
        self.assertIn('oifname "hvupd0" counter reject', output)
        self.assertNotIn('meta skuid 0 accept', output)

    def test_direct_connection_mark_is_saved_and_restored_before_reverse_path_checks(self):
        output = vpn_policy.render_nft(fixture())
        self.assertIn('chain preroute { type filter hook prerouting priority -140;', output)
        self.assertIn('ct mark & 0x10000000 == 0x10000000 meta mark set meta mark | 0x10000000', output)
        self.assertIn('iifname "hvupd0" ip saddr 10.254.250.2 ct mark set ct mark | 0x10000000', output)
        self.assertIn('chain output_mark { type route hook output priority -140;', output)
        self.assertIn('meta mark & 0x10000000 == 0x10000000 ct mark set ct mark | 0x10000000', output)

    def test_tunnel_cannot_introduce_unsolicited_host_lan_or_pod_connections(self):
        output = vpn_policy.render_nft(fixture())
        incoming = output.split(' chain input {')[1].split(' chain output {')[0]
        self.assertIn('iifname "hvpn0" ct state established,related accept', incoming)
        self.assertIn('iifname "hvpn0" counter drop', incoming)
        self.assertLess(incoming.index('ct state established,related accept'), incoming.index('counter drop'))
        forward = output.split(' chain forward {')[1].split(' chain postroute {')[0]
        self.assertLess(forward.index('iifname "hvpn0" counter drop'), forward.index('ip daddr @internal4 accept'))
        self.assertLess(forward.index('iifname "hvpn0" ct state established,related accept'), forward.index('iifname "hvpn0" counter drop'))

    def test_lan_dns_is_guarded_but_cluster_dns_networks_survive(self):
        output = vpn_policy.render_nft(fixture())
        self.assertIn('ip daddr @lan4 udp dport 53 meta skuid != 991 reject', output)
        self.assertIn('ip6 daddr @lan6 udp dport 53 reject', output)
        self.assertIn('10.42.0.0/16', output)
        self.assertIn('10.43.0.0/16', output)
        self.assertIn('ip daddr @internal4 accept', output)

    def test_ipv4_failure_keeps_unreachable_default_and_no_main_fallback(self):
        commands = vpn_policy.render_policy_routes(fixture())
        self.assertEqual(commands[0], ['ip', 'route', 'replace', 'unreachable', 'default', 'metric', '32760', 'table', '51821'])
        default_rule = [cmd for cmd in commands if 'lookup' in cmd and cmd[-1] == '51821']
        self.assertEqual(len(default_rule), 1)
        for cmd in commands:
            if cmd[-1] == 'main':
                self.assertTrue('to' in cmd or 'fwmark' in cmd)
        self.assertIn(['ip', 'rule', 'add', 'priority', '18003', 'to', '10.254.250.0/30', 'lookup', 'main'], commands)

    def test_ipv6_has_prohibit_without_public_tunnel_route(self):
        commands = vpn_policy.render_policy_routes(fixture())
        self.assertIn(['ip', '-6', 'rule', 'add', 'priority', '18003', 'prohibit'], commands)
        self.assertFalse(any(cmd[:3] == ['ip', '-6', 'route'] for cmd in commands))

    def test_tunnel_removal_only_deletes_active_route(self):
        output = vpn_policy.render_tunnel_route(fixture(), healthy=False)
        self.assertEqual(output, ['ip', 'route', 'del', 'default', 'dev', 'hvpn0', 'metric', '100', 'table', '51821'])

    def test_namespace_has_ipv6_disabled_and_no_loopback_dns_dependency(self):
        commands = vpn_policy.render_update_namespace(fixture())
        self.assertIn(['ip', '-n', 'homelab-update', 'route', 'add', 'default', 'via', '10.254.250.1'], commands)
        self.assertIn(['ip', 'netns', 'exec', 'homelab-update', 'sysctl', '-q', '-w', 'net.ipv6.conf.all.disable_ipv6=1'], commands)

    def test_lan_discovery_is_explicit_and_scoped_to_physical_uplink_output(self):
        c = fixture()
        self.assertNotIn('224.0.0.251', vpn_policy.render_nft(c))
        c['allow_lan_discovery'] = True
        output = vpn_policy.render_nft(c)
        self.assertIn('oifname "eno1" ip daddr 224.0.0.251 udp dport 5353 accept', output)
        self.assertIn('oifname "eno1" ip daddr 239.255.255.250 udp dport 1900 accept', output)
        self.assertIn('oifname "eno1" ip6 daddr ff02::fb udp dport 5353 accept', output)
        self.assertNotIn('224.0.0.251', output.split(' chain forward {')[1])
        commands = vpn_policy.render_policy_routes(c)
        self.assertTrue(any('224.0.0.251/32' in command and command[-1] == 'main' for command in commands))
        self.assertTrue(any('239.255.255.250/32' in command and command[-1] == 'main' for command in commands))

    def test_lan_discovery_boolean_cannot_be_misread_from_a_string(self):
        c = fixture()
        c['allow_lan_discovery'] = 'false'
        with self.assertRaises(ValueError):
            vpn_policy.validate_config(c)

    def test_legacy_dns_redirect_exempts_resolver_and_update_namespace(self):
        c = fixture()
        c['dns_redirect_ipv4'] = '192.168.50.20'
        c['lan_dns_allowed_forward_ipv4'] = ['192.168.50.20']
        output = vpn_policy.render_nft(c)
        self.assertIn('chain dns_output { type nat hook output priority -110;', output)
        self.assertIn('ip daddr @update_dns4 udp dport 53 meta skuid != 991 dnat ip to 192.168.50.20:53', output)
        self.assertIn('iifname != "hvupd0" ip daddr @update_dns4 tcp dport 53 dnat ip to 192.168.50.20:53', output)
        self.assertLess(output.index('ip daddr 192.168.50.20 udp dport 53 accept'), output.index('ip daddr @lan4 udp dport 53 meta skuid != 991 reject'))
        self.assertEqual(vpn_policy.render_policy_routes(c), vpn_policy.render_policy_routes(fixture()))

    def test_dns_redirect_cannot_target_public_uncontrolled_or_legacy_upstream(self):
        for target, controlled in [('1.1.1.1', ['1.1.1.1']), ('192.168.50.20', []),
                                   ('192.168.50.1', ['192.168.50.1'])]:
            c = fixture()
            c['dns_redirect_ipv4'], c['lan_dns_allowed_forward_ipv4'] = target, controlled
            with self.subTest(target=target), self.assertRaises(ValueError):
                vpn_policy.render_nft(c)


if __name__ == "__main__":
    unittest.main()
