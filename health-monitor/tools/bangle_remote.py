"""Code-only Bangle transport; private work stays in a protected gateway unit."""

import json
import os
import re
import shlex
import subprocess


DEFAULT_HOST = "k3s-cp-03.home.arpa"
INSTALL_PROCESS_TIMEOUT_SECONDS = 630
INSTALL_WORKER_TIMEOUT_SECONDS = 660
INSTALL_TRANSPORT_TIMEOUT_SECONDS = 720
CHECK_STATUSES = {"preflight_ready", "dependencies_missing", "profile_prepared", "discovery_saved",
                  "capture_saved", "idle_identified", "capture_failed", "reconnect_limit_reached", "check_failed"}
INSTALL_STATUSES = {"install_plan_prepared", "already_authenticated", "authenticated_pairing_saved_on_nas",
                    "already_installed_verified", "installed_verified_not_started", "audit_saved", "install_check_failed"}

GUARD = r'''
import ctypes, os, pathlib, resource
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
_libc = ctypes.CDLL(None, use_errno=True)
assert _libc.prctl(4, 0, 0, 0, 0) == 0 and _libc.prctl(3, 0, 0, 0, 0) == 0
_relative = next(line.split(':', 2)[2] for line in pathlib.Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0::'))
_group = pathlib.Path('/sys/fs/cgroup') / _relative.lstrip('/')
assert _group.resolve().is_relative_to(pathlib.Path('/sys/fs/cgroup'))
assert (_group / 'memory.swap.max').read_text().strip() == '0'
assert (_group / 'memory.swap.current').read_text().strip() == '0'
assert os.geteuid() != 0
'''

FUNCTIONS = f'INSTALL_PROCESS_TIMEOUT_SECONDS = {INSTALL_PROCESS_TIMEOUT_SECONDS!r}\n' + r'''
import hashlib, json, os, pathlib, re, shlex, subprocess, sys, traceback

def validate_runtime(properties, current_uid, account_uid, executable_check):
    if (properties.get('ActiveState') != 'active' or not properties.get('MainPID', '').isdigit()
            or int(properties['MainPID']) <= 1 or current_uid <= 0 or account_uid != current_uid
            or not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', properties.get('User', ''))):
        raise ValueError('An active ordinary-user scale reader is required')
    command = properties.get('ExecStart', '')
    match = re.fullmatch(r'\{ path=(/[^\s;]+) ; argv\[\]=([^;]+) ;.*\}', command)
    if not match or command.count('{') != 1 or command.count('}') != 1:
        raise ValueError('Unsupported scale reader command')
    interpreter, arguments = match.group(1), shlex.split(match.group(2))
    path = pathlib.PurePosixPath(interpreter)
    if (not interpreter.startswith('/home/' + properties['User'] + '/')
            or '..' in path.parts or str(path) != interpreter
            or not re.fullmatch(r'python(?:[0-9]+(?:\.[0-9]+)*)?', path.name)
            or arguments != [interpreter, '-m', 'healthdb.withings_collector']
            or not executable_check(interpreter)):
        raise ValueError('Scale reader interpreter is not verified')
    tokens = shlex.split(properties.get('Environment', ''))
    entries = [token.split('=', 1) for token in tokens if '=' in token]
    if len({entry[0] for entry in entries}) != len(entries):
        raise ValueError('Duplicate scale reader environment')
    gateway = dict(entries).get('HEALTHDB_GATEWAY', '')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', gateway):
        raise ValueError('A scoped scale reader gateway is required')
    return interpreter, gateway

def runtime():
    import pwd
    result = subprocess.run(['systemctl', 'show', 'health-monitor-withings.service', '--no-pager',
                             '-p', 'ExecStart', '-p', 'Environment', '-p', 'User', '-p', 'ActiveState', '-p', 'MainPID'],
                            capture_output=True, text=True, timeout=10, check=True)
    properties = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    account = pwd.getpwnam(properties.get('User', ''))
    return validate_runtime(properties, os.geteuid(), account.pw_uid,
                            lambda path: pathlib.Path(path).is_file() and os.access(path, os.X_OK))

def safe_summary(raw, statuses, failure, saved):
    try:
        summary = json.loads(raw)
        if (not isinstance(summary, dict) or set(summary) != {'status', 'details_saved_on_nas'}
                or summary['status'] not in statuses or type(summary['details_saved_on_nas']) is not bool):
            raise ValueError('Unexpected result schema')
        return summary
    except (ValueError, TypeError, KeyError):
        return {'status': failure, 'details_saved_on_nas': saved}

def checker_arguments(payload):
    arguments = payload['arguments']
    if not isinstance(arguments, list) or any(type(x) is not str for x in arguments):
        raise ValueError('Invalid checker arguments')
    bounds = {'--scan-seconds': (1, 120), '--capture-seconds': (1, 1200), '--reconnects': (0, 1)}
    modes = {'--prepare-profile', '--discover', '--capture'}
    seen, flags = {}, set()
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token in bounds:
            if token in seen or index + 1 >= len(arguments) or not arguments[index + 1].isdigit():
                raise ValueError('Invalid checker option')
            number = int(arguments[index + 1]); low, high = bounds[token]
            if not low <= number <= high:
                raise ValueError('Checker bound exceeded')
            seen[token] = number; index += 2
        elif token in modes | {'--export-backlog'} and token not in flags:
            flags.add(token); index += 1
        else:
            raise ValueError('Unexpected checker option')
    required = (seen.get('--scan-seconds', 15) + seen.get('--capture-seconds', 30) + 90) * (seen.get('--reconnects', 1) + 1) + 30
    if (len(flags & modes) > 1 or '--export-backlog' in flags and '--capture' not in flags
            or type(payload['timeout']) is not int or not required <= payload['timeout'] <= 3000):
        raise ValueError('Unsafe checker operation or deadline')
    return arguments, payload['timeout']

def installer_arguments(payload):
    if payload.get('mode') not in {'plan', 'pair', 'audit', 'install'}:
        raise ValueError('Unknown installer mode')
    arguments = [] if payload['mode'] == 'plan' else ['--' + payload['mode']]
    timeout = INSTALL_PROCESS_TIMEOUT_SECONDS if payload['mode'] == 'install' else 210
    if type(payload.get('profile_variant', False)) is not bool:
        raise ValueError('Profile variant permission must be boolean')
    if payload.get('profile_variant'):
        if payload['mode'] not in {'plan', 'install'}:
            raise ValueError('Profile variant is not an audit or pairing action')
        arguments.append('--profile-variant')
    return arguments, timeout

def execute(payload, kind, app, statuses):
    interpreter, gateway = runtime()
    prefix = 'healthdb/' if kind == 'install' else ''
    modules = {'__init__.py', 'storage.py', 'gateway_paths.py', 'bluetooth_adapter.py',
               'bangle.py', 'bangle_transport.py', 'bangle_capture.py', 'bangle_agent.py'}
    allowed = {prefix + name for name in modules}
    if kind == 'install':
        allowed |= {'tools/install_bangle.py', 'devices/bangle2/healthmon.boot.js'}
    if not isinstance(payload.get('files'), dict) or set(payload['files']) != allowed:
        raise ValueError('Unexpected code bundle')
    for name, source in payload['files'].items():
        if not isinstance(source, str):
            raise ValueError('Code source must be text')
        if name.endswith('.py'): compile(source, name, 'exec')
    if kind == 'check':
        arguments, timeout = checker_arguments(payload)
    else:
        arguments, timeout = installer_arguments(payload)
    bootstrap = {'__name__': 'nas_storage_bootstrap'}
    exec(payload['files'][prefix + 'storage.py'], bootstrap)
    root, guard = bootstrap['data_root'](), bootstrap['require_nas_path']
    version = hashlib.sha256(json.dumps(payload['files'], sort_keys=True).encode()).hexdigest()[:16]
    directory = guard(root / 'devices' / 'bangle2' / ('installer-code' if kind == 'install' else 'code') / version)
    directory.mkdir(parents=True, exist_ok=True)
    for name, source in payload['files'].items():
        destination = guard(directory / (name if kind == 'install' else 'healthdb/' + name))
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            previous = destination.read_text(encoding='utf-8')
        except FileNotFoundError:
            with destination.open('x', encoding='utf-8') as output:
                output.write(source); output.flush(); os.fsync(output.fileno())
        else:
            if previous != source: raise ValueError('Immutable code conflict')
    environment = dict(os.environ, HEALTHDB_GATEWAY=gateway, PYTHONDONTWRITEBYTECODE='1')
    environment.pop('PYTHONPATH', None)
    result = subprocess.run([interpreter, '-I', '-c', app], env=environment,
                            input=json.dumps({'directory': str(directory), 'gateway': gateway,
                                              'arguments': arguments, 'kind': kind}).encode(),
                            capture_output=True, timeout=timeout)
    logs = guard(root / 'devices' / 'bangle2')
    for suffix, raw in [('stdout', result.stdout), ('stderr', result.stderr)]:
        with guard(logs / ('last-' + kind + '.' + suffix + '.log')).open('wb') as output:
            output.write(raw); output.flush(); os.fsync(output.fileno())
    failure = 'check_failed' if kind == 'check' else 'install_check_failed'
    summary = safe_summary(result.stdout, statuses, failure, True)
    return summary, 1 if result.returncode or summary['status'] == failure else 0
'''

APP = GUARD + r'''
import json, runpy, sys
request = json.load(sys.stdin)
sys.path.insert(0, request['directory'])
os.environ['HEALTHDB_GATEWAY'] = request['gateway']
if request['kind'] == 'check':
    sys.argv = ['healthdb.bangle_capture', *request['arguments']]
    runpy.run_module('healthdb.bangle_capture', run_name='__main__')
else:
    sys.argv = [str(pathlib.Path(request['directory']) / 'tools/install_bangle.py'), *request['arguments']]
    runpy.run_path(sys.argv[0], run_name='__main__')
'''


def worker_code(kind):
    if kind not in {"check", "install"}:
        raise ValueError("Invalid remote operation")
    statuses = CHECK_STATUSES if kind == "check" else INSTALL_STATUSES
    failure = "check_failed" if kind == "check" else "install_check_failed"
    return GUARD + FUNCTIONS + f"\n_statuses = {sorted(statuses)!r}\n" + f"""
try:
    _summary, _code = execute(json.load(sys.stdin), {kind!r}, {APP!r}, _statuses)
except BaseException:
    _summary, _code = {{'status': {failure!r}, 'details_saved_on_nas': False}}, 1
print(json.dumps(_summary))
raise SystemExit(_code)
"""


def remote_bootstrap(kind):
    statuses = CHECK_STATUSES if kind == "check" else INSTALL_STATUSES
    failure = "check_failed" if kind == "check" else "install_check_failed"
    # Only source code and bounded public options pass through this process.
    # NAS files and Bluetooth replies are first read inside the protected unit.
    return f'''
import ctypes, json, resource, subprocess, sys, uuid
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
_libc = ctypes.CDLL(None)
assert _libc.prctl(4, 0, 0, 0, 0) == 0 and _libc.prctl(3, 0, 0, 0, 0) == 0
try:
    _payload = json.load(sys.stdin)
    _timeout = _payload.get('timeout', 210)
    assert type(_timeout) is int and 1 <= _timeout <= 3000
    _result = subprocess.run(['systemd-run', '--user', '--quiet', '--wait', '--pipe', '--collect',
        '--unit=health-bangle-' + uuid.uuid4().hex,
        '--property=MemorySwapMax=0', '--property=MemoryMax=256M', '--property=LimitCORE=0',
        '--property=NoNewPrivileges=yes', '--property=RuntimeMaxSec=' + str(_timeout + 30),
        '/usr/bin/python3', '-I', '-c', {worker_code(kind)!r}],
        input=json.dumps(_payload).encode(), capture_output=True, timeout=_timeout + 45)
    _summary = json.loads(_result.stdout)
    assert set(_summary) == {{'status', 'details_saved_on_nas'}}
    assert _summary['status'] in {sorted(statuses)!r} and type(_summary['details_saved_on_nas']) is bool
    _code = 1 if _result.returncode or _summary['status'] == {failure!r} else 0
except BaseException:
    _summary, _code = {{'status': {failure!r}, 'details_saved_on_nas': False}}, 1
print(json.dumps(_summary))
raise SystemExit(_code)
'''


def valid_host(value):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", value):
        raise ValueError("Invalid gateway hostname")
    return value


def run_remote(payload, kind, host, timeout):
    statuses = CHECK_STATUSES if kind == "check" else INSTALL_STATUSES
    failure = "check_failed" if kind == "check" else "install_check_failed"
    try:
        valid_host(host)
        command = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                   "-o", "ControlMaster=no", "-o", "ControlPath=none", "megan@" + host,
                   "python3 -I -c " + shlex.quote(remote_bootstrap(kind))]
        if os.name == "nt":
            command = ["wsl", "-d", "Ubuntu-24.04", "--", *command]
        result = subprocess.run(command, input=json.dumps(payload).encode(), capture_output=True, timeout=timeout)
        summary = json.loads(result.stdout)
        if (not isinstance(summary, dict) or set(summary) != {"status", "details_saved_on_nas"}
                or summary["status"] not in statuses or type(summary["details_saved_on_nas"]) is not bool):
            raise ValueError("Invalid private result schema")
        print(json.dumps(summary))
        return 1 if result.returncode or summary["status"] == failure else 0
    except Exception:
        print(json.dumps({"status": failure, "details_saved_on_nas": False}))
        return 1
