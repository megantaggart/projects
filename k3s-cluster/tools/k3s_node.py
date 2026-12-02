"""Install one authorised K3s node from a private JSON deployment payload.

The controller supplies the pinned official installer and credentials on stdin.
The returned operational record belongs on NAS. Never commit deployment payloads.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


def main():
    assert os.geteuid() == 0
    payload = json.load(sys.stdin)
    version, role, name = (payload[k] for k in ('version', 'role', 'name'))
    assert re.fullmatch(r'v\d+\.\d+\.\d+\+k3s\d+', version)
    assert role in ('server', 'agent')
    assert re.fullmatch(r'k3s-[a-z0-9-]+', name)
    assert 'memory' in Path('/sys/fs/cgroup/cgroup.controllers').read_text().split()
    assert hashlib.sha256(payload['installer'].encode()).hexdigest() == payload['installer_sha256']
    config = payload['config']
    assert config['node-name'] == name
    assert config['token-file'] == '/etc/rancher/k3s/cluster-token'
    record = {'name': name, 'role': role, 'version': version, 'operations': []}

    def run(args, timeout=60, env=None):
        p = subprocess.run(args, capture_output=True, text=True,
                           timeout=timeout, env=env)
        record['operations'].append({'command': args, 'code': p.returncode,
                                     'stdout': p.stdout, 'stderr': p.stderr})
        if p.returncode:
            raise RuntimeError('Node installation action failed')
        return p

    def protected_file(path, content, mode=0o600):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + '.pending')
        with tmp.open('w') as f:
            os.fchmod(f.fileno(), mode)
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)

    try:
        local_fs = run(['findmnt', '-n', '-o', 'FSTYPE', '--target', '/var/lib']).stdout.strip()
        assert local_fs in ('ext4', 'xfs', 'btrfs'), 'Live cluster state requires local storage'
        marker = Path('/etc/rancher/k3s/homelab-managed.json')
        existing = Path('/var/lib/rancher/k3s/server/db')
        assert not existing.exists() or marker.exists(), 'An unmanaged datastore already exists'
        if marker.exists():
            previous = json.loads(marker.read_text())
            assert previous['name'] == name and previous['role'] == role
        protected_file('/etc/rancher/k3s/cluster-token', payload['token'].strip() + '\n')
        protected_file('/etc/rancher/k3s/config.yaml', json.dumps(config, indent=2) + '\n')
        protected_file(marker, json.dumps({'name': name, 'role': role, 'version': version}))
        run(['modprobe', 'overlay'])
        run(['modprobe', 'br_netfilter'])
        protected_file('/etc/modules-load.d/90-k3s.conf', 'overlay\nbr_netfilter\n', 0o644)
        protected_file('/etc/sysctl.d/90-k3s.conf',
                       'net.ipv4.ip_forward=1\nnet.bridge.bridge-nf-call-iptables=1\n'
                       'net.bridge.bridge-nf-call-ip6tables=1\n', 0o644)
        run(['sysctl', '-p', '/etc/sysctl.d/90-k3s.conf'])
        if shutil.which('nmcli'):
            protected_file('/etc/NetworkManager/conf.d/90-k3s-unmanaged.conf',
                           '[keyfile]\nunmanaged-devices=interface-name:flannel*;interface-name:cni*\n', 0o644)
            run(['nmcli', 'general', 'reload'])
        if shutil.which('ufw'):
            p = run(['ufw', 'status'])
            if 'Status: active' in p.stdout:
                lan = payload['lan_cidr']
                for port, protocol in [('10250', 'tcp'), ('8472', 'udp')]:
                    run(['ufw', 'allow', 'from', lan, 'to', 'any', 'port', port, 'proto', protocol])
                if role == 'server':
                    for port in ('6443', '2379:2380'):
                        run(['ufw', 'allow', 'from', lan, 'to', 'any', 'port', port, 'proto', 'tcp'])
                for network in payload['cluster_networks']:
                    run(['ufw', 'allow', 'from', network, 'to', 'any'])
                    run(['ufw', 'route', 'allow', 'from', network])
        script = Path('/var/tmp/homelab-k3s-install.sh')
        protected_file(script, payload['installer'], 0o700)
        environment = {**os.environ, 'INSTALL_K3S_VERSION': version,
                       'INSTALL_K3S_EXEC': role, 'INSTALL_K3S_SKIP_START': 'true'}
        run(['/bin/sh', str(script)], timeout=600, env=environment)
        service = 'k3s.service' if role == 'server' else 'k3s-agent.service'
        if Path('/usr/bin/chronyc').exists():
            protected_file('/etc/systemd/system/' + service + '.d/20-time-sync.conf',
                           '[Unit]\nAfter=chrony.service\nWants=chrony.service\n'
                           '[Service]\nExecStartPre=/usr/bin/chronyc waitsync 60 0.5 0 1\n', 0o644)
            run(['systemctl', 'daemon-reload'])
        run(['systemctl', 'enable', service])
        run(['systemctl', 'start', service], timeout=300)
        run(['systemctl', 'is-active', service])
        record.update(status='installed_and_active', local_state_filesystem=local_fs)
    except Exception as error:
        record.update(status='installation_failed', error_type=type(error).__name__)
    print(json.dumps(record))
    return 0 if record['status'] == 'installed_and_active' else 1


if __name__ == '__main__':
    raise SystemExit(main())
