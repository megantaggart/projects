"""Upload code and run a bounded BLE check on the local collector.

Only code is sent from this computer. Device identifiers and diagnostics remain
on NAS. Explicit flags enable temporary LE mode, pairing, setup and local-key
provisioning. Controller settings are restored afterward; no mode resets the scale.
"""

import argparse
import json
import re
from pathlib import Path
import shlex
import subprocess


REMOTE = r'''
import datetime, json, os, subprocess, sys, uuid
payload = json.load(sys.stdin)
if payload.get('gateway'):
    os.environ['HEALTHDB_GATEWAY'] = payload['gateway']
namespace = {'__name__': 'storage_bootstrap'}
exec(payload['storage.py'], namespace)
root = namespace['data_root']()
guard = namespace['require_nas_path']
code_root = guard(root / 'devices' / 'gateways' / payload['gateway'] / 'reader-code' if payload.get('gateway') else root / 'devices' / 'reader-code')
package = guard(code_root / 'healthdb')
package.mkdir(parents=True, exist_ok=True)
for name in ('__init__.py', 'storage.py', 'gateway_paths.py', 'bluetooth_adapter.py', 'withings_probe.py', 'withings_agent.py', 'withings_session.py', 'withings_auth.py'):
    guard(package / name).write_text(payload.get(name, ''))
sys.path.insert(0, str(code_root))
import asyncio
from healthdb.bluetooth_adapter import resolve_identity, require_identity
from healthdb.gateway_paths import withings_profile
profile = json.loads(guard(withings_profile(root)).read_text())
controller = asyncio.run(resolve_identity(profile))
adapter = controller['name']
environment = dict(os.environ, PYTHONPATH=str(code_root), PYTHONDONTWRITEBYTECODE='1')
command = ['/home/megan/projects/health-monitor-reader/.venv/bin/python', '-m']
if payload.get('check_agent'):
    command += ['healthdb.withings_agent']
else:
    command += ['healthdb.withings_probe', '--scan-seconds', str(payload['scan_seconds'])]
    if payload.get('allow_pairing'):
        command.append('--allow-pairing')
    if payload.get('complete_setup'):
        command.append('--complete-setup')
    if payload.get('provision_local_key'):
        command.append('--provision-local-key')
    if payload.get('capture'):
        command.append('--capture')
settings = {'operations': [], 'started_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}
original_flags = None
def management(*args):
    if args and args[0] in ('power', 'bredr', 'ssp'):
        asyncio.run(require_identity(adapter, controller['address']))
    result = subprocess.run(['sudo', '-n', 'btmgmt', '-i', adapter[3:], *args], capture_output=True, text=True, timeout=10)
    settings['operations'].append({'command': list(args), 'exit_code': result.returncode,
                                   'output': result.stdout + result.stderr})
    return result
try:
    if payload.get('low_energy'):
        connected = subprocess.run(['bluetoothctl', 'devices', 'Connected'], capture_output=True, text=True, timeout=10)
        assert connected.returncode == 0 and not any(x.startswith('Device ') for x in connected.stdout.splitlines()), 'Another Bluetooth device is connected'
        result = management('info')
        assert result.returncode == 0
        original_flags = result.stdout.split('current settings:')[-1].splitlines()[0].split()
        for args in [('power', 'off'), ('bredr', 'off'), ('power', 'on')]:
            assert management(*args).returncode == 0
        flags = management('info').stdout.split('current settings:')[-1].splitlines()[0].split()
        assert 'le' in flags and 'br/edr' not in flags
    child = subprocess.run(command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=payload['scan_seconds'] + (265 if payload.get('complete_setup') else 145))
finally:
    if original_flags is not None:
        try:
            management('power', 'off')
            for option, flag in [('bredr', 'br/edr'), ('ssp', 'ssp')]:
                management(option, 'on' if flag in original_flags else 'off')
            if 'powered' in original_flags:
                management('power', 'on')
            restored = management('info').stdout.split('current settings:')[-1].splitlines()[0].split()
            settings['original_settings_restored'] = set(restored) == set(original_flags)
        except Exception as error:
            settings.update(original_settings_restored=False, restoration_error_type=type(error).__name__)
        finally:
            guard(root / 'devices' / ('withings-controller-check-' + uuid.uuid4().hex + '.json')).write_text(json.dumps(settings, indent=2))
        assert settings['original_settings_restored'], 'Bluetooth setting restoration needs review'
if child.returncode:
    guard(root / 'devices' / 'withings-reader-error.log').write_bytes(child.stderr)
    print(json.dumps({'status': 'reader_failed', 'details_saved_on_nas': True}))
else:
    # The probe prints only a fixed, non-sensitive summary. Validate the shape.
    result = json.loads(child.stdout)
    assert set(result) in ({'status', 'firmware_available', 'reply_received', 'details_saved_on_nas'},
                           {'status', 'details_saved_on_nas'})
    print(json.dumps(result))
raise SystemExit(child.returncode)
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='shackubu.home.arpa', help='Existing authorised collector SSH host')
    parser.add_argument('--gateway', help='Use this gateway-specific NAS profile and BlueZ receipt')
    parser.add_argument('--scan-seconds', type=int, default=30, choices=range(1, 121), metavar='1..120')
    parser.add_argument('--allow-pairing', action='store_true')
    parser.add_argument('--complete-setup', action='store_true')
    parser.add_argument('--provision-local-key', action='store_true')
    parser.add_argument('--capture', action='store_true')
    parser.add_argument('--low-energy', action='store_true', help='Temporarily select LE, restoring original controller settings afterward')
    parser.add_argument('--check-agent', action='store_true', help='Verify NAS key storage and temporary agent registration without connecting')
    args = parser.parse_args()
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}', args.host):
        parser.error('Invalid collector hostname')
    if args.gateway is not None and not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', args.gateway):
        parser.error('Invalid gateway name')
    project = Path(__file__).resolve().parents[1]
    payload = {name: (project / 'healthdb' / name).read_text(encoding='utf-8-sig')
               for name in ('__init__.py', 'storage.py', 'gateway_paths.py', 'bluetooth_adapter.py', 'withings_probe.py', 'withings_agent.py', 'withings_session.py', 'withings_auth.py')}
    payload['gateway'] = args.gateway
    payload['scan_seconds'] = args.scan_seconds
    payload.update(allow_pairing=args.allow_pairing, low_energy=args.low_energy, check_agent=args.check_agent,
                   complete_setup=args.complete_setup, provision_local_key=args.provision_local_key, capture=args.capture)
    remote_command = '/home/megan/projects/health-monitor-reader/.venv/bin/python -c ' + shlex.quote(REMOTE)
    result = subprocess.run(
        ['wsl', '-d', 'Ubuntu-24.04', '--', 'ssh', '-T', '-o', 'BatchMode=yes',
         'megan@'+args.host, remote_command],
        input=json.dumps(payload).encode(), timeout=args.scan_seconds + (320 if args.complete_setup else 200),
    )
    raise SystemExit(result.returncode)


if __name__ == '__main__':
    main()
