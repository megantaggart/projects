"""Prepare or explicitly capture two original ROM flash reads directly on NAS.

Default is a NAS/evidence preflight without USB access. --backup is a separate
maintenance operation. Optional --ram-stub uses only the reviewed packaged RAM
reader; neither mode programs/erases flash or burns eFuses. Device identifiers,
original images, hashes and diagnostics stay on NAS.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import threading
import time
import traceback
import uuid

try:
    from . import probe_radar_controller as probe
except ImportError:
    import probe_radar_controller as probe
if 'healthdb.controller_backup' not in sys.modules and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from healthdb.controller_backup import (CHUNK_BYTES, OriginalWriter, PUBLIC_FLASH_BYTES,
                                        matching_live_metadata, security_allows_rom_backup, stub_artifact_details)

GUARD = probe.GUARD
STATUSES = {'controller_backup_preflight_ready', 'controller_backup_saved', 'controller_backup_mismatch',
            'controller_backup_admin_required', 'controller_backup_failed', 'controller_backup_busy',
            'controller_backup_too_slow'}
FIELDS = {'status', 'details_saved_on_nas', 'backup_verified', 'originals_agree', 'flash_read',
          'lease_mac_matches', 'flash_size_known', 'normal_reset_requested', 'usb_state_restored',
          'usb_cleanup_required', 'admin_required', 'read_method', 'stub_upload_attempted',
          'stub_uploaded', 'stub_running_verified'}
READ_DEADLINE = 3600
CORE_FILES = ('healthdb/storage.py', 'healthdb/controller_backup.py')


class OriginalsDiffer(ValueError):
    pass


class ReadTooSlow(ValueError):
    pass


def summary(status='controller_backup_failed', **values):
    return {'status': status, 'read_method': 'rom',
            **{key: False for key in FIELDS - {'status', 'read_method'}}, **values}


def validate_summary(value):
    if (not isinstance(value, dict) or set(value) != FIELDS or value['status'] not in STATUSES
            or value.get('read_method') not in {'rom', 'ram-stub'}
            or any(type(value[key]) is not bool for key in FIELDS - {'status', 'read_method'})
            or value['backup_verified'] and (not value['originals_agree'] or not value['flash_read'])
            or value['stub_uploaded'] and (not value['stub_upload_attempted'] or value['read_method'] != 'ram-stub')
            or value['stub_running_verified'] and not value['stub_uploaded']
            or value['backup_verified'] and value['read_method'] == 'ram-stub' and not value['stub_running_verified']):
        raise ValueError('Unexpected fixed backup result')
    return value


def read_two_originals(esp, cmds, metadata, request, before_step, state, *, chunk_limit=CHUNK_BYTES):
    """Each next image-read call waits for the previous durable NAS reply."""
    size, label = metadata['flash_size_bytes'], metadata['flash_size_label']
    if type(size) is not int or not 1 <= size <= 16 * 1048576:
        raise ValueError('Exact bounded flash length is required')
    if type(chunk_limit) is not int or not 1 <= chunk_limit <= CHUNK_BYTES:
        raise ValueError('Flash read chunk limit is invalid')
    started = time.monotonic()
    for number in (1, 2):
        before_step()
        reply = request({'op': 'start_pass', 'pass': number, 'length': size})
        if (reply != {'saved': True, 'pass': number, 'next_offset': 0}
                or type(reply.get('pass')) is not int or type(reply.get('next_offset')) is not int):
            raise ValueError('NAS pass-start receipt differs')
        digest = hashlib.sha256()
        for offset in range(0, size, chunk_limit):
            before_step()
            count = min(chunk_limit, size - offset)
            state['flash_read'] = True
            raw = cmds.read_flash(esp, offset, count, output=None, flash_size=label, no_progress=True)
            if isinstance(raw, bytes) and 0 < len(raw) < count:
                # Preserve a returned partial source prefix on NAS before
                # withholding completion and all subsequent ROM reads.
                reply = request({'op': 'image_chunk', 'pass': number, 'offset': offset,
                                 'data_b64': base64.b64encode(raw).decode('ascii')})
                if reply.get('saved') is not True: raise RuntimeError('Partial source NAS preservation failed')
            if not isinstance(raw, bytes) or len(raw) != count:
                raise ValueError('ROM image read is short or outside its requested bounds')
            digest.update(raw)
            reply = request({'op': 'image_chunk', 'pass': number, 'offset': offset,
                             'data_b64': base64.b64encode(raw).decode('ascii')})
            if (reply != {'saved': True, 'pass': number, 'next_offset': offset + count}
                    or type(reply.get('pass')) is not int or type(reply.get('next_offset')) is not int):
                raise ValueError('Durable NAS chunk receipt differs; subsequent reads withheld')
            completed = (number - 1) * size + offset + count
            elapsed = max(0.001, time.monotonic() - started)
            estimated_total = elapsed * (2 * size) / completed
            rate = request({'op': 'event', 'kind': 'read-rate', 'value': {
                'completed_bytes': completed, 'elapsed_seconds': elapsed,
                'estimated_total_seconds': estimated_total, 'fixed_deadline_seconds': READ_DEADLINE}})
            if rate.get('saved') is not True: raise RuntimeError('Measured rate was not preserved on NAS')
            if estimated_total > READ_DEADLINE:
                raise ReadTooSlow('Measured ROM rate exceeds the fixed deadline; partial originals retained')
        before_step()
        reply = request({'op': 'end_pass', 'pass': number, 'sha256': digest.hexdigest()})
        if (reply.get('saved') is not True or reply.get('pass') != number
                or type(reply.get('pass')) is not int or reply.get('pass_complete') is not True):
            if reply.get('error') == 'image_mismatch': raise OriginalsDiffer('Independent originals differ')
            raise ValueError('Complete original NAS receipt differs')
        if number == 2:
            if reply.get('two_passes_match') is not True:
                raise OriginalsDiffer('Independent originals differ')
            state.update(originals_agree=True, backup_verified=True)


def packaged_stub_artifact():
    """Read public code only; this function never constructs/opens a device."""
    import importlib.metadata
    from esptool.loader import StubFlasher
    if importlib.metadata.version('esptool') != '5.7.0': raise ValueError('Pinned stub package required')
    path = Path(StubFlasher.STUB_DIR) / '2' / 'esp32c6.json'
    with path.open('rb') as source: raw = source.read(65537)
    return {'path': path.resolve(), 'raw': raw, 'details': stub_artifact_details(raw), 'factory': StubFlasher}


def activate_packaged_stub(rom, artifact, expected_mac, bridge, state):
    """RAM execution of one preserved standard object; no flash/fuse programming."""
    if (getattr(rom, 'stub_is_disabled', False) is not False
            or getattr(rom, 'sync_stub_detected', False) is not False or rom.IS_STUB is not False):
        raise ValueError('Unexpected or disabled RAM loader requires review')
    raw, factory = artifact['raw'], artifact['factory']
    stub_artifact_details(raw)
    data = json.loads(raw)
    spec = factory(rom, plugins=None)
    selected_path = Path(spec._get_json_path(rom.STUB_CLASS.stub_json_name(rom), rom.CHIP_NAME)).resolve()
    if (selected_path != artifact['path'] or spec.text != base64.b64decode(data['text'], validate=True)
            or bytes(spec.data or b'') != (base64.b64decode(data['data'], validate=True) if data.get('data') else b'')
            or any(getattr(spec, key) != data[key] for key in ('text_start', 'data_start', 'entry'))
            or data.get('bss_start') is not None and spec.bss_start != data['bss_start']
            or spec.plugin_segments != []):
        raise ValueError('Actual RAM-stub object differs from preserved pinned bytes; no fallback allowed')
    bridge.event('stub-status', {'attempted': True, 'uploaded': False, 'verified': False})
    bridge.before_step()
    state['stub_upload_attempted'] = True
    running = rom.run_stub(spec)
    if (running.IS_STUB is not True or running.CHIP_NAME != 'ESP32-C6'
            or running._port is not rom._port):
        raise ValueError('Packaged RAM reader did not return the expected same-port loader')
    state['stub_uploaded'] = True
    bridge.event('stub-status', {'attempted': True, 'uploaded': True, 'verified': False})
    bridge.before_step()
    mac = running.read_mac()
    if (not isinstance(mac, (tuple, list)) or len(mac) != 6
            or any(type(value) is not int or not 0 <= value <= 255 for value in mac)):
        raise ValueError('RAM reader factory identity reply is invalid')
    actual = ''.join(f'{value:02x}' for value in mac)
    bridge.event('identity', {'phase': 'after_ram_stub', 'factory_base_mac': actual,
                             'lease_expected_mac': expected_mac, 'matched': actual == expected_mac})
    if actual != expected_mac: raise ValueError('RAM reader factory identity differs from the reviewed controller')
    state['stub_running_verified'] = True
    bridge.event('stub-status', {'attempted': True, 'uploaded': True, 'verified': True})
    return running


def capture_rom(port, expected, selected, cmds, flash_size_bytes, bridge, state, active, artifact=None):
    """Only this explicit backup routine calls the original-image read API."""
    bridge.before_step()
    esp = cmds.detect_chip(port=port, baud=115200, connect_mode='usb-reset',
                           trace_enabled=False, connect_attempts=1)
    active['loader'] = esp
    current = esp
    with esp:
        try:
            actual = probe.inspect_rom_metadata(esp, selected['expected_mac'], cmds, flash_size_bytes,
                                               bridge.event, state, bridge.before_step)
            matching_live_metadata(actual, expected)
            if artifact is not None:
                current = activate_packaged_stub(esp, artifact, selected['expected_mac'], bridge, state)
                active['loader'] = current
            bridge.event('read-begin', {'metadata_matches_saved_probe': True,
                                      'read_method': state['read_method'], 'stub_uploaded': state['stub_uploaded'],
                                      'offset': 0, 'length': actual['flash_size_bytes'], 'passes': 2})
            read_two_originals(current, cmds, actual, bridge.request, bridge.before_step, state)
        finally:
            try: probe.request_normal_reset(current, bridge.event, state, bridge.begin_cleanup)
            finally: active.pop('loader', None)


class ThreadBridge:
    """Synchronous hardware-thread RPC with a failure latch and safe reset logs."""
    def __init__(self, sink, loop):
        self.sink, self.loop = sink, loop
        self.loop_thread = threading.get_ident()
        self.failed, self.cleaning_up = threading.Event(), threading.Event()
        self.log_bytes = 0
        self.cleanup_logs, self.cleanup_bytes, self.cleanup_truncated = [], 0, False

    def before_step(self):
        if self.failed.is_set(): raise RuntimeError('NAS failure latched; further image reads withheld')

    def begin_cleanup(self):
        self.cleaning_up.set()

    def request(self, value):
        self.before_step()
        if threading.get_ident() == self.loop_thread:
            raise RuntimeError('The hardware RPC must not block its async writer')
        future = asyncio.run_coroutine_threadsafe(self.sink.request(value), self.loop)
        try:
            reply = future.result(timeout=30)
            if reply.get('saved') is not True and reply.get('error') != 'image_mismatch':
                raise RuntimeError('NAS did not acknowledge durable storage')
            return reply
        except BaseException:
            self.failed.set(); future.cancel(); raise

    def event(self, kind, value):
        encoded = json.dumps(value, ensure_ascii=True)
        if self.cleaning_up.is_set() and kind == 'log':
            length = len(encoded.encode())
            if self.cleanup_bytes + length <= 16384:
                self.cleanup_logs.append(value); self.cleanup_bytes += length
            else: self.cleanup_truncated = True
            return
        if self.cleaning_up.is_set() and kind == 'normal-reset' and self.failed.is_set(): return
        self.log_bytes += len(encoded.encode())
        if self.log_bytes > 2 * 1048576:
            self.failed.set(); raise ValueError('Bounded NAS diagnostics exhausted')
        return self.request({'op': 'event', 'kind': kind, 'value': value})


class BackupSession(probe.NasSession):
    async def request(self, value):
        async with self.lock:
            raw = json.dumps(value, ensure_ascii=True, allow_nan=False)
            if len(raw.encode()) > probe.MAX_EVENT: raise ValueError('Backup packet exceeds bounds')
            self.process.stdin.write(raw + '\n'); await self.process.stdin.drain()
            reply = await self.line()
            if not isinstance(reply, dict): raise ValueError('Backup reply is invalid')
            return reply

    async def event(self, kind, value):
        if (await self.request({'op': 'event', 'kind': kind, 'value': value})).get('saved') is not True:
            raise RuntimeError('Backup metadata was not durably stored')

    async def finish(self, result):
        reply = await self.request({'op': 'finish', 'result': validate_summary(result)})
        if reply.get('finished') is not True: raise RuntimeError('Backup operation receipt missing')
        self.process.stdin.write_eof()


NAS_SERVER = GUARD + r'''
import base64,datetime,hashlib,json,sys,types,uuid
from contextlib import suppress
package=types.ModuleType('healthdb');package.__path__=[];sys.modules['healthdb']=package
storage=types.ModuleType('healthdb.storage');storage.__package__='healthdb';sys.modules[storage.__name__]=storage
exec(SOURCES['healthdb/storage.py'],storage.__dict__)
core=types.ModuleType('healthdb.controller_backup');core.__package__='healthdb';sys.modules[core.__name__]=core
exec(SOURCES['healthdb/controller_backup.py'],core.__dict__)
root,guard=storage.data_root(),storage.require_nas_path
parent=guard(root/'devices'/'mr60bha2')
directory=guard(parent/'controller-backups'/'runs'/uuid.uuid4().hex);directory.mkdir(parents=True,exist_ok=False)
writer=None
def read(path):
    with guard(path).open('rb') as source:raw=source.read(1048577)
    if len(raw)>1048576:raise ValueError('Prior metadata exceeds bounds')
    return raw
def save(name,value):
    raw=json.dumps(value,ensure_ascii=True,allow_nan=False,indent=2).encode()
    if len(raw)>1048576:raise ValueError('Backup metadata exceeds bounds')
    path=guard(directory/name)
    with path.open('xb') as output:output.write(raw);output.flush();os.fsync(output.fileno())
    if guard(path).read_bytes()!=raw:raise OSError('Backup metadata readback differs')
try:
    pointer=json.loads(read(parent/'controller-probes'/'latest.json'));prior=guard(pointer['directory'])
    if prior.parent!=guard(parent/'controller-probes'/'runs'):raise ValueError('Prior probe scope differs')
    result=json.loads(read(prior/'result.json'))
    if (result.get('status')!='controller_metadata_saved' or result.get('usb_state_restored') is not True
            or result.get('usb_cleanup_required') is not False or result.get('lease_mac_matches') is not True
            or result.get('flash_read') is not False):raise ValueError('A clean reviewed metadata probe is required')
    def one(pattern):
        matches=list(prior.glob(pattern))
        if len(matches)!=1:raise ValueError('Prior evidence is ambiguous')
        return json.loads(read(matches[0]))
    identity,security,metadata=one('*-identity.json'),one('*-security.json'),one('*-probe.json')
    expected={'chip_name':metadata.get('chip_name'),'flash_size_bytes':metadata.get('flash_size_bytes'),
        'flash_size_label':metadata.get('flash_size_label'),'factory_base_mac':identity.get('factory_base_mac'),'security':security}
    if identity.get('matched') is not True:raise ValueError('Prior identity was not matched')
    core.matching_live_metadata(expected,expected)
    prior_started=json.loads(read(prior/'started.json'));old_inventory_path=guard(prior_started['inventory_source'])
    if old_inventory_path.parent!=guard(parent/'inventory'):raise ValueError('Prior inventory scope differs')
    inventories=sorted((guard(p) for p in guard(parent/'inventory').glob('windows-xiao-upload-*.json')),key=lambda p:p.stat().st_mtime)
    if not inventories:raise ValueError('Current confirmed inventory is missing')
    inventory_raw,old_inventory_raw,lease_raw=read(inventories[-1]),read(old_inventory_path),read(parent/'network-provisioning.json')
    save('started.json',{'started_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'prior_probe':str(prior),'inventory_source':str(inventories[-1]),'inventory_sha256':hashlib.sha256(inventory_raw).hexdigest(),
        'lease_sha256':hashlib.sha256(lease_raw).hexdigest(),'expected':expected,
        **core.initial_operation_evidence(READ_METHOD),
        'flash_programmed':False,'fuses_programmed':False})
    writer=core.OriginalWriter(directory,expected['flash_size_bytes'],read_method=READ_METHOD)
    print(json.dumps({'ready':True,'inventory':json.loads(inventory_raw),'prior_inventory':json.loads(old_inventory_raw),
                      'lease':json.loads(lease_raw),'expected':expected}),flush=True)
    events=0;image_failed=False
    allowed={'usb-state','bind','attach','usb-cleanup','serial-inventory','log','identity','security','probe','normal-reset','failure','versions','read-begin','read-rate','stub-provenance','stub-status'}
    while True:
        line=sys.stdin.buffer.readline(1048577)
        if not line or len(line)>1048576:raise ValueError('Backup protocol ended or exceeded bounds')
        value=json.loads(line)
        if not isinstance(value,dict):raise ValueError('Invalid backup packet')
        op=value.get('op')
        if op=='event' and set(value)=={'op','kind','value'} and value['kind'] in allowed:
            events+=1
            if events>4096:raise ValueError('Backup event count exceeds bounds')
            if value['kind']=='stub-provenance':
                if set(value['value'])!={'artifact_b64','details'}:raise ValueError('Invalid stub provenance packet')
                artifact=base64.b64decode(value['value']['artifact_b64'],validate=True)
                details=writer.preserve_stub_artifact(artifact)
                if details!=value['value']['details']:raise ValueError('RAM-stub provenance differs')
            elif value['kind']=='stub-status':
                v=value['value']
                if set(v)!={'attempted','uploaded','verified'}:raise ValueError('Invalid stub proof packet')
                writer.record_stub_status(v['attempted'],v['uploaded'],v['verified'])
            save(str(events).zfill(4)+'-'+value['kind']+'.json',value['value'])
            print('{"saved":true}',flush=True)
        elif op in {'start_pass','image_chunk','end_pass'}:
            try:
                if image_failed:raise ValueError('Image transfer already failed')
                if op=='start_pass' and set(value)=={'op','pass','length'}:
                    reply=writer.begin(value['pass'],value['length'])
                elif op=='image_chunk' and set(value)=={'op','pass','offset','data_b64'}:
                    encoded=value['data_b64']
                    if not isinstance(encoded,str) or len(encoded)>4*((core.CHUNK_BYTES+2)//3):raise ValueError('Image encoding exceeds bounds')
                    raw=base64.b64decode(encoded,validate=True)
                    reply=writer.append(value['pass'],value['offset'],raw)
                elif op=='end_pass' and set(value)=={'op','pass','sha256'}:
                    reply=writer.finish(value['pass'],value['sha256'])
                    if value['pass']==2 and reply['two_passes_match'] is not True:
                        image_failed=True;reply={'saved':False,'error':'image_mismatch'}
                else:raise ValueError('Image packet schema differs')
                print(json.dumps(reply),flush=True)
            except BaseException as failure:
                image_failed=True;writer.fail(failure);writer.close()
                print('{"saved":false,"error":"backup_rejected"}',flush=True)
        elif op=='finish' and set(value)=={'op','result'}:
            outcome=value['result']
            if outcome.get('backup_verified') is True and writer.receipt.get('backup_verified') is not True:
                raise ValueError('Public success lacks verified NAS originals')
            if (outcome.get('read_method')!=READ_METHOD
                    or outcome.get('stub_uploaded')!=writer.receipt['stub_uploaded']
                    or outcome.get('stub_running_verified')!=writer.receipt['stub_running_verified']):
                raise ValueError('Public reader description differs from preserved loader proof')
            if outcome.get('backup_verified') is not True and writer.receipt['passes']:
                writer.fail(ValueError('Controller capture did not complete'))
            save('result.json',outcome)
            pointer=guard(parent/'controller-backups'/'latest.json');pending=guard(pointer.with_name('latest-'+uuid.uuid4().hex+'.pending'))
            raw=json.dumps({'directory':str(directory),'finished_at':datetime.datetime.now(datetime.timezone.utc).isoformat()}).encode()
            with pending.open('xb') as output:output.write(raw);output.flush();os.fsync(output.fileno())
            os.replace(pending,pointer)
            if guard(pointer).read_bytes()!=raw:raise OSError('Backup pointer readback differs')
            print('{"finished":true}',flush=True);break
        else:raise ValueError('Unrecognized backup packet')
except BaseException as failure:
    if writer is not None:writer.fail(failure)
    with suppress(Exception):save('server-failure.json',{'type':type(failure).__name__,'error':str(failure)})
    print('{"ready":false}',flush=True)
    raise SystemExit(1)
finally:
    if writer is not None:writer.close()
'''


async def run_remote(sources, *, backup=False, ram_stub=False, console=None):
    with probe.operation_lock():
        return await _run_remote(sources, backup=backup, ram_stub=ram_stub, console=console)


async def _run_remote(sources, *, backup=False, ram_stub=False, console=None):
    import asyncssh
    import importlib.metadata
    if importlib.metadata.version('asyncssh') != '2.24.2': raise ValueError('Pinned SSH runtime required')
    ssh = subprocess.run(['ssh', '-G', 'agent.home.arpa'], capture_output=True, text=True, timeout=5)
    if ssh.returncode: raise RuntimeError('Existing SSH configuration unavailable')
    keys = [str(path) for line in ssh.stdout.splitlines() if line.startswith('identityfile ')
            and (path := Path(line.split(' ', 1)[1]).expanduser()).is_file()]
    known_hosts = Path.home() / '.ssh' / 'known_hosts'
    if not known_hosts.is_file(): raise RuntimeError('Existing SSH host-key trust required')
    if type(ram_stub) is not bool: raise ValueError('Reader selection must be explicit')
    read_method = 'ram-stub' if ram_stub else 'rom'
    server = 'SOURCES=' + repr(sources) + '\nREAD_METHOD=' + repr(read_method) + '\n' + NAS_SERVER
    command = ' '.join(shlex.quote(x) for x in ['systemd-run', '--user', '--quiet', '--wait', '--pipe', '--collect',
        '--unit=health-controller-backup-nas-' + uuid.uuid4().hex, '--property=MemorySwapMax=0',
        '--property=MemoryMax=384M', '--property=LimitCORE=0', '--property=NoNewPrivileges=yes',
        '--property=RuntimeMaxSec=' + str(READ_DEADLINE + 300), '/usr/bin/python3', '-B', '-I', '-c', server])
    async with asyncssh.connect('agent.home.arpa', username='megan', known_hosts=str(known_hosts),
                                client_keys=keys, config=None, connect_timeout=15) as connection:
        async with connection.create_process(command, encoding='utf-8') as process:
            sink = BackupSession(process); ready = await sink.line()
            if not isinstance(ready, dict) or ready.get('ready') is not True: raise RuntimeError('Guarded NAS backup writer is not ready')
            result = summary(details_saved_on_nas=True, read_method=read_method)
            selected, ownership, cleaned = None, {}, False
            usbipd = '/mnt/c/Program Files/usbipd-win/usbipd.exe'
            async def execute_usb(arguments):
                return await asyncio.to_thread(subprocess.run, [usbipd, *arguments], capture_output=True, timeout=45)
            async def usb(kind, arguments):
                operation = await execute_usb(arguments)
                await sink.event(kind, {'returncode': operation.returncode,
                    'stdout_b64': base64.b64encode(operation.stdout).decode(),
                    'stderr_b64': base64.b64encode(operation.stderr).decode()})
                return operation
            async def finish():
                nonlocal cleaned
                if not cleaned and selected is not None:
                    cleaned = True
                    try: await probe.restore_usb_state(sink, selected, ownership, result, execute_usb)
                    except BaseException as failure:
                        result['usb_cleanup_required'] = True
                        with suppress(Exception): await sink.event('failure', {'phase': 'usb-cleanup', 'type': type(failure).__name__, 'error': str(failure)})
                if console is not None and console.getvalue():
                    await sink.event('log', {'unexpected_library_output': console.getvalue()})
                await sink.finish(result)
            try:
                selected = probe.selected_identity(ready.get('inventory'), ready.get('lease'))
                prior = probe.selected_identity(ready.get('prior_inventory'), ready.get('lease'))
                expected = ready.get('expected')
                if (selected['instance_id'].upper() != prior['instance_id'].upper()
                        or selected['expected_mac'] != expected.get('factory_base_mac')):
                    raise ValueError('Physical USB/controller identity differs from the reviewed probe')
                matching_live_metadata(expected, expected)
                artifact = packaged_stub_artifact() if ram_stub else None
                if artifact is not None:
                    await sink.event('stub-provenance', {'artifact_b64': base64.b64encode(artifact['raw']).decode('ascii'),
                                                         'details': artifact['details']})
                if not backup:
                    result['status'] = 'controller_backup_preflight_ready'
                    await finish(); return result
                if not Path(usbipd).is_file(): raise RuntimeError('Verified USBIPD executable unavailable')
                operation = await usb('usb-state', ['state'])
                if operation.returncode: raise RuntimeError('Current USB state unavailable')
                original = probe.usb_state_record(json.loads(operation.stdout.decode('utf-8-sig')), selected)
                if original['ClientIPAddress'] is not None: raise ValueError('Selected USB controller is already attached')
                ownership.update(original=original, bind_attempted=False, attach_attempted=False)
                await sink.event('bind', {'phase': 'intent', 'previously_shared': original['PersistedGuid'] is not None})
                ownership['bind_attempted'] = True
                operation = await usb('bind', ['bind', '--hardware-id', selected['hardware_id']])
                if operation.returncode:
                    combined = (operation.stdout + operation.stderr).lower()
                    if b'administrator' in combined or b'access' in combined:
                        result.update(status='controller_backup_admin_required', admin_required=True)
                        await finish(); return result
                    raise RuntimeError('Native USB sharing failed')
                operation = await usb('usb-state', ['state'])
                if operation.returncode: raise RuntimeError('Shared USB state unavailable')
                bound = probe.usb_state_record(json.loads(operation.stdout.decode('utf-8-sig')), selected)
                if bound['PersistedGuid'] is None: raise ValueError('Native USB sharing unconfirmed')
                ownership['bound_guid'] = bound['PersistedGuid']
                await sink.event('attach', {'phase': 'intent', 'previously_attached': False})
                ownership['attach_attempted'] = True
                operation = await usb('attach', ['attach', '--wsl', 'Ubuntu-24.04', '--hardware-id', selected['hardware_id']])
                if operation.returncode: raise RuntimeError('Native USB attachment failed')
                operation = await usb('usb-state', ['state'])
                if operation.returncode: raise RuntimeError('Attached USB state unavailable')
                attached = probe.usb_state_record(json.loads(operation.stdout.decode('utf-8-sig')), selected)
                if attached['ClientIPAddress'] is None: raise ValueError('Native USB attachment unconfirmed')
                ownership['attached_ip'] = attached['ClientIPAddress']
                from serial.tools import list_ports
                from esptool import cmds, config
                from esptool.logger import TemplateLogger, log
                from esptool.util import flash_size_bytes
                if importlib.metadata.version('esptool') != '5.7.0': raise ValueError('Pinned ROM reader required')
                configured, config_path = config.load_config_file()
                if config_path is not None or any(configured.has_option('esptool', key) and configured.get('esptool', key)
                        for key in ('custom_reset_sequence', 'custom_hard_reset_sequence')):
                    raise ValueError('Custom esptool reset configuration requires review')
                ports = []
                for _ in range(20):
                    ports = list(list_ports.comports())
                    if any((getattr(p, 'vid', None), getattr(p, 'pid', None)) == probe.PUBLIC_USB for p in ports): break
                    await asyncio.sleep(0.25)
                await sink.event('serial-inventory', [{'device': p.device, 'vid': p.vid, 'pid': p.pid,
                    'serial_number': p.serial_number, 'location': p.location, 'description': p.description} for p in ports])
                port = probe.serial_selection(ports)
                bridge = ThreadBridge(sink, asyncio.get_running_loop())
                class Logger(TemplateLogger):
                    def print(self, *args, **kwargs): bridge.event('log', {'level': 'print', 'message': ''.join(str(x) for x in args)})
                    def note(self, message): bridge.event('log', {'level': 'note', 'message': str(message)})
                    def warning(self, message): bridge.event('log', {'level': 'warning', 'message': str(message)})
                    def error(self, message): bridge.event('log', {'level': 'error', 'message': str(message)})
                    def stage(self, finish=False): bridge.event('log', {'stage_finished': bool(finish)})
                    def progress_bar(self, *args, **kwargs): pass
                    def set_verbosity(self, verbosity): pass
                log.set_logger(Logger())
                active = {}
                task = asyncio.create_task(asyncio.to_thread(capture_rom, port, expected, selected,
                    cmds, flash_size_bytes, bridge, result, active, artifact))
                try:
                    await asyncio.wait_for(asyncio.shield(task), READ_DEADLINE)
                    result['status'] = 'controller_backup_saved'
                except asyncio.TimeoutError:
                    bridge.failed.set()
                    loader = active.get('loader')
                    # PySerial's cancellation APIs interrupt pending I/O without
                    # writing device data or changing DTR/RTS. Cleanup remains
                    # the reviewed normal reset and exact owned USB restoration.
                    if loader is not None:
                        for name in ('cancel_read', 'cancel_write'):
                            callback = getattr(getattr(loader, '_port', None), name, None)
                            if callable(callback):
                                with suppress(Exception): callback()
                    with suppress(Exception): await asyncio.wait_for(asyncio.shield(task), 15)
                    raise
                finally:
                    if bridge.cleanup_logs or bridge.cleanup_truncated:
                        with suppress(Exception): await sink.event('log', {'normal_reset_cleanup': bridge.cleanup_logs,
                                                                         'cleanup_logs_truncated': bridge.cleanup_truncated})
                await finish(); return result
            except BaseException as failure:
                result['status'] = ('controller_backup_mismatch' if isinstance(failure, OriginalsDiffer) else
                                    'controller_backup_too_slow' if isinstance(failure, ReadTooSlow) else 'controller_backup_failed')
                with suppress(Exception): await sink.event('failure', {'type': type(failure).__name__, 'error': str(failure), 'traceback': traceback.format_exc()})
                with suppress(Exception): await finish()
                return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backup', action='store_true')
    parser.add_argument('--ram-stub', action='store_true', help='Use only the pinned standard C6 RAM reader after ROM identity/security checks')
    args = parser.parse_args(argv)
    project = Path(__file__).resolve().parents[1]
    sources = {name: (project / name).read_text(encoding='utf-8-sig') for name in CORE_FILES}
    payload = {'sources': sources, 'probe': (project / 'tools/probe_radar_controller.py').read_text(encoding='utf-8-sig'),
               'backup': Path(__file__).read_text(encoding='utf-8-sig'), 'guard': GUARD,
               'allowed': args.backup, 'ram_stub': args.ram_stub}
    worker = GUARD + r'''
import asyncio,contextlib,json,sys,types
p=json.load(sys.stdin)
b=types.ModuleType('bangle_remote');b.GUARD=p['guard'];sys.modules['bangle_remote']=b
package=types.ModuleType('healthdb');package.__path__=[];sys.modules['healthdb']=package
for name in ('storage','controller_backup'):
    m=types.ModuleType('healthdb.'+name);m.__package__='healthdb';sys.modules[m.__name__]=m
    exec(p['sources']['healthdb/'+name+'.py'],m.__dict__)
q=types.ModuleType('probe_radar_controller');q.__file__='public-controller-probe.py';sys.modules[q.__name__]=q
exec(p['probe'],q.__dict__)
n={'__name__':'protected_controller_backup','__file__':'public-controller-backup.py'}
exec(p['backup'],n)
console=q.PrivateConsole()
try:
    with contextlib.redirect_stdout(console),contextlib.redirect_stderr(console):
        result=asyncio.run(n['run_remote'](p['sources'],backup=p['allowed'],ram_stub=p['ram_stub'],console=console))
except BaseException as failure:
    result=n['summary']('controller_backup_busy' if type(failure).__name__=='BlockingIOError' else 'controller_backup_failed',
                       read_method='ram-stub' if p['ram_stub'] else 'rom')
print(json.dumps(n['validate_summary'](result)))
'''
    try:
        command = ['wsl', '-d', 'Ubuntu-24.04', '--', 'systemd-run', '--user', '--quiet', '--wait', '--pipe', '--collect',
            '--unit=health-controller-backup-' + uuid.uuid4().hex, '--setenv=WSL_INTEROP', '--setenv=WSL_DISTRO_NAME',
            '--property=MemorySwapMax=0', '--property=MemoryMax=384M', '--property=LimitCORE=0', '--property=NoNewPrivileges=yes',
            '--property=RuntimeMaxSec=' + str(READ_DEADLINE + 300),
            '/home/megan/.venvs/mr60bha2-flash-tools/bin/python', '-B', '-I', '-c', worker]
        completed = subprocess.run(command, input=json.dumps(payload).encode(), capture_output=True, timeout=READ_DEADLINE + 330)
        result = validate_summary(json.loads(completed.stdout)); print(json.dumps(result))
        return 0 if (result['status'] in {'controller_backup_preflight_ready', 'controller_backup_saved'}
                     and not result['usb_cleanup_required']) else 1
    except BaseException:
        print(json.dumps(summary())); return 1


if __name__ == '__main__': raise SystemExit(main())
