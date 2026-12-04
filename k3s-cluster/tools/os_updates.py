"""Configure supported-release daily APT updates on an inspected Linux host.

Run as root with a JSON object on stdin containing the update hour (0..23).
The caller retains the returned operational record on NAS, never in this repo.
No OS-release migration, third-party upgrade or reboot is performed here.
"""

import json
import os
from pathlib import Path
import subprocess
import sys


def policy(system, codename):
    if system == "ubuntu" and codename in {"noble", "resolute"}:
        origins = [f'origin=Ubuntu,archive={codename}-updates']
    elif system == "debian" and codename == "trixie":
        origins = [f'origin=Debian,codename={name}' for name in
                   (codename, codename + '-updates', codename + '-security')]
        origins += [f'origin=Raspberry Pi Foundation,codename={codename}']
    else:
        raise ValueError("Inspect this release before selecting update origins")
    return '\n'.join([
        'APT::Periodic::Enable "1";',
        'APT::Periodic::Update-Package-Lists "1";',
        'APT::Periodic::Unattended-Upgrade "1";',
        'Unattended-Upgrade::Automatic-Reboot "false";',
        'Unattended-Upgrade::Remove-Unused-Dependencies "false";',
        'Unattended-Upgrade::Origins-Pattern {',
        *[f'  "{origin}";' for origin in origins],
        '};',
        # Keep driver/runtime upgrades out of unattended maintenance. Their
        # candidate versions remain visible to the daily refreshed APT index.
        'Unattended-Upgrade::Package-Blacklist {',
        '  "^nvidia-"; "^libnvidia-"; "^cuda$"; "^cuda-";',
        '  "^linux-(modules|objects|signatures)-nvidia-";',
        '  "^docker-"; "^containerd"; "^k3s";',
        '};',
        '',
    ])


def timer(hour, minute):
    if not isinstance(hour, int) or not 0 <= hour <= 23:
        raise ValueError("Invalid update hour")
    return ('[Timer]\nOnCalendar=\n'
            f'OnCalendar=*-*-* {hour:02d}:{minute:02d}:00 Europe/London\n'
            'RandomizedDelaySec=5m\nAccuracySec=1m\nPersistent=true\n')


def main():
    assert os.geteuid() == 0
    settings = json.load(sys.stdin)
    hour = settings['hour']
    timer(hour, 10)  # Validate before any mutation.
    release = {}
    for line in Path('/etc/os-release').read_text().splitlines():
        if '=' in line:
            k, v = line.split('=', 1)
            release[k] = v.strip('"')
    content = policy(release['ID'], release['VERSION_CODENAME'])
    record = {'status': 'started', 'operations': [], 'previous_files': {}}

    def run(args, timeout=300):
        result = subprocess.run(args, capture_output=True, text=True,
                                timeout=timeout,
                                env={**os.environ, 'DEBIAN_FRONTEND': 'noninteractive'})
        record['operations'].append({'command': args, 'code': result.returncode,
                                     'stdout': result.stdout, 'stderr': result.stderr})
        if result.returncode:
            raise RuntimeError('Package maintenance action failed')
        return result

    def write(path, value):
        path = Path(path)
        record['previous_files'][str(path)] = path.read_text() if path.exists() else None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)

    try:
        run(['apt-get', '-o', 'APT::Update::Error-Mode=any',
             '-o', 'DPkg::Lock::Timeout=180', 'update'])
        run(['apt-get', '-o', 'DPkg::Lock::Timeout=180', 'install', '-y',
             '--no-install-recommends', 'unattended-upgrades'])
        write('/etc/apt/apt.conf.d/90-cluster-daily-updates', content)
        for unit, minute in [('apt-daily', 0), ('apt-daily-upgrade', 10)]:
            write(f'/etc/systemd/system/{unit}.timer.d/90-cluster-schedule.conf',
                  timer(hour, minute))
        # needrestart is an additional restart path on Ubuntu. Workloads that
        # require ordered maintenance must not be restarted by that scanner.
        if Path('/etc/needrestart/conf.d').is_dir():
            write('/etc/needrestart/conf.d/90-cluster-services.conf',
                  '$nrconf{override_rc}{qr(^(?:k3s(?:-agent)?|docker|containerd|kodi-tv|bluetooth|health-monitor-withings)\\.service$)} = 0;\n')
        run(['apt-config', 'dump'], 15)
        run(['unattended-upgrade', '--dry-run'], 300)
        run(['systemctl', 'daemon-reload'], 20)
        run(['systemctl', 'enable', '--now', 'apt-daily.timer',
             'apt-daily-upgrade.timer'], 20)
        run(['systemctl', 'restart', 'apt-daily.timer', 'apt-daily-upgrade.timer'], 20)
        # Reuse the distro unit, which orders after apt-daily.service and cannot
        # race a second copy of itself. Its periodic stamps may defer a second
        # same-day run. The caller must inspect remaining packages and a fresh
        # completed upgrade before claiming the host is updated.
        run(['systemctl', 'start', '--no-block', 'apt-daily-upgrade.service'], 20)
        record['current_update_unit'] = 'apt-daily-upgrade.service'
        record.update(status='daily_policy_installed_update_started',
                      automatic_reboot=False, hour=hour,
                      timezone='Europe/London')
    except Exception as error:
        record.update(status='failed', error_type=type(error).__name__)
    print(json.dumps(record))
    return 0 if record['status'] != 'failed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
