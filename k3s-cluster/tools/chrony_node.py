"""Apply the inspected GPS-preferred, internet-fallback time policy as root.

Private payloads, previous config and returned diagnostics belong only on NAS.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def main():
    assert os.geteuid() == 0
    x = json.load(sys.stdin)
    names = [x['primary'], *x['pools']]
    assert len(x['pools']) >= 2
    assert all(re.fullmatch(r'[A-Za-z0-9.-]+', v) for v in names)
    p = Path('/etc/chrony/chrony.conf')
    old = p.read_bytes() if p.exists() else b''
    assert hashlib.sha256(old).hexdigest() == x['previous_sha256']
    config = '\n'.join([
        '# Managed cluster time client: GPS preferred, internet fallback.',
        f"server {x['primary']} iburst prefer minpoll 4 maxpoll 6",
        *[f'pool {name} iburst maxsources 2' for name in x['pools']],
        'driftfile /var/lib/chrony/chrony.drift',
        'makestep 1.0 3',
        'rtcsync',
        'logdir /var/log/chrony',
        'port 0',
        '',
    ])
    record = {'operations': [], 'status': 'started'}

    def run(args, timeout=60):
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, 'DEBIAN_FRONTEND': 'noninteractive'})
        record['operations'].append({'command': args, 'code': r.returncode,
                                     'stdout': r.stdout, 'stderr': r.stderr})
        if r.returncode:
            raise RuntimeError('Time client configuration failed')
        return r

    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(config)
        run(['apt-get', '-y', '-o', 'DPkg::Lock::Timeout=180',
             '-o', 'Dpkg::Options::=--force-confold', 'install', 'chrony'], 300)
        run(['chronyd', '-p', '-f', str(p)])
        subprocess.run(['systemctl', 'disable', '--now', 'systemd-timesyncd.service'],
                       capture_output=True, timeout=20)
        run(['systemctl', 'enable', 'chrony.service'])
        run(['systemctl', 'restart', 'chrony.service'])
        run(['systemctl', 'is-active', 'chrony.service'])
        record.update(status='gps_preferred_internet_fallback_configured',
                      config_sha256=hashlib.sha256(config.encode()).hexdigest())
    except Exception as error:
        record.update(status='configuration_failed', error_type=type(error).__name__)
    print(json.dumps(record))
    return 0 if record['status'] != 'configuration_failed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
