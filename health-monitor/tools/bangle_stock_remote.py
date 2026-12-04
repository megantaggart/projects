"""Preserve stock watch history on NAS, with a separate explicit disable gate.

Default writes a plan without radio access. --archive only reads reviewed stock
sources. --disable requires private NAS approval and accepted replacement proof;
it changes only health.boot.js and never removes a history file. --check detects
restoration without repairing it. Source bytes and diagnostics stay on NAS.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess

try:
    from .bangle_remote import DEFAULT_HOST, FUNCTIONS, GUARD, valid_host
    from .deploy_bangle_sync import NAS_CODE_GUARD
except ImportError:
    from bangle_remote import DEFAULT_HOST, FUNCTIONS, GUARD, valid_host
    from deploy_bangle_sync import NAS_CODE_GUARD


MODES = {'plan', 'archive', 'disable', 'check'}
STATUSES = {'stock_plan_prepared', 'stock_archive_saved', 'stock_archive_changed',
            'stock_disabled_verified_not_reloaded', 'stock_logging_disabled',
            'stock_logging_restored', 'stock_check_unconfigured',
            'stock_disable_recovery_required', 'stock_failed'}
SOURCES = tuple('healthdb/' + name + '.py' for name in (
    '__init__', 'storage', 'gateway_paths', 'bluetooth_adapter', 'bangle',
    'bangle_transport', 'bangle_capture', 'bangle_agent', 'bangle_stock')) + ('tools/install_bangle.py',)

APP = GUARD + NAS_CODE_GUARD + r'''
import json, runpy, sys
request = json.load(sys.stdin)
if (set(request) != {'directory', 'gateway', 'mode'}
        or request['mode'] not in {'plan', 'archive', 'disable', 'check'}):
    raise ValueError('Invalid stock operation request')
directory = require_network_code(request['directory'])
sys.path.insert(0, str(directory))
os.environ['HEALTHDB_GATEWAY'] = request['gateway']
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
sys.argv = ['healthdb.bangle_stock', '--' + request['mode']]
runpy.run_module('healthdb.bangle_stock', run_name='__main__')
'''

REMOTE_FUNCTIONS = r'''
REQUIRED = {'healthdb/__init__.py', 'healthdb/storage.py', 'healthdb/gateway_paths.py',
            'healthdb/bluetooth_adapter.py', 'healthdb/bangle.py', 'healthdb/bangle_transport.py',
            'healthdb/bangle_capture.py', 'healthdb/bangle_agent.py', 'healthdb/bangle_stock.py',
            'tools/install_bangle.py'}

def bundle_version(files):
    if (not isinstance(files, dict) or set(files) != REQUIRED
            or any(not isinstance(source, str) for source in files.values())
            or sum(len(source.encode('utf-8')) for source in files.values()) > 2 * 1048576):
        raise ValueError('Invalid code-only stock bundle')
    for name, source in files.items():
        compile(source, name, 'exec')
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

def execute_stock(payload, app, statuses):
    if (not isinstance(payload, dict) or set(payload) != {'files', 'version', 'mode'}
            or payload['mode'] not in {'plan', 'archive', 'disable', 'check'}
            or bundle_version(payload['files']) != payload['version']):
        raise ValueError('Invalid bounded stock request')
    interpreter, gateway = runtime()
    bootstrap = {'__name__': 'nas_storage_bootstrap'}
    exec(payload['files']['healthdb/storage.py'], bootstrap)
    root, guard = bootstrap['data_root'](), bootstrap['require_nas_path']
    directory = guard(root / 'devices' / 'bangle2' / 'stock-code' / payload['version'])
    directory.mkdir(parents=True, exist_ok=True)
    for name, source in payload['files'].items():
        destination = guard(directory / name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        raw = source.encode('utf-8')
        try:
            previous = destination.read_bytes()
        except FileNotFoundError:
            with guard(destination).open('xb') as output:
                output.write(raw); output.flush(); os.fsync(output.fileno())
        else:
            if previous != raw:
                raise ValueError('Immutable stock code conflict')
        if guard(destination).read_bytes() != raw:
            raise OSError('NAS stock code readback differs')
    environment = dict(os.environ, HEALTHDB_GATEWAY=gateway, PYTHONDONTWRITEBYTECODE='1')
    environment.pop('PYTHONPATH', None)
    result = subprocess.run([interpreter, '-I', '-c', app], env=environment,
        input=json.dumps({'directory': str(directory), 'gateway': gateway, 'mode': payload['mode']}).encode(),
        capture_output=True, timeout=1860)
    logs = guard(root / 'devices' / 'bangle2' / 'stock-health')
    logs.mkdir(parents=True, exist_ok=True)
    for suffix, raw in [('stdout', result.stdout), ('stderr', result.stderr)]:
        with guard(logs / ('last-operation.' + suffix + '.log')).open('wb') as output:
            output.write(raw); output.flush(); os.fsync(output.fileno())
    summary = safe_summary(result.stdout, statuses, 'stock_failed', True)
    return summary, 1 if result.returncode or summary['status'] == 'stock_failed' else 0
'''


def bundle(project=None):
    project = Path(project) if project is not None else Path(__file__).resolve().parents[1]
    files = {name: (project / name).read_text(encoding='utf-8-sig') for name in SOURCES}
    namespace = {}
    exec(FUNCTIONS + REMOTE_FUNCTIONS, namespace)
    return files, namespace['bundle_version'](files)


def worker_code():
    return GUARD + FUNCTIONS + REMOTE_FUNCTIONS + f'''
try:
    _summary, _code = execute_stock(json.load(sys.stdin), {APP!r}, {sorted(STATUSES)!r})
except BaseException:
    _summary, _code = {{'status': 'stock_failed', 'details_saved_on_nas': False}}, 1
print(json.dumps(_summary))
raise SystemExit(_code)
'''


def remote_bootstrap():
    # Only public code/options are read here. Private reads start in GUARD's
    # verified ordinary-user, nondumpable, zero-swap systemd unit.
    return f'''
import ctypes, json, resource, subprocess, sys, uuid
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
_libc = ctypes.CDLL(None)
assert _libc.prctl(4, 0, 0, 0, 0) == 0 and _libc.prctl(3, 0, 0, 0, 0) == 0
try:
    _payload = json.load(sys.stdin)
    _worker = _payload.pop('worker')
    assert isinstance(_worker, str) and len(_worker) <= 131072
    assert _payload.get('mode') in {sorted(MODES)!r}
    _result = subprocess.run(['systemd-run', '--user', '--quiet', '--wait', '--pipe', '--collect',
        '--unit=health-bangle-stock-' + uuid.uuid4().hex,
        '--property=MemorySwapMax=0', '--property=MemoryMax=256M', '--property=LimitCORE=0',
        '--property=NoNewPrivileges=yes', '--property=RuntimeMaxSec=1920',
        '/usr/bin/python3', '-I', '-c', _worker],
        input=json.dumps(_payload).encode(), capture_output=True, timeout=1935)
    _summary = json.loads(_result.stdout)
    assert set(_summary) == {{'status', 'details_saved_on_nas'}}
    assert _summary['status'] in {sorted(STATUSES)!r} and type(_summary['details_saved_on_nas']) is bool
    _code = 1 if _result.returncode or _summary['status'] == 'stock_failed' else 0
except BaseException:
    _summary, _code = {{'status': 'stock_failed', 'details_saved_on_nas': False}}, 1
print(json.dumps(_summary))
raise SystemExit(_code)
'''


def run_remote(payload, host):
    try:
        valid_host(host)
        command = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                   '-o', 'ControlMaster=no', '-o', 'ControlPath=none', 'megan@' + host,
                   'python3 -I -c ' + shlex.quote(remote_bootstrap())]
        if os.name == 'nt':
            command = ['wsl', '-d', 'Ubuntu-24.04', '--', *command]
        result = subprocess.run(command, input=json.dumps(dict(payload, worker=worker_code())).encode(),
                                capture_output=True, timeout=1955)
        summary = json.loads(result.stdout)
        if (not isinstance(summary, dict) or set(summary) != {'status', 'details_saved_on_nas'}
                or summary['status'] not in STATUSES or type(summary['details_saved_on_nas']) is not bool):
            raise ValueError('Invalid fixed stock summary')
        print(json.dumps(summary))
        return 1 if result.returncode or summary['status'] == 'stock_failed' else 0
    except Exception:
        print(json.dumps({'status': 'stock_failed', 'details_saved_on_nas': False}))
        return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', type=valid_host, default=DEFAULT_HOST)
    modes = parser.add_mutually_exclusive_group()
    for mode in ('plan', 'archive', 'disable', 'check'):
        modes.add_argument('--' + mode, action='store_true')
    args = parser.parse_args(argv)
    try:
        files, version = bundle()
        mode = next((name for name in ('archive', 'disable', 'check') if getattr(args, name)), 'plan')
        return run_remote({'files': files, 'version': version, 'mode': mode}, args.host)
    except Exception:
        print(json.dumps({'status': 'stock_failed', 'details_saved_on_nas': False}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
