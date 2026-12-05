"""Prepare an inspected fresh worker; private receipt goes to NAS.

No disks are erased and no cluster or other host is rebooted. The caller supplies
the reviewed daily-update helper as code on stdin and archives the full result.
"""
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys


def configure_display(run, keep_desktop=False):
    if type(keep_desktop)is not bool:
        raise ValueError('Desktop preference must be explicit boolean')
    if keep_desktop:
        return
    run(['systemctl', 'set-default', 'multi-user.target'])
    for unit in ('gdm3.service', 'lightdm.service', 'sddm.service'):
        if run(['systemctl', 'show', unit, '-p', 'LoadState', '--value'], check=False).stdout.strip() == 'loaded':
            run(['systemctl', 'disable', '--now', unit])


def main():
    assert os.geteuid() == 0
    payload = json.load(sys.stdin)
    assert socket.gethostname() == payload['expected_hostname']
    assert not Path('/var/lib/rancher/k3s/server/db').exists()
    record = {'status': 'started', 'operations': [], 'previous': {}}

    def run(arguments, timeout=60, check=True):
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout,
                                env={**os.environ, 'DEBIAN_FRONTEND': 'noninteractive'})
        record['operations'].append({'command': arguments, 'returncode': result.returncode,
                                     'stdout': result.stdout, 'stderr': result.stderr})
        if check and result.returncode:
            raise RuntimeError('Worker preparation action failed')
        return result

    try:
        record['previous']['default_target'] = run(['systemctl', 'get-default']).stdout.strip()
        record['previous']['chrony'] = Path('/etc/chrony/chrony.conf').read_text() if Path('/etc/chrony/chrony.conf').exists() else None
        for name in ('/etc/apt/sources.list', '/etc/apt/apt.conf.d/50unattended-upgrades'):
            path = Path(name)
            record['previous'][name] = path.read_text() if path.exists() else None
        configure_display(run,payload.get('keep_desktop',False))
        run(['systemctl', 'mask', 'sleep.target', 'suspend.target', 'hibernate.target',
             'hybrid-sleep.target', 'suspend-then-hibernate.target'])
        network = run(['nmcli', '-t', '-f', 'UUID,TYPE', 'connection', 'show'], check=False)
        if network.returncode == 0:
            for line in network.stdout.splitlines():
                uuid, kind = line.split(':', 1)
                if kind in ('802-3-ethernet', '802-11-wireless'):
                    metric = '100' if kind == '802-3-ethernet' else '600'
                    run(['nmcli', 'connection', 'modify', uuid, 'connection.autoconnect', 'yes',
                         'ipv4.route-metric', metric, 'ipv6.route-metric', metric])
        run(['apt-get', '-o', 'DPkg::Lock::Timeout=180', '-o', 'APT::Update::Error-Mode=any', 'update'], 300)
        run(['apt-get', '-y', '--no-install-recommends', '-o', 'DPkg::Lock::Timeout=180',
             '-o', 'Dpkg::Options::=--force-confold', 'install', 'chrony', 'smartmontools',
             'curl', 'ca-certificates'], 600)
        scope = {'__name__': 'reviewed_os_updates'}
        exec(payload['os_updates'], scope)
        sys.stdin = io.StringIO(json.dumps({'hour': payload['update_hour']}))
        previous_stdout = sys.stdout
        sys.stdout = io.StringIO()
        try:
            code = scope['main']()
            record['daily_update'] = json.loads(sys.stdout.getvalue())
        finally:
            sys.stdout = previous_stdout
        assert code == 0
        record.update(status='desktop_updates_prepared'if payload.get('keep_desktop',False)else'headless_updates_prepared',
                      desktop_preserved=payload.get('keep_desktop',False),disks_untouched=True,
                      network_connections_not_bounced=True, automatic_reboots=False)
    except Exception as error:
        record.update(status='worker_preparation_failed', error_type=type(error).__name__)
    print(json.dumps(record))


if __name__ == '__main__':
    main()
