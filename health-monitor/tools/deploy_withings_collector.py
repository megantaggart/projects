"""Deploy the ordinary-user automatic collector, with code and state on NAS."""

import hashlib
import json
from pathlib import Path
import shlex
import subprocess


REMOTE = r"""
import datetime, hashlib, json, pathlib, pwd, subprocess, sys, time, traceback
payload = json.load(sys.stdin)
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


if __name__ == '__main__':
    project = Path(__file__).resolve().parents[1]
    files = {path.name: path.read_text(encoding='utf-8-sig') for path in sorted((project / 'healthdb').glob('*.py'))}
    version = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:16]
    result = subprocess.run(
        ['wsl', '-d', 'Ubuntu-24.04', '--', 'ssh', '-T', '-o', 'BatchMode=yes',
         'megan@shackubu.home.arpa', 'sudo -n python3 -c ' + shlex.quote(REMOTE)],
        input=json.dumps({'files': files, 'version': version}).encode(), timeout=240,
    )
    raise SystemExit(result.returncode)
