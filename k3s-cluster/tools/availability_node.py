"""Install protected operational checks on an existing voting K3s observer.

Root JSON stdin: source, configuration (existing local kubeconfig, expected
membership, fixed operational frontend URLs). Does not copy credentials, change
K3s/networking, touch application data or reboot. Caller archives the returned
private operational receipt on NAS.
"""

import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time


def run(args):
    return subprocess.run(args, capture_output=True, text=True, check=True, timeout=45)


def validate_initial_receipts(receipts, *, require_all_healthy=True, now=None):
    now = time.time() if now is None else now
    if type(require_all_healthy) is not bool:
        raise ValueError('Initial health acceptance must be explicit boolean')
    for value in receipts.values():
        timestamp = value.get('timestamp')
        if (type(value.get('healthy')) is not bool or type(timestamp) not in {int, float}
                or not math.isfinite(timestamp) or not -30 <= now - timestamp <= 60):
            raise RuntimeError('Initial protected availability checks are missing or stale')
    if not receipts:
        raise RuntimeError('Initial protected availability checks are missing or stale')
    all_healthy = all(value['healthy'] for value in receipts.values())
    if require_all_healthy and not all_healthy:
        raise RuntimeError('Initial protected availability checks are not all healthy')
    return all_healthy


def install(settings):
    if os.geteuid() != 0:
        raise PermissionError('Root operational installation required')
    source = settings['source']
    require_all_healthy = settings.get('require_all_healthy', True)
    if type(require_all_healthy) is not bool:
        raise ValueError('Initial health acceptance must be explicit boolean')
    compile(source, 'availability_probe.py', 'exec')
    module = {'__name__': 'availability_validation'}
    exec(source, module)
    module['validate'](settings['configuration'])
    if not Path('/etc/rancher/k3s/k3s.yaml').is_file():
        raise ValueError('Observer must already have its own K3s admin configuration')
    run(['systemctl', 'is-active', '--quiet', 'k3s.service'])
    before = {}
    paths = ['/etc/homelab-monitoring/availability.json', '/etc/homelab-monitoring/exporter.json',
             '/etc/systemd/system/homelab-availability-probe.service', '/etc/systemd/system/homelab-availability-probe.timer']
    for path in paths:
        value = Path(path)
        before[path] = value.read_text() if value.is_file() else None
    code = Path('/usr/local/libexec/homelab-availability-probe.py')
    code.write_text(source); code.chmod(0o755)
    config = Path('/etc/homelab-monitoring/availability.json')
    config.write_text(json.dumps(settings['configuration'])); config.chmod(0o600)
    unit = '''[Unit]
Description=Operational cluster and frontend availability checks
After=network-online.target k3s.service
Wants=network-online.target
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /usr/local/libexec/homelab-availability-probe.py --config /etc/homelab-monitoring/availability.json
TimeoutStartSec=45s
TimeoutStopSec=3s
KillMode=control-group
RuntimeDirectory=homelab-status
RuntimeDirectoryMode=0755
RuntimeDirectoryPreserve=yes
ReadWritePaths=/run/homelab-status
Environment=PYTHONDONTWRITEBYTECODE=1
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
MemoryAccounting=yes
CPUAccounting=yes
MemoryMax=192M
MemorySwapMax=0
CPUQuota=25%
Nice=10
LimitCORE=0
StandardOutput=null
StandardError=null
'''
    timer = '''[Unit]
Description=Refresh operational cluster and frontend checks
[Timer]
OnBootSec=75s
OnUnitInactiveSec=30s
RandomizedDelaySec=2s
AccuracySec=1s
[Install]
WantedBy=timers.target
'''
    for name, text in [('homelab-availability-probe.service', unit), ('homelab-availability-probe.timer', timer)]:
        path = Path('/etc/systemd/system') / name
        path.write_text(text); path.chmod(0o644)
    run(['systemd-analyze', 'verify', '/etc/systemd/system/homelab-availability-probe.service', '/etc/systemd/system/homelab-availability-probe.timer'])
    run(['systemctl', 'daemon-reload'])
    run(['systemctl', 'start', 'homelab-availability-probe.service'])
    names = ['cluster_api', 'cluster_nodes', 'cluster_quorum', 'cluster_voters', *settings['configuration']['frontends']]
    receipts = {name: json.loads((Path('/run/homelab-status') / (name + '.json')).read_text()) for name in names}
    # A reviewed false result may be enrolled for alerting; it never becomes a
    # healthy receipt or permits missing/stale producers to pass acceptance.
    all_sources_healthy = validate_initial_receipts(receipts, require_all_healthy=require_all_healthy)
    exporter = Path('/etc/homelab-monitoring/exporter.json')
    data = json.loads(exporter.read_text())
    data['sources'].update({name: {'kind': 'receipt', 'path': '/run/homelab-status/' + name + '.json', 'max_age_seconds': 90} for name in names})
    previous = exporter.stat(); pending = exporter.with_suffix('.pending')
    pending.write_text(json.dumps(data)); pending.chmod(previous.st_mode & 0o777); os.chown(pending, previous.st_uid, previous.st_gid)
    os.replace(pending, exporter)
    run(['systemctl', 'restart', 'homelab-status-exporter.service'])
    run(['systemctl', 'enable', '--now', 'homelab-availability-probe.timer'])
    properties = run(['systemctl', 'show', 'homelab-availability-probe.service', '-p', 'MemorySwapMax', '-p', 'LimitCORE', '-p', 'MemoryPeak', '-p', 'CPUUsageNSec', '-p', 'Result']).stdout
    return {'before': before, 'configuration': settings['configuration'], 'receipts': receipts,
            'all_sources_healthy': all_sources_healthy,
            'unit': unit, 'timer': timer, 'properties': properties,
            'timer_active': subprocess.run(['systemctl', 'is-active', '--quiet', 'homelab-availability-probe.timer'], capture_output=True).returncode == 0}


if __name__ == '__main__':
    print(json.dumps(install(json.load(sys.stdin))))
