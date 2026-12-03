"""Install one private, inspected host VPN policy from JSON stdin as root.

Stage config and a timed local rollback before network enforcement. The caller
must validate the pilot and cancel rollback explicitly. Detailed return values
belong on NAS; never print the request (it contains Nord service credentials).
"""
from __future__ import annotations

import json
import ipaddress
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import sys


def main():
    if os.geteuid() != 0:
        raise SystemExit('Root required')
    p = json.load(sys.stdin)
    root = Path('/etc/homelab-vpn')
    if root.exists():
        raise RuntimeError('Existing installation needs explicit upgrade review')
    record = {'operations': [], 'status': 'started'}

    def run(args, *, timeout=60, check=True, input=None):
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                           input=input, env={**os.environ, 'DEBIAN_FRONTEND': 'noninteractive'})
        record['operations'].append({'command': args, 'code': r.returncode,
                                     'stdout': r.stdout, 'stderr': r.stderr})
        if check and r.returncode:
            raise RuntimeError('Host VPN installation action failed')
        return r

    def write(path, text, mode=0o600):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('w') as f:
            os.fchmod(f.fileno(), mode)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())

    try:
        assert p['double_vpn_verified'] is True
        assert p['expected_hostname'] == run(['hostname']).stdout.strip()
        # Do not let adding a tunnel change the node/flannel LAN identity.
        cluster_config = json.loads(Path('/etc/rancher/k3s/config.yaml').read_text())
        assert cluster_config.get('node-ip') and cluster_config.get('flannel-iface') == p['policy']['uplink_interface']
        lan_bind = str(ipaddress.IPv4Address(p['lan_dns_bind']))
        assert any(ipaddress.ip_address(lan_bind) in ipaddress.ip_network(n) for n in p['policy']['lan_ipv4_cidrs'])
        for secret in (p['username'], p['password']):
            assert isinstance(secret, str) and secret and '\n' not in secret and '\r' not in secret
        public_dns = p['public_dns']
        assert len(public_dns) >= 2
        assert all(str(ipaddress.IPv4Address(value)) == value and ipaddress.ip_address(value).is_global
                   for value in public_dns)
        assert cluster_config['node-ip'] == lan_bind
        assert re.fullmatch(r'[0-9.]+', p['policy']['update_dns'][0])
        run(['apt-get', '-o', 'DPkg::Lock::Timeout=180', 'install', '-y',
             '--no-install-recommends', 'openvpn', 'dnsmasq-base', 'nftables',
             'iptables', 'curl'], timeout=300)
        try:
            account = pwd.getpwnam('homelab-dns')
        except KeyError:
            run(['useradd', '--system', '--no-create-home', '--shell', '/usr/sbin/nologin', 'homelab-dns'])
            account = pwd.getpwnam('homelab-dns')
        for name in ('vpn_policy.py', 'vpn_runtime.py', 'vpn_profiles.py'):
            write('/usr/local/libexec/homelab-vpn/' + name, p['sources'][name], 0o644)
        sys.path.insert(0, '/usr/local/libexec/homelab-vpn')
        from vpn_policy import validate_config, render_nft, render_policy_routes
        from vpn_profiles import render_profile
        policy = validate_config({**p['policy'], 'dns_uid': account.pw_uid,
                                  'dns_redirect_ipv4': lan_bind,
                                  'double_vpn_verified': True})
        profiles = p['openvpn_profiles']
        assert len(profiles) == len(policy['vpn_endpoints']) and len(profiles) >= 2
        policy['openvpn_profiles'] = [str(root / f'profile-{index}.conf') for index in range(len(profiles))]
        # Validate every profile before any active networking changes. Each
        # endpoint retains its own provider CA and exact certificate-name pin.
        rendered_profiles = [render_profile(source, endpoint, policy)
                             for source, endpoint in zip(profiles, policy['vpn_endpoints'])]
        # Detect collisions before installing any active route or firewall rule.
        for family in ([], ['-6']):
            rules = json.loads(run(['ip', '-j', *family, 'rule']).stdout)
            assert not any(policy['rule_priority'] <= r['priority'] < policy['rule_priority'] + 200
                           for r in rules), 'Reserved routing priorities are already in use'
        assert run(['ip', 'route', 'show', 'table', str(policy['vpn_table'])], check=False).stdout.strip() == ''
        assert run(['nft', 'list', 'table', 'inet', policy['table_name']], check=False).returncode != 0
        assert not any(s.split()[0] == policy['update_namespace'] for s in run(['ip', 'netns', 'list']).stdout.splitlines())
        for iface in [policy['update_host_interface'], 'hvupdpeer', policy['tunnel_interface']]:
            assert run(['ip', 'link', 'show', iface], check=False).returncode != 0
        run(['nft', '--check', '-f', '-'], input=render_nft(policy))
        root.mkdir(mode=0o700)
        write(root / 'policy.json', json.dumps(policy, indent=2) + '\n')
        write(root / 'nord-auth', p['username'] + '\n' + p['password'] + '\n')
        for path, content in zip(policy['openvpn_profiles'], rendered_profiles):
            write(path, content)
        changed = ['/etc/resolv.conf', '/etc/NetworkManager/conf.d/95-homelab-vpn-dns.conf',
                   '/etc/rancher/k3s/config.yaml',
                   '/etc/systemd/system/apt-daily.service.d/95-homelab-vpn.conf',
                   '/etc/systemd/system/apt-daily-upgrade.service.d/95-homelab-vpn.conf']
        previous = {}
        for name in changed:
            path = Path(name)
            if path.is_symlink():
                previous[name] = {'kind': 'symlink', 'target': os.readlink(path)}
            elif path.exists():
                previous[name] = {'kind': 'file', 'text': path.read_text(), 'mode': stat.S_IMODE(path.stat().st_mode)}
            else:
                previous[name] = {'kind': 'absent'}
        write(root / 'previous-files.json', json.dumps(previous))
        command = '/usr/bin/python3 /usr/local/libexec/homelab-vpn/vpn_runtime.py'
        units = {
            'homelab-vpn-guard.service': (
                '[Unit]\nDescription=Fail-closed host and container VPN guard\nDefaultDependencies=no\n'
                'After=local-fs.target\nBefore=network-pre.target\nWants=network-pre.target\n'
                '[Service]\nType=oneshot\nRemainAfterExit=yes\n'
                f'ExecStart={command} guard\n[Install]\nWantedBy=multi-user.target\n'),
            'homelab-vpn-dns.service': (
                '[Unit]\nDescription=Local split DNS for LAN and VPN\nRequires=homelab-vpn-guard.service\nAfter=homelab-vpn-guard.service\n'
                '[Service]\nType=simple\nUser=homelab-dns\nGroup=homelab-dns\n'
                'AmbientCapabilities=CAP_NET_BIND_SERVICE\nCapabilityBoundingSet=CAP_NET_BIND_SERVICE\n'
                'NoNewPrivileges=yes\nProtectSystem=strict\nProtectHome=yes\nPrivateTmp=yes\n'
                'ExecStart=/usr/sbin/dnsmasq --keep-in-foreground --conf-file=/etc/homelab-vpn/dns.conf\n'
                'Restart=on-failure\nRestartSec=3\n[Install]\nWantedBy=multi-user.target\n'),
            'homelab-vpn-client.service': (
                '[Unit]\nDescription=Nord Double VPN client\nRequires=homelab-vpn-guard.service\n'
                'After=homelab-vpn-guard.service network-online.target\nWants=network-online.target\n'
                '[Service]\nType=simple\nUMask=0077\n'
                f'ExecStartPre={command} select-profile\n'
                'ExecStart=/usr/sbin/openvpn --config /run/homelab-vpn/active.conf\n'
                'Restart=always\nRestartSec=5\nTimeoutStopSec=20\n[Install]\nWantedBy=multi-user.target\n'),
            'homelab-vpn-status.service': (
                '[Unit]\nDescription=Check required VPN and publish operational receipt\nAfter=homelab-vpn-guard.service\n'
                f'[Service]\nType=oneshot\nExecStart={command} status\nTimeoutStartSec=45\n'),
            'homelab-vpn-status.timer': (
                '[Unit]\nDescription=Refresh VPN alarm state\n[Timer]\nOnBootSec=45\nOnUnitInactiveSec=30\n'
                'AccuracySec=1\n[Install]\nWantedBy=timers.target\n'),
            'homelab-vpn-bootstrap-rollback.service': (
                '[Unit]\nDescription=Unaccepted VPN pilot safety rollback\n'
                f'[Service]\nType=oneshot\nExecStart={command} rollback\nTimeoutStartSec=120\n'),
            'homelab-vpn-bootstrap-rollback.timer': (
                '[Unit]\nDescription=Rollback unaccepted VPN configuration after boot\n'
                '[Timer]\nOnActiveSec=15m\nAccuracySec=1\n'
                '[Install]\nWantedBy=timers.target\n'),
        }
        for name, content in units.items():
            write('/etc/systemd/system/' + name, content, 0o644)
        dns = ['no-resolv', 'no-hosts', 'bind-dynamic', 'listen-address=127.0.0.55,' + lan_bind,
               'port=53', 'cache-size=500', 'filter-AAAA', 'domain-needed', 'bogus-priv',
               'pid-file=']
        dns += ['server=' + value for value in public_dns]
        dns += ['server=/home.arpa/' + value for value in policy['update_dns']]
        # This nonsecret config must be readable by the dedicated resolver user.
        dns_path = Path('/etc/homelab-vpn-dns.conf')
        write(dns_path, '\n'.join(dns) + '\n', 0o644)
        units['homelab-vpn-dns.service'] = units['homelab-vpn-dns.service'].replace('/etc/homelab-vpn/dns.conf', str(dns_path))
        write('/etc/systemd/system/homelab-vpn-dns.service', units['homelab-vpn-dns.service'], 0o644)
        run(['dnsmasq', '--test', '--conf-file=' + str(dns_path)])
        write(root / 'pod-resolv.conf', 'nameserver ' + lan_bind + '\nsearch home.arpa\n', 0o644)
        cluster_config['resolv-conf'] = str(root / 'pod-resolv.conf')
        write('/etc/rancher/k3s/config.yaml', json.dumps(cluster_config, indent=2) + '\n')
        if shutil.which('ufw'):
            # Persist narrow permits even if UFW is currently inactive. Do not
            # enable it or replace unrelated administrator firewall policies.
            for network in p['policy']['internal_ipv4_cidrs']:
                for proto in ('udp', 'tcp'):
                    run(['ufw', 'allow', 'from', network, 'to', lan_bind, 'port', '53', 'proto', proto])
        for name, action in [('apt-daily', 'update'), ('apt-daily-upgrade', 'install')]:
            write(f'/etc/systemd/system/{name}.service.d/95-homelab-vpn.conf',
                  '[Unit]\nRequires=homelab-vpn-guard.service\nAfter=homelab-vpn-guard.service\n'
                  '[Service]\nExecStart=\nExecStart=/usr/sbin/ip netns exec ' + policy['update_namespace'] +
                  f' /usr/lib/apt/apt.systemd.daily {action}\n', 0o644)
        write('/usr/local/sbin/homelab-update', '#!/bin/sh\nexec /usr/sbin/ip netns exec ' +
              policy['update_namespace'] + ' "$@"\n', 0o750)
        # Enable a local safety escape before enforcement, independent of SSH.
        run(['systemctl', 'daemon-reload'])
        run(['systemctl', 'enable', '--now', 'homelab-vpn-bootstrap-rollback.timer'])
        run(['systemctl', 'enable', 'homelab-vpn-guard.service', 'homelab-vpn-dns.service',
             'homelab-vpn-client.service', 'homelab-vpn-status.timer'])
        run(['systemctl', 'start', 'homelab-vpn-guard.service'])
        run(['systemctl', 'start', 'homelab-vpn-dns.service'])
        # Only now redirect host DNS. The local split resolver is already ready.
        resolv = Path('/etc/resolv.conf')
        resolv.unlink(missing_ok=True)
        # Docker filters loopback nameservers for container DNS. Include the
        # same controlled resolver's LAN address, never a direct public fallback.
        write(resolv, 'nameserver 127.0.0.55\nnameserver ' + lan_bind +
              '\nsearch home.arpa\noptions timeout:2 attempts:2\n', 0o644)
        if Path('/etc/NetworkManager').is_dir():
            write('/etc/NetworkManager/conf.d/95-homelab-vpn-dns.conf',
                  '[main]\ndns=none\nrc-manager=unmanaged\n', 0o644)
            run(['nmcli', 'general', 'reload'], check=False)
        run(['systemctl', 'start', 'homelab-vpn-client.service', 'homelab-vpn-status.timer'])
        record['status'] = 'pilot_started_rollback_armed'
    except Exception as error:
        record.update(status='failed', error_type=type(error).__name__)
    print(json.dumps(record))


if __name__ == '__main__':
    main()
