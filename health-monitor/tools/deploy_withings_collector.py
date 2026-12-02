"""Deploy the ordinary-user automatic collector, with code and state on NAS."""

import hashlib
import argparse
import json
from pathlib import Path
import shlex
import re
import subprocess
import sys


REMOTE = r"""
import datetime, hashlib, json, pathlib, pwd, subprocess, sys, time, traceback
payload = json.load(sys.stdin)
gateway = payload.get('gateway')
if gateway:
    assert __import__('re').fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', gateway)
bootstrap = {'__name__': 'storage_bootstrap'}
exec(payload['files']['storage.py'], bootstrap)
root = bootstrap['data_root']()
guard = bootstrap['require_nas_path']
destination = guard(root / 'collectors' / 'withings' / payload['version'])
package = guard(destination / 'healthdb')
package.mkdir(parents=True, exist_ok=True)
for name, source in payload['files'].items():
    assert pathlib.Path(name).name == name and name.endswith('.py')
    compile(source, name, 'exec')
    path = guard(package / name)
    if path.exists():
        assert path.read_text() == source, 'Code snapshot conflict'
    else:
        path.write_text(source)
account = pwd.getpwuid(root.stat().st_uid)
assert account.pw_uid != 0
interpreter = '/home/' + account.pw_name + '/projects/health-monitor-reader/.venv/bin/python'
assert pathlib.Path(interpreter).is_file()
unit = pathlib.Path('/etc/systemd/system/health-monitor-withings.service')
old_unit = unit.read_text() if unit.exists() else None
content = '''[Unit]
Description=Automatic local health scale capture to NAS
After=bluetooth.service network-online.target
Wants=bluetooth.service network-online.target
RequiresMountsFor=/mnt/nas/Health/health-monitor

[Service]
Type=simple
User=''' + account.pw_name + '\nGroup=' + str(account.pw_gid) + '\nEnvironment=PYTHONPATH=' + str(destination) + '''
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStartPre=''' + interpreter + ''' -m healthdb.withings_collector --preflight
ExecStart=''' + interpreter + ''' -m healthdb.withings_collector
Restart=always
RestartSec=10
TimeoutStopSec=15
KillMode=control-group
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
ProtectKernelTunables=true
ProtectControlGroups=true
ReadWritePaths=/mnt/nas/Health/health-monitor
StandardOutput=null
StandardError=null

[Install]
WantedBy=multi-user.target
'''
if gateway:
    content = content.replace('Environment=PYTHONDONTWRITEBYTECODE=1\n',
                              'Environment=PYTHONDONTWRITEBYTECODE=1\nEnvironment=HEALTHDB_GATEWAY='+gateway+'\n')
record = {'started_at': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'code_version': payload['version']}
def run(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=35)
    record.setdefault('operations', []).append({'command': list(args), 'code': result.returncode,
                                                'output': result.stdout + result.stderr})
    return result
try:
    guard(root / 'devices' / 'withings-collector-unit-before.json').write_text(json.dumps({'unit': old_unit}, indent=2))
    unit.write_text(content)
    assert run('systemd-analyze', 'verify', str(unit)).returncode == 0, 'Unit verification failed'
    assert run('systemctl', 'daemon-reload').returncode == 0
    assert run('systemctl', 'enable', 'health-monitor-withings.service').returncode == 0
    restart_time = time.time()
    assert run('systemctl', 'restart', 'health-monitor-withings.service').returncode == 0
    state_path = guard(root / 'devices' / 'withings-collector-status.json')
    for attempt in range(40):
        if state_path.exists():
            state = json.loads(state_path.read_text())
            if datetime.datetime.fromisoformat(state['started_at']).timestamp() >= restart_time - 1 and state.get('activity') == 'discovering':
                break
        time.sleep(0.25)
    else:
        raise RuntimeError('Collector did not become ready')
    assert run('systemctl', 'is-active', 'health-monitor-withings.service').returncode == 0
    assert run('systemctl', 'is-enabled', 'health-monitor-withings.service').returncode == 0
    record.update(status='automatic_collector_listening', ordinary_user=True, controller_modes_unchanged=True,
                  collector_health=state.get('health'), automatic_backlog_download=True)
    if gateway:
        marker = guard(root / 'devices' / 'gateways' / gateway / 'collector-enabled.json')
        marker.write_text(json.dumps({'enabled':True,'activated_at':datetime.datetime.now(datetime.timezone.utc).isoformat()}))
except BaseException as error:
    record.update(status='collector_deployment_failed', error_type=type(error).__name__, error=str(error), traceback=traceback.format_exc())
    run('systemctl', 'stop', 'health-monitor-withings.service')
    if old_unit is None:
        run('systemctl', 'disable', 'health-monitor-withings.service')
        if unit.exists() and unit.read_text() == content:
            unit.unlink()
    else:
        unit.write_text(old_unit)
    run('systemctl', 'daemon-reload')
    if old_unit is not None:
        run('systemctl', 'start', 'health-monitor-withings.service')
finally:
    guard(root / 'devices' / 'withings-collector-deployment.json').write_text(json.dumps(record, indent=2))
print(json.dumps({key: record.get(key) for key in ['status', 'ordinary_user', 'controller_modes_unchanged', 'collector_health', 'automatic_backlog_download']}))
raise SystemExit(0 if record['status'] == 'automatic_collector_listening' else 1)
"""

# This wrapper is deliberately unprivileged. It always consumes the password
# line before running sudo, since sudo may skip reading stdin under NOPASSWD.
SUDO_INPUT = r'''
import json, subprocess, sys

def run_privileged(program, payload, password, run=subprocess.run):
    if not password or b'\n' in password or b'\r' in password:
        raise ValueError('A single nonempty sudo password line is required')
    probe = run(['sudo', '-n', 'true'], capture_output=True, timeout=10)
    if probe.returncode:
        authenticated = run(['sudo', '-S', '-p', '', '-v'],
                            input=password + b'\n', capture_output=True, timeout=20)
        if authenticated.returncode:
            return subprocess.CompletedProcess([], authenticated.returncode,
                       json.dumps({'status':'sudo_authentication_failed'}).encode()+b'\n', b'')
    # The JSON is the only input to the privileged program. A policy that does
    # not permit reusing the authentication fails here before program startup.
    return run(['sudo', '-n', 'python3', '-c', program], input=payload,
               capture_output=True, timeout=240)

if __name__ == '__main__':
    try:
        password = sys.stdin.buffer.readline().rstrip(b'\r\n')
        payload = sys.stdin.buffer.read()
        result = run_privileged(sys.argv[1], payload, password)
        sys.stdout.buffer.write(result.stdout or b'')
        if not result.stdout and result.returncode:
            print(json.dumps({'status':'privileged_collector_install_failed'}))
        raise SystemExit(result.returncode)
    except (ValueError, subprocess.TimeoutExpired):
        print(json.dumps({'status':'sudo_transport_failed'}))
        raise SystemExit(1)
'''


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='shackubu.home.arpa')
    parser.add_argument('--gateway')
    parser.add_argument('--sudo-password-stdin', action='store_true', help='Read the authorised remote sudo password from stdin; never put it in argv')
    args = parser.parse_args()
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}', args.host):
        parser.error('Invalid collector hostname')
    if args.gateway is not None and not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', args.gateway):
        parser.error('Invalid gateway name')
    project = Path(__file__).resolve().parents[1]
    files = {path.name: path.read_text(encoding='utf-8-sig') for path in sorted((project / 'healthdb').glob('*.py'))}
    version = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:16]
    payload = json.dumps({'files': files, 'version': version, 'gateway': args.gateway}).encode()
    sudo = 'sudo -n python3 -c '
    if args.sudo_password_stdin:
        password = sys.stdin.readline().rstrip('\n')
        if not password:
            parser.error('Remote sudo password was not supplied on stdin')
        payload = password.encode() + b'\n' + payload
        sudo = 'python3 -c ' + shlex.quote(SUDO_INPUT) + ' '
    result = subprocess.run(
        ['wsl', '-d', 'Ubuntu-24.04', '--', 'ssh', '-T', '-o', 'BatchMode=yes',
         'megan@'+args.host, sudo + shlex.quote(REMOTE)],
        input=payload, timeout=240,
    )
    raise SystemExit(result.returncode)
