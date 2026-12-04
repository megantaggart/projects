"""Deploy code-only NAS watch sync; default is an idle gateway preflight.

Only explicit --install-service enables a persistent ordinary-user reader.
Private profiles, radio identifiers, replies and diagnostics remain on NAS.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess

try:
    from .bangle_remote import DEFAULT_HOST, FUNCTIONS, GUARD, valid_host
except ImportError:
    from bangle_remote import DEFAULT_HOST, FUNCTIONS, GUARD, valid_host

STATUSES = {"sync_preflight_ready", "sync_complete", "sync_service_installed",
            "sync_linger_required", "sync_timeout", "sync_failed"}
SERVICE = "health-monitor-bangle.service"
MODES = {"preflight", "once", "install-service"}

# This guard runs before importing any module from the NAS code directory.
# Kernel FD mount identity prevents a hidden local/nested mount being accepted.
NAS_CODE_GUARD = r'''
import pathlib, os

def require_network_code(directory):
    directory = pathlib.Path(directory)
    if not directory.is_absolute() or '..' in directory.parts:
        raise ValueError('Unsafe code directory')
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mount_id = next(line.split(':', 1)[1].strip() for line in
                        pathlib.Path('/proc/self/fdinfo/' + str(descriptor)).read_text().splitlines()
                        if line.startswith('mnt_id:'))
        matches = []
        for line in pathlib.Path('/proc/self/mountinfo').read_text().splitlines():
            before, separator, after = line.partition(' - ')
            fields, filesystem = before.split(), after.split()
            if fields and fields[0] == mount_id:
                matches.append(filesystem[0] if separator and filesystem else '')
        if len(matches) != 1 or matches[0] not in {'cifs', 'smb3', 'nfs', 'nfs4'}:
            raise ValueError('NAS code directory is not on a network filesystem')
    finally:
        os.close(descriptor)
    return directory
'''

APP = GUARD + NAS_CODE_GUARD + r'''
import json, runpy, sys
request = json.load(sys.stdin)
if set(request) != {'directory', 'gateway', 'mode'} or request['mode'] not in {'preflight', 'once'}:
    raise ValueError('Invalid protected execution request')
directory = require_network_code(request['directory'])
sys.path.insert(0, str(directory))
os.environ['HEALTHDB_GATEWAY'] = request['gateway']
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
sys.argv = ['healthdb.bangle_sync', '--' + request['mode']]
runpy.run_module('healthdb.bangle_sync', run_name='__main__')
'''

SERVICE_APP = GUARD + NAS_CODE_GUARD + r'''
import runpy, sys
directory = require_network_code(os.environ['PYTHONPATH'])
sys.path.insert(0, str(directory))
sys.argv = ['healthdb.bangle_sync']
runpy.run_module('healthdb.bangle_sync', run_name='__main__')
'''

REMOTE_FUNCTIONS = r'''
import stat, uuid

SERVICE = 'health-monitor-bangle.service'
MODES = {'preflight', 'once', 'install-service'}
STATUSES = {'sync_preflight_ready', 'sync_complete', 'sync_service_installed',
            'sync_linger_required', 'sync_timeout', 'sync_failed'}
REQUIRED = {'healthdb/__init__.py', 'healthdb/storage.py', 'healthdb/runtime_guard.py',
            'healthdb/gateway_paths.py', 'healthdb/bangle_capture.py', 'healthdb/bangle_agent.py',
            'healthdb/bangle_sync.py', 'healthdb/store.py'}

def bundle_version(files):
    if (not isinstance(files, dict) or not REQUIRED <= set(files)
            or any(not re.fullmatch(r'healthdb/(?:[a-z][a-z0-9_]*|__init__|__main__)\.py', name)
                   or not isinstance(source, str) for name, source in files.items())
            or sum(len(source.encode('utf-8')) for source in files.values()) > 8 * 1048576):
        raise ValueError('Invalid code-only package')
    for name, source in files.items():
        compile(source, name, 'exec')
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

def systemd_quote(value):
    if '\x00' in value:
        raise ValueError('Invalid systemd argument')
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$').replace('\n', '\\n').replace('\r', '\\r') + '"'

def render_service(interpreter, gateway, directory, service_app):
    if (not re.fullmatch(r'/home/megan/[A-Za-z0-9_./-]+/python(?:[0-9]+(?:\.[0-9]+)*)?', interpreter)
            or '..' in pathlib.PurePosixPath(interpreter).parts
            or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', gateway)
            or not pathlib.PurePosixPath(directory).is_absolute()
            or '..' in pathlib.PurePosixPath(directory).parts):
        raise ValueError('Unsafe service runtime')
    return ('# Managed by health-monitor deploy_bangle_sync.py\n'
            '[Unit]\nDescription=NAS-only authenticated Bangle watch sync\n'
            'After=network-online.target\nStartLimitIntervalSec=0\n\n'
            '[Service]\nType=simple\n'
            'ExecStart=' + ' '.join(systemd_quote(value) for value in [interpreter, '-I', '-c', service_app]) + '\n'
            'Environment=' + systemd_quote('PYTHONPATH=' + str(directory)) + '\n'
            'Environment=' + systemd_quote('HEALTHDB_GATEWAY=' + gateway) + '\n'
            'Environment=PYTHONDONTWRITEBYTECODE=1\n'
            'MemorySwapMax=0\nMemoryMax=256M\nLimitCORE=0\nNoNewPrivileges=yes\n'
            'UMask=0077\nRestart=on-failure\nRestartSec=30s\nTimeoutStopSec=35s\n'
            'StandardOutput=null\nStandardError=null\n\n[Install]\nWantedBy=default.target\n')

def unit_is_ours(path):
    if path.is_symlink():
        raise ValueError('Refusing a symlink service file')
    try:
        metadata = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid():
        raise ValueError('Refusing an unowned service file')
    previous = path.read_text()
    if not previous.startswith('# Managed by health-monitor deploy_bangle_sync.py\n'):
        raise ValueError('Refusing an unrelated service file')
    return previous

def write_public_unit(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.parent.stat().st_uid != os.geteuid():
        raise ValueError('User unit directory is not owned by the reader')
    temporary = path.with_name('.bangle-' + uuid.uuid4().hex + '.service')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, 'w') as output:
            output.write(text); output.flush(); os.fsync(output.fileno())
        os.replace(temporary, path)
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(descriptor)
        finally: os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)

def verify_service(properties, directory, gateway):
    expected = {'ActiveState':'active', 'UnitFileState':'enabled', 'MemorySwapMax':'0',
                'MemoryMax':'268435456', 'LimitCORE':'0', 'NoNewPrivileges':'yes',
                'StandardOutput':'null', 'StandardError':'null'}
    environment = dict(token.split('=', 1) for token in shlex.split(properties.get('Environment', '')) if '=' in token)
    if (any(properties.get(key) != value for key, value in expected.items())
            or not properties.get('MainPID', '').isdigit() or int(properties['MainPID']) <= 1
            or properties.get('FragmentPath') != str(pathlib.Path.home() / '.config/systemd/user' / SERVICE)
            or properties.get('DropInPaths', '')
            or environment.get('PYTHONPATH') != str(directory)
            or environment.get('HEALTHDB_GATEWAY') != gateway):
        raise ValueError('Persistent service protections were not verified')

def execute_sync(payload, app, service_app):
    if not isinstance(payload, dict) or set(payload) != {'files', 'version', 'mode'} or payload['mode'] not in MODES:
        raise ValueError('Invalid deployment operation')
    version = bundle_version(payload['files'])
    if payload['version'] != version:
        raise ValueError('Code fingerprint differs')
    interpreter, gateway = runtime()
    import pwd
    if pwd.getpwuid(os.geteuid()).pw_name != 'megan':
        raise ValueError('The existing ordinary reader account is required')
    bootstrap = {'__name__':'nas_storage_bootstrap'}
    exec(payload['files']['healthdb/storage.py'], bootstrap)
    root, guard = bootstrap['data_root'](), bootstrap['require_nas_path']
    directory = guard(root / 'collectors' / 'bangle' / version)
    directory.mkdir(parents=True, exist_ok=True)
    logs = guard(root / 'devices' / 'bangle2' / 'deployments' / uuid.uuid4().hex)
    logs.mkdir(parents=True, exist_ok=False)
    def save(name, raw):
        target = guard(logs / name)
        with target.open('xb') as output:
            output.write(raw); output.flush(); os.fsync(output.fileno())
    def run(phase, command, **options):
        try:
            result = subprocess.run(command, capture_output=True, **options)
        except subprocess.TimeoutExpired as expired:
            save(phase + '.stdout.log', expired.stdout or b'')
            save(phase + '.stderr.log', expired.stderr or b'')
            raise
        save(phase + '.stdout.log', result.stdout)
        save(phase + '.stderr.log', result.stderr)
        return result
    save('request.json', json.dumps({'version':version, 'mode':payload['mode'], 'gateway':gateway}).encode())
    for name, source in payload['files'].items():
        destination = guard(directory / name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        raw = source.encode('utf-8')
        try:
            previous = destination.read_bytes()
        except FileNotFoundError:
            with destination.open('xb') as output:
                output.write(raw); output.flush(); os.fsync(output.fileno())
        else:
            if previous != raw: raise ValueError('Immutable code conflict')
    def call(mode):
        environment = dict(os.environ, HEALTHDB_GATEWAY=gateway, PYTHONDONTWRITEBYTECODE='1')
        environment.pop('PYTHONPATH', None)
        result = run(mode, [interpreter, '-I', '-c', app], env=environment,
                     input=json.dumps({'directory':str(directory), 'gateway':gateway, 'mode':mode}).encode(),
                     timeout=180 if mode == 'once' else 60)
        try:
            summary = json.loads(result.stdout)
            expected = {'status', 'details_saved_on_nas'} | ({'files_imported', 'files_acknowledged', 'loss_review_required'} if mode == 'once' else set())
            if (set(summary) != expected or summary['status'] != ('sync_complete' if mode == 'once' else 'sync_preflight_ready')
                    or summary['details_saved_on_nas'] is not True
                    or mode == 'once' and (type(summary['loss_review_required']) is not bool
                        or any(type(summary[key]) is not int or summary[key] < 0
                               for key in ('files_imported', 'files_acknowledged')))):
                raise ValueError('Unexpected application summary')
        except (ValueError, TypeError, KeyError):
            return {'status':'sync_failed', 'details_saved_on_nas':True}, 1
        return {'status':summary['status'], 'details_saved_on_nas':True}, 1 if result.returncode else 0
    try:
        if payload['mode'] != 'install-service':
            return call(payload['mode'])
        linger = run('linger', ['loginctl', 'show-user', 'megan', '-p', 'Linger', '--value'], timeout=10)
        if linger.returncode or linger.stdout.strip() != b'yes':
            return {'status':'sync_linger_required', 'details_saved_on_nas':True}, 1
        summary, code = call('preflight')
        if code: return summary, code
        text = render_service(interpreter, gateway, str(directory), service_app)
        draft = guard(logs / SERVICE)
        with draft.open('x') as output:
            output.write(text); output.flush(); os.fsync(output.fileno())
        result = run('unit-verify', ['systemd-analyze', '--user', 'verify', str(draft)], timeout=20)
        if result.returncode: raise RuntimeError('Generated user unit was rejected')
        unit = pathlib.Path.home() / '.config/systemd/user' / SERVICE
        previous = unit_is_ours(unit)
        save('previous-unit.txt', (previous or '').encode())
        before = run('before', ['systemctl', '--user', 'show', SERVICE, '--no-pager',
                               '-p', 'ActiveState', '-p', 'UnitFileState', '-p', 'LoadState',
                               '-p', 'FragmentPath', '-p', 'DropInPaths'], timeout=10)
        old = dict(line.split('=', 1) for line in before.stdout.decode().splitlines() if '=' in line)
        if (old.get('DropInPaths', '') or previous is None and
                (old.get('LoadState') != 'not-found' or old.get('FragmentPath', ''))
                or previous is not None and (before.returncode or old.get('LoadState') != 'loaded'
                                             or old.get('FragmentPath') != str(unit))):
            raise ValueError('An unrelated or ambiguous service configuration exists')
        write_public_unit(unit, text)
        try:
            for phase, command in [('reload', ['daemon-reload']), ('enable', ['enable', SERVICE]), ('start', ['restart', SERVICE])]:
                if run(phase, ['systemctl', '--user', *command], timeout=40).returncode:
                    raise RuntimeError('Persistent user service failed to start')
            keys = ['ActiveState', 'MainPID', 'UnitFileState', 'Environment', 'MemorySwapMax', 'MemoryMax',
                    'LimitCORE', 'NoNewPrivileges', 'StandardOutput', 'StandardError', 'FragmentPath', 'DropInPaths']
            result = run('verify', ['systemctl', '--user', 'show', SERVICE, '--no-pager',
                                    *[value for key in keys for value in ('-p', key)]], timeout=10)
            if result.returncode: raise RuntimeError('Persistent user service was not readable')
            verify_service(dict(line.split('=', 1) for line in result.stdout.decode().splitlines() if '=' in line), directory, gateway)
            linger_after = run('linger-after', ['loginctl', 'show-user', 'megan', '-p', 'Linger', '--value'], timeout=10)
            if linger_after.returncode or linger_after.stdout.strip() != b'yes':
                raise RuntimeError('Boot persistence no longer verified')
        except BaseException:
            # Restore only this managed service, never the scale reader/radio.
            run('rollback-stop', ['systemctl', '--user', 'stop', SERVICE], timeout=40)
            if previous is None:
                run('rollback-disable', ['systemctl', '--user', 'disable', SERVICE], timeout=10)
                unit.unlink(missing_ok=True)
            else:
                write_public_unit(unit, previous)
                if old.get('UnitFileState') != 'enabled':
                    run('rollback-disable', ['systemctl', '--user', 'disable', SERVICE], timeout=10)
            run('rollback-reload', ['systemctl', '--user', 'daemon-reload'], timeout=10)
            if previous is not None and old.get('ActiveState') == 'active':
                run('rollback-start', ['systemctl', '--user', 'start', SERVICE], timeout=40)
            raise
        return {'status':'sync_service_installed', 'details_saved_on_nas':True}, 0
    except subprocess.TimeoutExpired:
        return {'status':'sync_timeout', 'details_saved_on_nas':True}, 1
    except BaseException as failure:
        save('failure.json', json.dumps({'phase':'deployment', 'error_type':type(failure).__name__}).encode())
        return {'status':'sync_failed', 'details_saved_on_nas':True}, 1
'''


def bundle(project=None):
    project = Path(project) if project is not None else Path(__file__).resolve().parents[1]
    files = {"healthdb/" + path.name:path.read_text(encoding="utf-8-sig")
             for path in sorted((project / "healthdb").glob("*.py"))}
    namespace = {}
    exec(FUNCTIONS + REMOTE_FUNCTIONS, namespace)
    return files, namespace["bundle_version"](files)


def worker_code():
    return GUARD + FUNCTIONS + REMOTE_FUNCTIONS + f'''
try:
    _summary, _code = execute_sync(json.load(sys.stdin), {APP!r}, {SERVICE_APP!r})
except BaseException:
    _summary, _code = {{'status':'sync_failed', 'details_saved_on_nas':False}}, 1
print(json.dumps(_summary))
raise SystemExit(_code)
'''


def remote_bootstrap():
    # This outer process sees only public source/options. Private reads begin in
    # the verified zero-swap ordinary-user systemd worker, after GUARD.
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
        '--unit=health-bangle-deploy-' + uuid.uuid4().hex,
        '--property=MemorySwapMax=0', '--property=MemoryMax=256M', '--property=LimitCORE=0',
        '--property=NoNewPrivileges=yes', '--property=RuntimeMaxSec=240',
        '/usr/bin/python3', '-I', '-c', _worker],
        input=json.dumps(_payload).encode(), capture_output=True, timeout=255)
    _summary = json.loads(_result.stdout)
    assert set(_summary) == {{'status', 'details_saved_on_nas'}}
    assert _summary['status'] in {sorted(STATUSES)!r} and type(_summary['details_saved_on_nas']) is bool
    _code = 1 if _result.returncode or _summary['status'] in {{'sync_failed', 'sync_timeout', 'sync_linger_required'}} else 0
except BaseException:
    _summary, _code = {{'status':'sync_failed', 'details_saved_on_nas':False}}, 1
print(json.dumps(_summary))
raise SystemExit(_code)
'''


def run_remote(payload, host):
    try:
        valid_host(host)
        command = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                   "-o", "ControlMaster=no", "-o", "ControlPath=none", "megan@" + host,
                   "python3 -I -c " + shlex.quote(remote_bootstrap())]
        if os.name == "nt":
            command = ["wsl", "-d", "Ubuntu-24.04", "--", *command]
        public_request = dict(payload, worker=worker_code())
        result = subprocess.run(command, input=json.dumps(public_request).encode(), capture_output=True, timeout=275)
        summary = json.loads(result.stdout)
        if (not isinstance(summary, dict) or set(summary) != {"status", "details_saved_on_nas"}
                or summary["status"] not in STATUSES or type(summary["details_saved_on_nas"]) is not bool):
            raise ValueError("Invalid fixed remote summary")
        print(json.dumps(summary))
        return 1 if result.returncode or summary["status"] in {"sync_failed", "sync_timeout", "sync_linger_required"} else 0
    except Exception:
        print(json.dumps({"status":"sync_failed", "details_saved_on_nas":False}))
        return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=valid_host, default=DEFAULT_HOST)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preflight", action="store_true")
    modes.add_argument("--once", action="store_true")
    modes.add_argument("--install-service", action="store_true")
    args = parser.parse_args(argv)
    try:
        files, version = bundle()
        mode = "install-service" if args.install_service else "once" if args.once else "preflight"
        return run_remote({"files":files, "version":version, "mode":mode}, args.host)
    except Exception:
        print(json.dumps({"status":"sync_failed", "details_saved_on_nas":False}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
