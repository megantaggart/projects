"""Synthetic profiles only; no real provider certificates, names or secrets."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
try:
    import fcntl
except ImportError:
    import types
    sys.modules['fcntl'] = types.SimpleNamespace()
import vpn_profiles
import vpn_runtime


def fixture():
    return {
        'uplink_interface': 'eno1', 'lan_ipv4_cidrs': ['192.168.50.0/24'],
        'internal_ipv4_cidrs': ['192.168.50.0/24', '10.42.0.0/16', '10.43.0.0/16'],
        'vpn_endpoints': [{'address': '1.1.1.1', 'port': 1194, 'protocol': 'udp'},
                          {'address': '8.8.8.8', 'port': 1194, 'protocol': 'udp'}],
        'update_host_cidr': '10.254.250.1/30', 'update_peer_cidr': '10.254.250.2/30',
        'update_dns': ['192.168.50.1'], 'dns_uid': 991,
    }


CA = '<ca>\n-----BEGIN CERTIFICATE-----\nSYNTHETICONLY\n-----END CERTIFICATE-----\n</ca>'


def official(address='1.1.1.1', name='uk-test-a.nordvpn.com'):
    return f'''client
dev tun
proto udp
remote {address} 1194
nobind
persist-key
persist-tun
remote-cert-tls server
verify-x509-name CN={name}
auth-user-pass
cipher AES-256-CBC
auth SHA512
verb 3
{CA}
'''


class ProfileTests(unittest.TestCase):
    def test_each_server_retains_its_exact_subject_and_ca_and_single_remote(self):
        policy = fixture()
        texts = [vpn_profiles.render_profile(official(endpoint['address'], name), endpoint, policy)
                 for endpoint, name in zip(policy['vpn_endpoints'], ['uk-test-a.nordvpn.com', 'uk-test-b.nordvpn.com'])]
        for i, text in enumerate(texts):
            self.assertIn(CA, text)
            self.assertIn('verify-x509-name CN=uk-test-' + ('a' if i == 0 else 'b') + '.nordvpn.com\n', text)
            remotes = [line for line in text.splitlines() if line.startswith('remote ')]
            self.assertEqual(remotes, [f'remote {policy["vpn_endpoints"][i]["address"]} 1194'])
            self.assertNotIn(policy['vpn_endpoints'][1-i]['address'], text)

    def test_explicit_name_mode_is_preserved_without_converting_subject_mode(self):
        policy = fixture()
        source = official().replace('verify-x509-name CN=uk-test-a.nordvpn.com', 'verify-x509-name uk-test-a.nordvpn.com name')
        self.assertIn('verify-x509-name uk-test-a.nordvpn.com name\n', vpn_profiles.render_profile(source, policy['vpn_endpoints'][0], policy))

    def test_name_prefix_or_missing_server_verification_is_rejected(self):
        policy = fixture()
        for source in [official().replace('CN=uk-test-a.nordvpn.com', 'uk-test-a.nordvpn.com name-prefix'),
                       official().replace('remote-cert-tls server\n', ''),
                       official().replace('verify-x509-name CN=uk-test-a.nordvpn.com\n', '')]:
            with self.assertRaises(ValueError):
                vpn_profiles.render_profile(source, policy['vpn_endpoints'][0], policy)

    def test_endpoint_mismatch_cannot_silently_apply_wrong_server_certificate_pin(self):
        policy = fixture()
        with self.assertRaises(ValueError):
            vpn_profiles.render_profile(official(), policy['vpn_endpoints'][1], policy)

    def test_official_transport_aliases_are_reduced_to_the_inspected_single_remote(self):
        policy = fixture()
        source = official() + 'remote 1.1.1.1 443\nremote 1.1.1.1 80\nremote 1.1.1.1 53\n'
        text = vpn_profiles.render_profile(source, policy['vpn_endpoints'][0], policy)
        self.assertEqual([line for line in text.splitlines() if line.startswith('remote ')], ['remote 1.1.1.1 1194'])
        with self.assertRaises(ValueError):
            vpn_profiles.validate_rendered_profile(text + 'remote 1.1.1.1 443\n', policy['vpn_endpoints'][0], policy)

    def test_uninspected_endpoint_is_rejected(self):
        policy = fixture()
        with self.assertRaises(ValueError):
            vpn_profiles.render_profile(official(), {'address': '9.9.9.9', 'port': 1194, 'protocol': 'udp'}, policy)

    def test_unsafe_hooks_plugins_and_external_config_paths_are_rejected(self):
        policy = fixture()
        for directive in ['up /tmp/evil', 'script-security 2', 'plugin /tmp/evil.so',
                          'config /tmp/evil.conf', 'management 0.0.0.0 1234',
                          'ca /tmp/replacement-ca.pem', 'setenv PATH /tmp']:
            with self.subTest(directive=directive), self.assertRaises(ValueError):
                vpn_profiles.render_profile(official() + directive + '\n', policy['vpn_endpoints'][0], policy)

    def test_unknown_or_nested_inline_blocks_are_rejected(self):
        policy = fixture()
        for source in [official() + '<connection>\nremote 9.9.9.9 1194\n</connection>\n',
                       official().replace('SYNTHETICONLY', '<tls-auth>')]:
            with self.assertRaises(ValueError):
                vpn_profiles.render_profile(source, policy['vpn_endpoints'][0], policy)

    def test_failures_exit_for_systemd_to_rotate_rather_than_retry_same_pin_forever(self):
        policy = fixture()
        text = vpn_profiles.render_profile(official(), policy['vpn_endpoints'][0], policy)
        self.assertIn('connect-retry-max 1\n', text)
        self.assertIn('remap-usr1 SIGTERM\n', text)
        self.assertNotIn('persist-tun', text)
        self.assertIn('route-nopull\n', text)

    def test_stored_profile_cannot_replace_managed_hooks_or_auth_file(self):
        policy = fixture()
        text = vpn_profiles.render_profile(official(), policy['vpn_endpoints'][0], policy)
        for changed in [text.replace('/etc/homelab-vpn/nord-auth', '/tmp/other'),
                        text.replace('tunnel-up"', 'rollback"'),
                        text + 'redirect-gateway def1\n']:
            with self.assertRaises(ValueError):
                vpn_profiles.validate_rendered_profile(changed, policy['vpn_endpoints'][0], policy)

    def test_root_runtime_rotates_profiles_and_writes_private_active_copy(self):
        policy = fixture()
        texts = [vpn_profiles.render_profile(official(e['address'], name), e, policy)
                 for e, name in zip(policy['vpn_endpoints'], ['uk-test-a.nordvpn.com', 'uk-test-b.nordvpn.com'])]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            policy['openvpn_profiles'] = [str(root / f'profile-{i}.conf') for i in range(2)]
            files = {Path(name): text for name, text in zip(policy['openvpn_profiles'], texts)}
            modes = {}

            def read(path):
                if Path(path) not in files:
                    raise FileNotFoundError
                return files[Path(path)]

            def write(path, value, mode=0o600):
                files[Path(path)] = value
                modes[Path(path)] = mode

            with patch.object(vpn_runtime, 'CONFIG', root / 'policy.json'), \
                 patch.object(vpn_runtime, 'STATE', root / 'run'), \
                 patch.object(vpn_runtime, '_private_text', side_effect=read), \
                 patch.object(vpn_runtime, 'atomic', side_effect=write):
                self.assertEqual(vpn_runtime.select_profile(policy), 0)
                self.assertEqual(vpn_runtime.select_profile(policy), 1)
                self.assertEqual(files[root / 'run' / 'active.conf'], texts[1])
                self.assertEqual(vpn_runtime.select_profile(policy), 0)
            self.assertEqual(modes[root / 'run' / 'active.conf'], 0o600)
            self.assertEqual(modes[root / 'run' / 'profile-state.json'], 0o600)

    def test_runtime_rejects_arbitrary_profile_path_without_reading_it(self):
        policy = fixture()
        policy['openvpn_profiles'] = ['/tmp/profile-0.conf', '/tmp/profile-1.conf']
        with patch.object(vpn_runtime, '_private_text') as read, self.assertRaises(RuntimeError):
            vpn_runtime.select_profile(policy)
        read.assert_not_called()


if __name__ == '__main__':
    unittest.main()
