"""NAS-first native USB controller metadata probe; never read/program flash.

Default checks the saved selection and protected NAS transport. Explicit --probe
may share/attach the uniquely selected USB controller, enter its ROM bootloader,
read identity/security/flash-size metadata, and request normal application reset.
All identifiers, full diagnostics and operation evidence remain only on NAS.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from contextlib import contextmanager, suppress
import io
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import threading
import traceback
import uuid

try:
    from .bangle_remote import GUARD
except ImportError:
    from bangle_remote import GUARD

PUBLIC_USB = (0x303A, 0x1001)  # Documented Espressif native USB Serial/JTAG model.
MAX_EVENT = 1048576
STATUSES = {'controller_preflight_ready', 'controller_metadata_saved', 'controller_admin_required',
            'controller_selection_failed', 'controller_attach_failed', 'controller_identity_mismatch',
            'controller_probe_failed', 'controller_transport_failed', 'controller_ssh_auth_failed',
            'controller_ssh_trust_failed', 'controller_transport_timeout', 'controller_runtime_failed',
            'controller_busy'}
FIELDS = {'status', 'details_saved_on_nas', 'attached', 'lease_mac_matches',
          'flash_size_known', 'normal_reset_requested', 'flash_read', 'admin_required',
          'usb_state_restored', 'usb_cleanup_required'}


def summary(status='controller_transport_failed', **values):
    return {'status': status, 'details_saved_on_nas': False, 'attached': False,
            'lease_mac_matches': False, 'flash_size_known': False,
            'normal_reset_requested': False, 'flash_read': False, 'admin_required': False,
            'usb_state_restored': False, 'usb_cleanup_required': False, **values}


def validate_summary(value):
    if (not isinstance(value, dict) or set(value) != FIELDS or value.get('status') not in STATUSES
            or any(type(value[key]) is not bool for key in FIELDS - {'status'})
            or value['flash_read'] is not False):
        raise ValueError('Unexpected private result schema')
    return value


class PrivateConsole(io.StringIO):
    """Bound unexpected library output in protected memory until NAS is ready."""
    def write(self, value):
        if self.tell() + len(value) > MAX_EVENT:
            raise ValueError('Protected console buffer exceeds bounds')
        return super().write(value)


@contextmanager
def operation_lock():
    """One entire controller operation for this ordinary WSL user."""
    import fcntl
    parent = Path('/run/user') / str(os.geteuid())
    info = parent.stat()
    if (parent.resolve() != parent or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) & 0o077):
        raise RuntimeError('Private ordinary-user runtime directory is required')
    descriptor = os.open(parent / 'health-mr60bha2-controller.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_uid != os.geteuid():
            raise RuntimeError('Unsafe controller operation lock')
        os.fchmod(descriptor, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)


def selected_identity(inventory, lease):
    """Exact parent/Ports relationship from the preserved user-confirmed inventory."""
    if (not isinstance(inventory, dict) or inventory.get('serial_opened') is not False
            or inventory.get('source') != 'user_confirmed_internal_upload_socket'
            or not isinstance(inventory.get('devices'), list) or len(inventory['devices']) > 32):
        raise ValueError('A bounded user-confirmed upload-socket inventory is required')
    devices = inventory['devices']
    if any(not isinstance(row, dict) or row.get('status') != 'OK' for row in devices):
        raise ValueError('The selected controller inventory is not healthy')
    pattern = re.compile(r'USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})\\([^\\]+)', re.I)
    parents = []
    for row in devices:
        value = row.get('instance_id')
        if isinstance(value, str) and (match := pattern.fullmatch(value)):
            if (int(match[1], 16), int(match[2], 16)) != PUBLIC_USB:
                raise ValueError('Unexpected upload-socket USB model')
            parents.append(value)
    ports = [row for row in devices if str(row.get('class', '')).lower() == 'ports']
    if len(set(value.upper() for value in parents)) != 1 or len(parents) != 1 or len(ports) != 1:
        raise ValueError('Exactly one physical controller and serial interface are required')
    port_instance = ports[0].get('instance_id', '')
    if (not isinstance(port_instance, str)
            or not port_instance.upper().startswith('USB\\VID_303A&PID_1001&MI_')):
        raise ValueError('Serial child differs from the confirmed native USB model')
    if (not isinstance(lease, dict) or lease.get('source') != 'user_pasted_dhcp_lease'
            or not isinstance(lease.get('mac'), str)):
        raise ValueError('A private preserved DHCP identity is required')
    mac = lease['mac'].replace(':', '').replace('-', '').lower()
    if not re.fullmatch(r'[0-9a-f]{12}', mac):
        raise ValueError('Expected station MAC is invalid')
    return {'instance_id': parents[0], 'expected_mac': mac,
            'hardware_id': f'{PUBLIC_USB[0]:04x}:{PUBLIC_USB[1]:04x}'}


def usb_state_record(value, selected, *, require_present=True):
    rows = value.get('Devices', value.get('devices')) if isinstance(value, dict) else None
    if not isinstance(rows, list) or len(rows) > 256:
        raise ValueError('Current USB machine state is invalid')
    matches = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Current USB machine state row is invalid')
        instance = row.get('InstanceId', row.get('instanceId', row.get('instance_id')))
        bus = row.get('BusId', row.get('busId', row.get('bus_id')))
        if isinstance(instance, str) and instance.upper().startswith('USB\\VID_303A&PID_1001\\'):
            matches.append((instance, bus, row))
    if (len(matches) != 1 or matches[0][0].upper() != selected['instance_id'].upper()
            or require_present and matches[0][1] is None):
        raise ValueError('Current physical USB selection is missing, changed or ambiguous')
    row = matches[0][2]
    if (not {'PersistedGuid', 'ClientIPAddress', 'StubInstanceId', 'IsForced'} <= set(row)
            or row['IsForced'] is not False
            or (row['ClientIPAddress'] is None) != (row['StubInstanceId'] is None)
            or row['ClientIPAddress'] is not None and row['PersistedGuid'] is None):
        raise ValueError('USB sharing/attachment state is incomplete, forced or inconsistent')
    if row['PersistedGuid'] is not None:
        uuid.UUID(row['PersistedGuid'])
    return row


def current_usb_matches(value, selected):
    usb_state_record(value, selected)


async def restore_usb_state(sink, selected, ownership, result, execute):
    """Undo only proven changes, rechecking all matching registrations each time."""
    if not ownership.get('bind_attempted') and not ownership.get('attach_attempted'):
        return
    result['usb_cleanup_required'] = True
    async def run(arguments):
        operation = await execute(arguments)
        with suppress(Exception):
            await sink.event('usb-cleanup', {'arguments': arguments, 'returncode': operation.returncode,
                'stdout_b64': base64.b64encode(operation.stdout).decode(),
                'stderr_b64': base64.b64encode(operation.stderr).decode()})
        if operation.returncode:
            raise RuntimeError('Narrow USB restoration command failed')
        return operation
    async def state():
        current = await run(['state'])
        return usb_state_record(json.loads(current.stdout.decode('utf-8-sig')), selected, require_present=False)
    original = ownership['original']
    current = await state()
    if current['ClientIPAddress'] is not None:
        if (not ownership.get('attach_attempted') or not ownership.get('attached_ip')
                or current['ClientIPAddress'] != ownership['attached_ip']):
            raise ValueError('An unowned USB attachment requires separate cleanup review')
        await run(['detach', '--hardware-id', selected['hardware_id']])
        current = await state()
        if current['ClientIPAddress'] is not None:
            raise ValueError('This operation USB attachment remains active')
    if original['PersistedGuid'] is None and current['PersistedGuid'] is not None:
        if not ownership.get('bound_guid') or current['PersistedGuid'] != ownership['bound_guid']:
            raise ValueError('An unowned USB registration requires separate cleanup review')
        await run(['unbind', '--hardware-id', selected['hardware_id']])
        current = await state()
    if (current['PersistedGuid'] != original['PersistedGuid'] or current['ClientIPAddress'] is not None):
        raise ValueError('Original narrow USB sharing state was not restored')
    result.update(usb_state_restored=True, usb_cleanup_required=False)


def serial_selection(ports):
    matches = [item for item in ports if (getattr(item, 'vid', None), getattr(item, 'pid', None)) == PUBLIC_USB]
    if len(matches) != 1 or not re.fullmatch(r'/dev/tty(?:ACM|USB)[0-9]+', matches[0].device):
        raise ValueError('Exactly one ordinary-accessible native USB serial port is required')
    if not os.access(matches[0].device, os.R_OK | os.W_OK):
        raise PermissionError('The selected serial interface needs narrowly scoped user access')
    return matches[0].device


def probe_metadata(selected_port, expected_mac, cmds, flash_size_bytes, emit, state=None,
                   before_step=lambda: None, begin_cleanup=lambda: None):
    """Synchronous API whitelist; no image-read, stub or permanent-write call."""
    result = state if state is not None else {}
    result.update(normal_reset_requested=False, lease_mac_matches=False,
                  flash_size_known=False, flash_read=False)
    before_step()
    esp = cmds.detect_chip(port=selected_port, baud=115200, connect_mode='usb-reset',
                           trace_enabled=False, connect_attempts=1)
    with esp:
        try:
            inspect_rom_metadata(esp, expected_mac, cmds, flash_size_bytes, emit, result, before_step)
            return result
        finally:
            request_normal_reset(esp, emit, result, begin_cleanup)


def inspect_rom_metadata(esp, expected_mac, cmds, flash_size_bytes, emit, state, before_step=lambda: None):
    """Shared read-only identity/size probe; private metadata stays with caller."""
    if (esp.CHIP_NAME != 'ESP32-C6' or esp.IS_STUB is not False
            or getattr(esp, 'secure_download_mode', None) is not False):
        raise ValueError('Expected unrestricted ESP32-C6 ROM loader is required')
    before_step()
    raw_mac = esp.read_mac()
    if (not isinstance(raw_mac, (tuple, list)) or len(raw_mac) != 6
            or any(type(item) is not int or not 0 <= item <= 255 for item in raw_mac)):
        raise ValueError('Factory base MAC reply is invalid')
    actual = ''.join(f'{item:02x}' for item in raw_mac)
    state['lease_mac_matches'] = actual == expected_mac
    emit('identity', {'factory_base_mac': actual, 'lease_expected_mac': expected_mac,
                     'matched': state['lease_mac_matches'], 'semantics': 'factory BASE_MAC; default WiFi station address'})
    if not state['lease_mac_matches']:
        raise ValueError('Factory base MAC differs from the preserved station lease')
    before_step()
    security = esp.get_security_info()
    emit('security', security)
    if (not isinstance(security, dict) or not isinstance(security.get('parsed_flags'), dict)
            or security['parsed_flags'].get('SECURE_DOWNLOAD_ENABLE') is not False):
        raise ValueError('Restricted-download security metadata requires review')
    before_step()
    cmds.attach_flash(esp)
    before_step()
    size_label = cmds.detect_flash_size(esp)
    if not isinstance(size_label, str) or not re.fullmatch(r'(?:[1248]|16|32|64|128)MB', size_label):
        raise ValueError('Detected flash size is unknown')
    size = flash_size_bytes(size_label)
    if type(size) is not int or not 1048576 <= size <= 128 * 1048576:
        raise ValueError('Detected flash-size conversion is outside bounds')
    state['flash_size_known'] = True
    metadata = {'chip_name': esp.CHIP_NAME, 'flash_size_label': size_label,
                'flash_size_bytes': size, 'factory_base_mac': actual, 'security': security}
    emit('probe', {**metadata, **state})
    return metadata


def request_normal_reset(esp, emit, state, begin_cleanup=lambda: None):
    """Shared documented native reset; never claim application startup."""
    if esp.CHIP_NAME == 'ESP32-C6':
        begin_cleanup()
        esp.hard_reset(uses_usb=True)
        state['normal_reset_requested'] = True
        with suppress(Exception):
            emit('normal-reset', {'requested': True, 'application_running_verified': False})


NAS_SERVER = GUARD + r'''
import datetime,hashlib,json,sys,uuid
n={'__name__':'nas_storage_bootstrap'}
exec(STORAGE_SOURCE,n)
root,guard=n['data_root'](),n['require_nas_path']
parent=guard(root/'devices'/'mr60bha2')
directory=guard(parent/'controller-probes'/'runs'/uuid.uuid4().hex)
directory.mkdir(parents=True,exist_ok=False)
def save(name,value):
    raw=json.dumps(value,ensure_ascii=True,allow_nan=False,indent=2).encode()
    if len(raw)>1048576:raise ValueError('NAS metadata event exceeds bounds')
    path=guard(directory/name)
    with path.open('xb') as output:output.write(raw);output.flush();os.fsync(output.fileno())
    if guard(path).read_bytes()!=raw:raise OSError('NAS metadata event readback differs')
def read(path):
    with guard(path).open('rb') as source:raw=source.read(1048577)
    if len(raw)>1048576:raise ValueError('NAS input exceeds bounds')
    return raw
try:
    candidates=sorted((guard(p) for p in guard(parent/'inventory').glob('windows-xiao-upload-*.json')),key=lambda p:p.stat().st_mtime)
    if not candidates:raise ValueError('Confirmed Windows upload inventory is missing')
    inventory_raw=read(candidates[-1]);lease_raw=read(parent/'network-provisioning.json')
    save('started.json',{'started_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'inventory_source':str(candidates[-1]),'inventory_sha256':hashlib.sha256(inventory_raw).hexdigest(),
        'lease_sha256':hashlib.sha256(lease_raw).hexdigest(),'operation':'metadata_only','flash_read':False})
    # This private protocol stays inside SSH and the protected WSL process.
    # It is never forwarded to the workstation tool console.
    print(json.dumps({'ready':True,'inventory':json.loads(inventory_raw),'lease':json.loads(lease_raw)}),flush=True)
    count=0
    while True:
        line=sys.stdin.buffer.readline(1048577)
        if not line or len(line)>1048576:raise ValueError('Incomplete or over-bound protocol event')
        value=json.loads(line)
        if not isinstance(value,dict):raise ValueError('Invalid event')
        if value.get('op')=='event' and set(value)=={'op','kind','value'}:
            count+=1
            if count>512 or value['kind'] not in {'usb-state','bind','attach','usb-cleanup','serial-inventory','log','identity','security','probe','normal-reset','failure','versions'}:
                raise ValueError('Metadata event scope exceeds bounds')
            save(str(count).zfill(4)+'-'+value['kind']+'.json',value['value'])
            print(json.dumps({'saved':True,'count':count}),flush=True)
        elif value.get('op')=='finish' and set(value)=={'op','result'}:
            save('result.json',value['result'])
            pointer=guard(parent/'controller-probes'/'latest.json')
            pending=guard(pointer.with_name('latest-'+uuid.uuid4().hex+'.pending'))
            raw=json.dumps({'directory':str(directory),'finished_at':datetime.datetime.now(datetime.timezone.utc).isoformat()}).encode()
            with pending.open('xb') as output:output.write(raw);output.flush();os.fsync(output.fileno())
            os.replace(pending,pointer)
            if guard(pointer).read_bytes()!=raw:raise OSError('NAS pointer readback differs')
            print('{"finished":true}',flush=True)
            break
        else:raise ValueError('Unrecognized metadata operation')
except BaseException as error:
    with suppress(Exception):save('server-failure.json',{'type':type(error).__name__,'error':str(error)})
    print('{"ready":false}',flush=True)
    raise SystemExit(1)
'''


class NasSession:
    def __init__(self, process):
        self.process = process
        self.lock = asyncio.Lock()

    async def line(self):
        raw = await asyncio.wait_for(self.process.stdout.readline(), 20)
        if not raw or len(raw.encode()) > MAX_EVENT:
            raise ValueError('Protected NAS reply exceeds bounds')
        return json.loads(raw)

    async def event(self, kind, value):
        async with self.lock:
            raw = json.dumps({'op': 'event', 'kind': kind, 'value': value}, ensure_ascii=True, allow_nan=False)
            if len(raw.encode()) > MAX_EVENT:
                raise ValueError('Metadata event exceeds bounds')
            self.process.stdin.write(raw + '\n')
            await self.process.stdin.drain()
            reply = await self.line()
            if reply.get('saved') is not True:
                raise RuntimeError('Metadata event was not durable on NAS')

    async def finish(self, result):
        async with self.lock:
            self.process.stdin.write(json.dumps({'op': 'finish', 'result': validate_summary(result)}) + '\n')
            await self.process.stdin.drain()
            if (await self.line()).get('finished') is not True:
                raise RuntimeError('NAS completion receipt is missing')
            self.process.stdin.write_eof()


async def run_remote(storage_source, *, probe=False, console=None):
    with operation_lock():
        return await _run_remote(storage_source, probe=probe, console=console)


async def _run_remote(storage_source, *, probe=False, console=None):
    """Run only inside the verified ordinary-user WSL zero-swap runtime."""
    import asyncssh
    # Reuse configured authentication identities, with strict existing host keys.
    ssh = subprocess.run(['ssh', '-G', 'agent.home.arpa'], capture_output=True, text=True, timeout=5)
    if ssh.returncode:
        raise RuntimeError('Existing SSH authentication configuration is unavailable')
    keys = []
    for line in ssh.stdout.splitlines():
        if line.startswith('identityfile '):
            path = Path(line.split(' ', 1)[1]).expanduser()
            if path.is_file(): keys.append(str(path))
    known_hosts = Path.home() / '.ssh' / 'known_hosts'
    if not known_hosts.is_file():
        raise RuntimeError('Existing SSH host-key trust is required')
    server = 'from contextlib import suppress\nSTORAGE_SOURCE=' + repr(storage_source) + '\n' + NAS_SERVER
    command = ' '.join(shlex.quote(x) for x in ['systemd-run', '--user', '--quiet', '--wait', '--pipe', '--collect',
        '--unit=health-controller-nas-' + uuid.uuid4().hex, '--property=MemorySwapMax=0',
        '--property=MemoryMax=256M', '--property=LimitCORE=0', '--property=NoNewPrivileges=yes',
        '--property=RuntimeMaxSec=240', '/usr/bin/python3', '-B', '-I', '-c', server])
    async with asyncssh.connect('agent.home.arpa', username='megan', known_hosts=str(known_hosts),
                                client_keys=keys, config=None, connect_timeout=15) as connection:
        async with connection.create_process(command, encoding='utf-8') as process:
            sink = NasSession(process)
            ready = await sink.line()
            if not isinstance(ready, dict) or ready.get('ready') is not True:
                raise RuntimeError('Protected verified NAS writer is not ready')
            result = summary(details_saved_on_nas=True)
            selection, ownership = None, {}
            cleanup_done = False
            usbipd = '/mnt/c/Program Files/usbipd-win/usbipd.exe'
            async def execute_usb(arguments):
                return await asyncio.to_thread(subprocess.run, [usbipd, *arguments], capture_output=True, timeout=45)
            async def finish(value):
                nonlocal cleanup_done
                if not cleanup_done and selection is not None:
                    cleanup_done = True
                    try:
                        await restore_usb_state(sink, selection, ownership, value, execute_usb)
                    except Exception as failure:
                        value['usb_cleanup_required'] = True
                        with suppress(Exception):
                            await sink.event('failure', {'phase': 'usb-cleanup', 'type': type(failure).__name__, 'error': str(failure)})
                if console is not None and console.getvalue():
                    await sink.event('log', {'unexpected_library_output': console.getvalue()})
                await sink.finish(value)
            try:
                selection = selected_identity(ready.get('inventory'), ready.get('lease'))
                if not probe:
                    result['status'] = 'controller_preflight_ready'
                    await finish(result); return result
                if not Path(usbipd).is_file():
                    raise RuntimeError('Verified USBIPD executable is unavailable')
                async def usb(kind, arguments):
                    operation = await execute_usb(arguments)
                    await sink.event(kind, {'returncode': operation.returncode,
                        'stdout_b64': base64.b64encode(operation.stdout).decode(),
                        'stderr_b64': base64.b64encode(operation.stderr).decode()})
                    return operation
                current = await usb('usb-state', ['state'])
                if current.returncode:
                    raise RuntimeError('Current USB machine-state query failed')
                original = usb_state_record(json.loads(current.stdout.decode('utf-8-sig')), selection)
                if original['ClientIPAddress'] is not None:
                    raise ValueError('The selected USB device is already attached elsewhere')
                ownership.update(original=original, bind_attempted=False, attach_attempted=False)
                await sink.event('bind', {'phase': 'intent', 'previously_shared': original['PersistedGuid'] is not None})
                ownership['bind_attempted'] = True
                binding = await usb('bind', ['bind', '--hardware-id', selection['hardware_id']])
                if binding.returncode:
                    combined = (binding.stdout + binding.stderr).lower()
                    if b'administrator' in combined or b'access' in combined:
                        result.update(status='controller_admin_required', admin_required=True)
                        await finish(result); return result
                    result['status'] = 'controller_attach_failed'
                    await finish(result); return result
                bound = await usb('usb-state', ['state'])
                if bound.returncode: raise RuntimeError('Post-sharing state was not verified')
                bound_record = usb_state_record(json.loads(bound.stdout.decode('utf-8-sig')), selection)
                if bound_record['PersistedGuid'] is None: raise RuntimeError('Native USB sharing was not confirmed')
                ownership['bound_guid'] = bound_record['PersistedGuid']
                await sink.event('attach', {'phase': 'intent', 'previously_attached': False})
                ownership['attach_attempted'] = True
                attaching = await usb('attach', ['attach', '--wsl', 'Ubuntu-24.04', '--hardware-id', selection['hardware_id']])
                if attaching.returncode:
                    result['status'] = 'controller_attach_failed'
                    await finish(result); return result
                result['attached'] = True
                attached = await usb('usb-state', ['state'])
                if attached.returncode: raise RuntimeError('Post-attachment state was not verified')
                attached_record = usb_state_record(json.loads(attached.stdout.decode('utf-8-sig')), selection)
                if attached_record['ClientIPAddress'] is None:
                    raise RuntimeError('Native USB attachment was not confirmed')
                ownership['attached_ip'] = attached_record['ClientIPAddress']
                # These imports happen after the verified NAS writer is ready.
                from serial.tools import list_ports
                from esptool import cmds, config
                from esptool.logger import TemplateLogger, log
                from esptool.util import flash_size_bytes
                import importlib.metadata
                if importlib.metadata.version('esptool') != '5.7.0':
                    raise ValueError('Reviewed pinned esptool is required')
                configured, config_path = config.load_config_file()
                if config_path is not None or any(configured.has_option('esptool', key) and configured.get('esptool', key)
                        for key in ('custom_reset_sequence', 'custom_hard_reset_sequence')):
                    raise ValueError('Custom esptool configuration requires review')
                ports = []
                for _ in range(20):
                    ports = list(list_ports.comports())
                    if any((getattr(p, 'vid', None), getattr(p, 'pid', None)) == PUBLIC_USB for p in ports): break
                    await asyncio.sleep(0.25)
                await sink.event('serial-inventory', [{'device': p.device, 'vid': p.vid, 'pid': p.pid,
                    'serial_number': p.serial_number, 'location': p.location, 'description': p.description} for p in ports])
                port = serial_selection(ports)
                failed = threading.Event()
                cleaning_up = threading.Event()
                cleanup_logs = []
                cleanup_log_bytes = 0
                cleanup_logs_truncated = False
                loop = asyncio.get_running_loop()
                loop_thread = threading.get_ident()
                total = 0
                def before_step():
                    if failed.is_set():
                        raise RuntimeError('NAS durability was lost; further probe calls withheld')
                def emit(kind, value):
                    nonlocal total, cleanup_log_bytes, cleanup_logs_truncated
                    encoded = json.dumps(value, ensure_ascii=True)
                    if cleaning_up.is_set() and kind == 'log':
                        # Never let NAS loss, diagnostic caps, or logging errors
                        # prevent the already-approved physical normal reset.
                        size = len(encoded.encode())
                        if cleanup_log_bytes + size <= 16384:
                            cleanup_logs.append(value); cleanup_log_bytes += size
                        else:
                            cleanup_logs_truncated = True
                        return
                    total += len(encoded.encode())
                    if total > MAX_EVENT: raise ValueError('Bounded probe diagnostics exhausted')
                    if failed.is_set():
                        # Permit only the already-approved normal-reset cleanup;
                        # its logger may write into protected memory on NAS loss.
                        raise RuntimeError('NAS durability was lost')
                    if threading.get_ident() == loop_thread:
                        raise RuntimeError('A synchronous probe event cannot block its async writer')
                    future = asyncio.run_coroutine_threadsafe(sink.event(kind, value), loop)
                    try:
                        # A positive reply follows NAS flush/fsync/readback.
                        future.result(timeout=25)
                    except BaseException:
                        failed.set()
                        future.cancel()
                        raise
                class Logger(TemplateLogger):
                    def print(self, *args, **kwargs): emit('log', {'level': 'print', 'message': ''.join(str(x) for x in args)})
                    def note(self, message): emit('log', {'level': 'note', 'message': str(message)})
                    def warning(self, message): emit('log', {'level': 'warning', 'message': str(message)})
                    def error(self, message): emit('log', {'level': 'error', 'message': str(message)})
                    def stage(self, finish=False): emit('log', {'stage_finished': bool(finish)})
                    def progress_bar(self, *args, **kwargs): emit('log', {'progress_suppressed': True})
                    def set_verbosity(self, verbosity): pass
                log.set_logger(Logger())
                task = asyncio.create_task(asyncio.to_thread(probe_metadata,
                    port, selection['expected_mac'], cmds, flash_size_bytes, emit, result, before_step, cleaning_up.set))
                try:
                    metadata = await asyncio.wait_for(asyncio.shield(task), 90)
                    result.update(metadata, status='controller_metadata_saved')
                except asyncio.TimeoutError:
                    failed.set()
                    # The pinned serial operations have finite timeouts. Let the
                    # thread notice the latch and perform only normal-reset/close.
                    with suppress(Exception): await asyncio.wait_for(asyncio.shield(task), 15)
                    raise
                finally:
                    if cleanup_logs or cleanup_logs_truncated:
                        with suppress(Exception):
                            await sink.event('log', {'normal_reset_cleanup': cleanup_logs,
                                                   'cleanup_logs_truncated': cleanup_logs_truncated})
                await finish(result)
                return result
            except BaseException as error:
                with suppress(Exception):
                    await sink.event('failure', {'type': type(error).__name__, 'error': str(error), 'traceback': traceback.format_exc()})
                result['status'] = ('controller_identity_mismatch' if 'MAC differs' in str(error) else 'controller_probe_failed')
                with suppress(Exception): await finish(result)
                return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--probe', action='store_true')
    args = parser.parse_args(argv)
    project = Path(__file__).resolve().parents[1]
    files = {'probe': Path(__file__).read_text(encoding='utf-8-sig'),
             'guard': GUARD, 'storage': (project / 'healthdb/storage.py').read_text(encoding='utf-8-sig'),
             'probe_allowed': args.probe}
    worker = GUARD + '''
import asyncio,contextlib,json,sys
p=json.load(sys.stdin)
n={'__name__':'protected_controller_probe','__file__':'public-controller-probe.py'}
exec(p['probe'],n)
try:
    console=n['PrivateConsole']()
    with contextlib.redirect_stdout(console),contextlib.redirect_stderr(console):
        r=asyncio.run(n['run_remote'](p['storage'],probe=p['probe_allowed'],console=console))
except BaseException as error:
    category=type(error).__name__
    status=('controller_busy' if category=='BlockingIOError' else
            'controller_ssh_auth_failed' if category in {'PermissionDenied','KeyImportError','KeyEncryptionError'} else
            'controller_ssh_trust_failed' if category=='HostKeyNotVerifiable' else
            'controller_transport_timeout' if category in {'TimeoutError','ProcessTimeout'} else 'controller_runtime_failed')
    r=n['summary'](status)
print(json.dumps(n['validate_summary'](r)))
'''
    try:
        # The public module's fallback import needs only the already supplied
        # guard constant, avoiding code imports from a local data directory.
        worker = worker.replace("exec(p['probe'],n)", "import types\nb=types.ModuleType('bangle_remote');b.GUARD=p['guard'];sys.modules['bangle_remote']=b\nexec(p['probe'],n)")
        command = ['wsl', '-d', 'Ubuntu-24.04', '--', 'systemd-run', '--user', '--quiet', '--wait', '--pipe', '--collect',
            '--unit=health-controller-probe-' + uuid.uuid4().hex, '--setenv=WSL_INTEROP', '--setenv=WSL_DISTRO_NAME',
            '--property=MemorySwapMax=0', '--property=MemoryMax=384M', '--property=LimitCORE=0',
            '--property=NoNewPrivileges=yes', '--property=RuntimeMaxSec=210',
            '/home/megan/.venvs/mr60bha2-flash-tools/bin/python', '-B', '-I', '-c', worker]
        completed = subprocess.run(command, input=json.dumps(files).encode(), capture_output=True, timeout=225)
        result = validate_summary(json.loads(completed.stdout))
        print(json.dumps(result))
        return 0 if (result['status'] in {'controller_preflight_ready', 'controller_metadata_saved'}
                     and not result['usb_cleanup_required']) else 1
    except BaseException:
        print(json.dumps(summary())); return 1


if __name__ == '__main__': raise SystemExit(main())
