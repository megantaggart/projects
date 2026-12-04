"""Bounded NAS preservation and separate control of the stock Health boot logger.

Archive reads original source bytes only. It never decodes health records, changes
the clock, acknowledges data, or imports observations. A separate explicit disable
operation can replace only health.boot.js after archived originals and an accepted
replacement have been proved. No history file or app metadata is written.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
from contextlib import suppress
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import uuid
import zlib

from .bangle_agent import protect_runtime, reconnect_agent, wait_authenticated, watch_operation_lock
from .bangle_capture import (bond_saved_on_nas, load_profile,
                             require_bluetooth_nas_storage, save_json)
from .bluetooth_adapter import require_identity, resolve_identity
from .storage import data_root, require_nas_path

FIXED = ('health.boot.js', 'health.info', 'bootupdate.js', 'boot.info')
OPTIONAL = ('health.json',)
STOCK_BOOT = 'health.boot.js'
LOGGER = 'healthmon.boot.js'
NOOP = b'void 0;\n'
MAX_FILES = 16
MAX_FILE_BYTES = 262144
MAX_TOTAL_BYTES = 262144
CHUNK_BYTES = 768
MODES = {'plan', 'archive', 'disable', 'check'}
STATUSES = {'stock_plan_prepared', 'stock_archive_saved', 'stock_archive_changed',
            'stock_disabled_verified_not_reloaded', 'stock_logging_disabled',
            'stock_logging_restored', 'stock_check_unconfigured',
            'stock_disable_recovery_required', 'stock_failed'}

# The same limits are enforced on both sides. Espruino 2v29 has no counted
# quantifiers or noncapturing groups, so the watch uses explicit string checks.
LIST_EXPRESSION = (
    "var s=require('Storage'),f=s.list().filter(function(n){"
    "if(n==='health.boot.js'||n==='health.info'||n==='health.json'||n==='bootupdate.js'||n==='boot.info')return true;"
    "if(typeof n!=='string'||n.length<17||n.length>18||n.substr(0,7)!=='health-'||n.substr(-4)!=='.raw')return false;"
    "var p=n.substring(7,n.length-4).split('-');"
    "return p.length===2&&p[0].length===4&&p[1].length>0&&p[1].length<3&&"
    "!/[^0-9]/.test(p[0]+p[1])&&+p[1]>=1&&+p[1]<=12;});"
    "if(f.length>16)throw Error('Stock file count exceeds bounds');"
    "return {files:f.map(function(n){var v=s.read(n);if(v===undefined)throw Error('Stock source disappeared');"
    "return {name:n,length:v.length};})};")


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def stock_name(name):
    if name in FIXED + OPTIONAL:
        return True
    if not isinstance(name, str):
        return False
    match = re.fullmatch(r'health-([0-9]{4})-([0-9]{1,2})\.raw', name)
    return bool(match and 1 <= int(match[2]) <= 12)


def integer(value, low=0, high=MAX_FILE_BYTES):
    if type(value) is not int or not low <= value <= high:
        raise ValueError('Stock source integer exceeds bounds')
    return value


def manifest(value):
    files = value.get('files') if isinstance(value, dict) else None
    if (not isinstance(files, list) or len(files) > MAX_FILES
            or any(not isinstance(row, dict) or set(row) != {'name', 'length'}
                   or not stock_name(row['name']) for row in files)):
        raise ValueError('Stock source manifest is invalid')
    names = [row['name'] for row in files]
    if len(set(names)) != len(names) or any(name not in names for name in FIXED):
        raise ValueError('Required stock source is missing or duplicated')
    result = [{'name': row['name'], 'length': integer(row['length'])} for row in files]
    if sum(row['length'] for row in result) > MAX_TOTAL_BYTES:
        raise ValueError('Stock sources exceed one-session byte bounds')
    if any(not row['length'] for row in result if row['name'] in FIXED):
        raise ValueError('Required stock code or metadata is empty')
    return sorted(result, key=lambda row: (row['name'] not in FIXED, row['name']))


async def file_length(rpc, name, *, identity=None):
    if not stock_name(name) and name != LOGGER:
        raise ValueError('Source filename is outside the reviewed scope')
    if identity is not None:
        await identity()
    value = await rpc.ask("var v=require('Storage').read(" + json.dumps(name) + ");"
                          "return {exists:v!==undefined,length:v===undefined?0:v.length};")
    if not isinstance(value, dict) or type(value.get('exists')) is not bool:
        raise ValueError('Stock file bounds are invalid')
    length = integer(value.get('length'))
    if value['exists'] is not True:
        raise ValueError('Reviewed stock source is unavailable')
    return length


async def capture_prefix(rpc, name, length, destination, *, identity=None):
    """Flush each original byte chunk on NAS; keep a partial file on failure."""
    if not stock_name(name) and name != LOGGER:
        raise ValueError('Source filename is outside the reviewed scope')
    integer(length)
    destination = require_nas_path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    received = 0
    digest = hashlib.sha256()
    with destination.open('xb') as output:
        while received < length:
            if identity is not None:
                await identity()
            count = min(CHUNK_BYTES, length - received)
            value = await rpc.ask("return btoa(require('Storage').read(" + json.dumps(name)
                                  + ',' + str(received) + ',' + str(count) + '));')
            if not isinstance(value, str):
                raise ValueError('Stock source reply is not encoded bytes')
            try:
                raw = base64.b64decode(value, validate=True)
            except (ValueError, binascii.Error) as error:
                raise ValueError('Stock source reply is not valid base64') from error
            if not 0 < len(raw) <= count:
                raise ValueError('Stock source reply exceeds requested bounds')
            require_nas_path(destination)
            output.write(raw); output.flush(); os.fsync(output.fileno())
            digest.update(raw); received += len(raw)
            if len(raw) != count:
                raise ValueError('Stock source changed or transfer is incomplete')
    raw_on_nas = require_nas_path(destination).read_bytes()
    if len(raw_on_nas) != length or hashlib.sha256(raw_on_nas).hexdigest() != digest.hexdigest():
        raise OSError('Stock source NAS readback differs')
    return {'length': received, 'sha256': digest.hexdigest(), 'complete': True}


async def archive_sources(rpc, directory, *, identity=None):
    directory = require_nas_path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if identity is not None:
        await identity()
    listing = await rpc.ask(LIST_EXPRESSION)
    save_json(directory / 'initial-manifest.json', listing)
    selected = manifest(listing)
    records = []
    receipt = {'mode': 'source_only_not_imported', 'started_at': utc_now(),
               'watch_writes': False, 'history_decoded': False, 'database_written': False,
               'files': records, 'complete': False, 'all_sources_stable': False}
    save_json(directory / 'archive.json', receipt)
    verification_total = 0
    try:
        for item in selected:
            name, length = item['name'], item['length']
            record = {'name': name, 'initial_length': length, 'complete': False}
            records.append(record); save_json(directory / 'archive.json', receipt)
            first = await capture_prefix(rpc, name, length, directory / 'source' / name, identity=identity)
            record['first'] = first
            after_first = await file_length(rpc, name, identity=identity)
            record['length_after_source'] = after_first
            verification_total += after_first
            if verification_total > MAX_TOTAL_BYTES:
                raise ValueError('Verification sources exceed one-session byte bounds')
            second = await capture_prefix(rpc, name, after_first, directory / 'verification' / name, identity=identity)
            record['verification'] = second
            after_verify = await file_length(rpc, name, identity=identity)
            record.update(length_after_verification=after_verify, complete=True,
                          bytes_unchanged=first['sha256'] == second['sha256'],
                          length_unchanged=length == after_first == after_verify,
                          append_tail_not_captured=max(0, after_verify - after_first),
                          in_place_change_detected=(length == after_first
                                                    and first['sha256'] != second['sha256']))
            save_json(directory / 'archive.json', receipt)
        if identity is not None:
            await identity()
        final_listing = await rpc.ask(LIST_EXPRESSION)
        save_json(directory / 'final-manifest.json', final_listing)
        final_selected = manifest(final_listing)
        stable = (selected == final_selected and all(row['bytes_unchanged']
                  and row['length_unchanged'] for row in records))
        receipt.update(complete=True, all_sources_stable=stable, finished_at=utc_now(),
                       source_consistency='two equal reads; source was not frozen' if stable else 'mutable source changed; versions retained')
        save_json(directory / 'archive.json', receipt)
        return receipt
    except BaseException as error:
        receipt.update(failed_at=utc_now(), error_type=type(error).__name__, error=str(error),
                       partial_sources_retained=True)
        save_json(directory / 'archive.json', receipt)
        raise


def stock_directory(root):
    return require_nas_path(Path(root) / 'devices' / 'bangle2' / 'stock-health')


def load_json(path):
    value = json.loads(bounded_bytes(path))
    if not isinstance(value, dict):
        raise ValueError('Stock review state must be an object')
    return value


def source_identity(profile):
    """Private stable identities bind an archive to this reviewed watch/radio."""
    fields = ('device_id', 'model', 'confirmed_firmware', 'address',
              'adapter_controller_address')
    if any(not isinstance(profile.get(key), str) or not profile[key] for key in fields):
        raise ValueError('A stable private source identity is required')
    return {key: profile[key] for key in fields}


def bounded_bytes(path, maximum=MAX_FILE_BYTES):
    path = require_nas_path(path)
    if path.stat().st_size > maximum:
        raise ValueError('Reviewed NAS source exceeds bounds')
    with path.open('rb') as source:
        raw = source.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError('Reviewed NAS source grew beyond bounds')
    return raw


def digest(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def persisted_wire_integer(value, low=0, high=0xFFFFFFFF):
    # The sync decoder preserves JSON number spelling as JSONNumber (a str
    # subclass); its NAS JSON receipts consequently contain digit strings.
    if isinstance(value, str) and re.fullmatch(r'[0-9]+', value) and len(value) <= 16:
        value = int(value)
    return integer(value, low=low, high=high)


def verified_archive(directory, profile):
    """Read both complete bounded versions again before authorizing a write."""
    archive = load_json(directory / 'archive.json')
    if (archive.get('complete') is not True or archive.get('all_sources_stable') is not True
            or archive.get('source_identity') != source_identity(profile)
            or any(archive.get(key) is not False for key in
                   ('watch_writes', 'history_decoded', 'database_written'))):
        raise ValueError('A complete stable archive of this watch is required')
    initial = manifest(load_json(directory / 'initial-manifest.json'))
    final = manifest(load_json(directory / 'final-manifest.json'))
    rows = archive.get('files')
    if (initial != final or not isinstance(rows, list) or len(rows) != len(initial)
            or any(not isinstance(row, dict) for row in rows)
            or len({row.get('name') for row in rows}) != len(rows)):
        raise ValueError('Reviewed archive manifests differ')
    contents = {}
    for item in initial:
        name, length = item['name'], item['length']
        matches = [row for row in rows if row.get('name') == name]
        if len(matches) != 1:
            raise ValueError('Reviewed archive source is missing')
        row = matches[0]
        if (any(row.get(key) is not True for key in ('complete', 'bytes_unchanged', 'length_unchanged'))
                or row.get('in_place_change_detected') is not False
                or any(type(row.get(key)) is not int or row[key] != length for key in
                       ('initial_length', 'length_after_source', 'length_after_verification'))):
            raise ValueError('Reviewed archive source was unstable')
        first = bounded_bytes(directory / 'source' / name)
        second = bounded_bytes(directory / 'verification' / name)
        checksum = hashlib.sha256(first).hexdigest()
        if len(first) != length or second != first:
            raise ValueError('Archived source versions no longer match')
        for key in ('first', 'verification'):
            evidence = row.get(key)
            if (not isinstance(evidence, dict) or evidence.get('complete') is not True
                    or type(evidence.get('length')) is not int or evidence['length'] != length
                    or evidence.get('sha256') != checksum):
                raise ValueError('Archived source checksum or length differs')
        contents[name] = first
    # This code is reviewed for the actual shipped apps. A changed app version
    # needs a new source review rather than accepting an old metadata flag.
    for name, app_id, version in (('health.info', 'health', '0.37'), ('boot.info', 'boot', '0.69')):
        metadata = json.loads(contents[name])
        if (not isinstance(metadata, dict) or metadata.get('id') != app_id
                or metadata.get('version') != version):
            raise ValueError('Stock app version differs from the reviewed source')
    return contents


def accepted_info(info, profile):
    security = info.get('link_security') if isinstance(info, dict) else None
    if (not isinstance(info, dict) or info.get('kind') != 'info'
            or info.get('schema') != 'bangle-health-v1' or info.get('hardware') != 'BANGLEJS2'
            or info.get('firmware') != profile['confirmed_firmware']
            or info.get('logger_version') != 'healthmon-2'
            or info.get('mode') != 'bounded_backlog_and_live'
            or info.get('trusted_host_configured') is not True or info.get('time_sync_enabled') is not True
            or not isinstance(security, dict)
            or any(security.get(key) is not True for key in ('connected', 'encrypted', 'mitm_protected', 'bonded'))
            or not isinstance(info.get('session_id'), str)
            or not re.fullmatch(r'[0-9a-f]{16}', info['session_id'])
            or info.get('backlog_stopped') is not False
            or persisted_wire_integer(info.get('backlog_unstored_events')) != 0):
        raise ValueError('Accepted replacement link, storage and clock mode are required')
    return info


def accepted_replacement(root, profile, approval):
    proof_path = require_nas_path(approval.get('replacement_proof', ''))
    expected_parent = require_nas_path(Path(root) / 'devices' / 'bangle2' / 'sync-runs')
    if (proof_path.parent.parent.parent != expected_parent or proof_path.name != 'result.json'
            or proof_path.parent.name != 'cycle'
            or not re.fullmatch(r'[0-9a-f]{32}', proof_path.parent.parent.name)):
        raise ValueError('Accepted replacement proof must be this watch sync result')
    evidence = {}
    for name, field in (('result.json', 'replacement_proof_sha256'),
                        ('final-info.json', 'replacement_final_info_sha256'),
                        ('clock-receipt.json', 'replacement_clock_sha256')):
        raw = bounded_bytes(proof_path.parent / name)
        if not digest(approval.get(field)) or hashlib.sha256(raw).hexdigest() != approval[field]:
            raise ValueError('Replacement acceptance evidence changed')
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError('Replacement acceptance evidence must be an object')
        evidence[name] = value
    proof = evidence['result.json']
    count = proof.get('files_imported')
    if (proof.get('status') != 'sync_complete' or proof.get('details_saved_on_nas') is not True
            or type(count) is not int or not 1 <= count <= 64
            or type(proof.get('files_acknowledged')) is not int or proof['files_acknowledged'] != count
            or proof.get('loss_review_required') is not False):
        raise ValueError('A completed replacement import and acknowledgement are required')
    info = accepted_info(evidence['final-info.json'], profile)
    clock = evidence['clock-receipt.json']
    after = accepted_info(clock.get('after'), profile)
    if (clock.get('verified') is not True or clock.get('session_id') != info['session_id']
            or after['session_id'] != info['session_id']
            or any(not isinstance(clock.get(key), dict) or clock[key].get('verified') is not True
                   for key in ('host', 'host_after'))):
        raise ValueError('Verified replacement clock evidence is required')
    loss_path = require_nas_path(Path(root) / 'devices' / 'bangle2' / 'sync-loss-review.json')
    if loss_path.exists() and load_json(loss_path).get('review_required') is not False:
        raise ValueError('Outstanding replacement data loss needs review')
    receipts = sorted(proof_path.parent.glob('hmon-*.log.receipt.json'))
    if len(receipts) != count:
        raise ValueError('Replacement import receipt count differs')
    total = 0
    for path in receipts:
        if not re.fullmatch(r'hmon-[0-9a-f]{16}\.log\.receipt\.json', path.name):
            raise ValueError('Replacement source name differs')
        receipt = load_json(path)
        name = path.name[:-len('.receipt.json')]
        length = integer(receipt.get('length'), low=1, high=1048576)
        total += length
        if total > 8 * 1048576:
            raise ValueError('Accepted replacement sources exceed bounds')
        raw = bounded_bytes(proof_path.parent / name, maximum=1048576)
        checksum = zlib.crc32(raw) & 0xFFFFFFFF
        ack = receipt.get('acknowledgement')
        if (receipt.get('name') != name or receipt.get('source') != str(proof_path.parent / name)
                or len(raw) != length or receipt.get('sha256') != hashlib.sha256(raw).hexdigest()
                or type(receipt.get('crc32')) is not int or receipt['crc32'] != checksum
                or any(receipt.get(key) is not True for key in ('complete', 'database_committed', 'acknowledged'))
                or not isinstance(ack, dict) or ack.get('kind') != 'ack' or ack.get('name') != name
                or persisted_wire_integer(ack.get('length'), low=1, high=1048576) != length
                or persisted_wire_integer(ack.get('crc32')) != checksum
                or ack.get('status') not in ('erased', 'already_absent')):
            raise ValueError('Replacement source import and acknowledgement were not verified')


def approved_disable(root, profile, security):
    """Require explicit NAS review plus accepted replacement evidence."""
    base = stock_directory(root)
    approval = load_json(base / 'disable-approval.json')
    if (approval.get('allowed') is not True
            or any(security.get(key) is not True for key in ('stock_health_disable_allowed',
                'factory_logging_reviewed', 'official_bootloader_reviewed', 'installer_changes_allowed'))
            or profile.get('confirmed_logger_version') != 'healthmon-2'
            or any(profile.get(key) is not True for key in ('temporary_backlog_allowed', 'automatic_sync_allowed', 'clock_sync_allowed'))
            or not re.fullmatch(r'[0-9a-f]{32}', approval.get('archive_id', ''))
            or any(not digest(approval.get(key)) for key in
                   ('boot_sha256', 'bootupdate_sha256', 'logger_sha256'))):
        raise ValueError('Reviewed archive and replacement approval are required')
    archive_dir = require_nas_path(base / 'archives' / approval['archive_id'])
    contents = verified_archive(archive_dir, profile)
    prior = contents[STOCK_BOOT]
    if (hashlib.sha256(prior).hexdigest() != approval['boot_sha256']
            or hashlib.sha256(contents['bootupdate.js']).hexdigest() != approval['bootupdate_sha256']):
        raise ValueError('Reviewed stock boot or boot updater source differs')
    accepted_replacement(root, profile, approval)
    return approval, prior


async def disable_stock(rpc, root, profile, security, directory, *, identity=None):
    approval, prior = approved_disable(root, profile, security)
    directory = require_nas_path(directory); directory.mkdir(parents=True, exist_ok=True)
    length = await file_length(rpc, STOCK_BOOT, identity=identity)
    await capture_prefix(rpc, STOCK_BOOT, length, directory / 'current-health.boot.js', identity=identity)
    current = require_nas_path(directory / 'current-health.boot.js').read_bytes()
    already_disabled = current == NOOP
    if current != prior and not already_disabled:
        raise ValueError('Current stock boot changed; preserve it for manual recovery review')
    logger_length = await file_length(rpc, LOGGER, identity=identity)
    if not 0 < logger_length <= 16384:
        raise ValueError('Replacement logger source exceeds reviewed bounds')
    await capture_prefix(rpc, LOGGER, logger_length, directory / 'accepted-healthmon.boot.js', identity=identity)
    if hashlib.sha256(bounded_bytes(directory / 'accepted-healthmon.boot.js')).hexdigest() != approval['logger_sha256']:
        raise ValueError('Actual replacement logger differs from accepted source')
    base = stock_directory(root)
    pending_path = base / 'disable-pending.json'
    if already_disabled:
        pending = load_json(pending_path)
        if (pending.get('target') != STOCK_BOOT or pending.get('archive_id') != approval['archive_id']
                or pending.get('prior_sha256') != approval['boot_sha256']
                or pending.get('disabled_sha256') != hashlib.sha256(NOOP).hexdigest()
                or pending.get('logger_sha256') != approval['logger_sha256']
                or pending.get('replacement_proof_sha256') != approval['replacement_proof_sha256']):
            raise ValueError('An unexplained disabled boot file requires recovery review')
    receipt = {'status': 'stock_disable_prepared', 'started_at': utc_now(),
               'target': STOCK_BOOT, 'prior_sha256': approval['boot_sha256'],
               'archive_id': approval['archive_id'], 'logger_sha256': approval['logger_sha256'],
               'replacement_proof_sha256': approval['replacement_proof_sha256'],
               'operation_directory': str(directory),
               'disabled_sha256': hashlib.sha256(NOOP).hexdigest(),
               'watch_history_written': False, 'watch_metadata_written': False,
               'watch_reset': False, 'flash_promotion_atomic': False}
    save_json(directory / 'disable.json', receipt)
    if not already_disabled:
        # A durable intent makes a lost reply or interrupted readback recoverable
        # by an explicit retry. It never authorizes overwriting different bytes.
        save_json(pending_path, receipt)
        if load_json(pending_path) != receipt:
            raise OSError('Stock disable intent NAS readback differs')
    try:
        if not already_disabled:
            # Read again immediately before the single reviewed target write.
            current_length = await file_length(rpc, STOCK_BOOT, identity=identity)
            await capture_prefix(rpc, STOCK_BOOT, current_length, directory / 'prewrite-health.boot.js', identity=identity)
            if bounded_bytes(directory / 'prewrite-health.boot.js') != prior:
                raise ValueError('Stock boot changed before disable; write withheld')
            if identity is not None:
                await identity()
            # Separate from the healthmon installer; no other target is writable.
            if await rpc.ask("return require('Storage').write('health.boot.js'," + json.dumps(NOOP.decode('ascii')) + ');') is not True:
                raise ValueError('Stock boot disable write was not acknowledged')
        after_length = await file_length(rpc, STOCK_BOOT, identity=identity)
        await capture_prefix(rpc, STOCK_BOOT, after_length, directory / 'disabled-health.boot.js', identity=identity)
        if bounded_bytes(directory / 'disabled-health.boot.js') != NOOP:
            raise ValueError('Disabled stock boot readback differs; prior remains on NAS')
        receipt.update(status='stock_disabled_verified_not_reloaded', finished_at=utc_now(),
                       activation='normal_watch_settings_back_required',
                       recovery_reconciled_without_write=already_disabled,
                       active_stock_handlers_verified=False)
        save_json(directory / 'disable.json', receipt)
        save_json(base / 'disable-state.json', receipt)
        if load_json(base / 'disable-state.json') != receipt:
            raise OSError('Verified stock disable state NAS readback differs')
        return receipt
    except BaseException as error:
        receipt.update(status='stock_disable_recovery_required', failed_at=utc_now(),
                       error_type=type(error).__name__, error=str(error), automatic_rollback=False,
                       recovery='explicit check/retry; do not overwrite unexplained current bytes')
        with suppress(Exception):
            save_json(directory / 'disable.json', receipt)
        raise


async def check_stock(rpc, root, directory, *, identity=None):
    base = stock_directory(root)
    state, pending = base / 'disable-state.json', base / 'disable-pending.json'
    if not state.is_file() and not pending.is_file():
        return 'stock_check_unconfigured'
    completed = state.is_file()
    expected = load_json(state if completed else pending)
    if expected.get('disabled_sha256') != hashlib.sha256(NOOP).hexdigest():
        raise ValueError('Unrecognised stock disable state')
    length = await file_length(rpc, STOCK_BOOT, identity=identity)
    await capture_prefix(rpc, STOCK_BOOT, length, require_nas_path(directory) / 'current-health.boot.js', identity=identity)
    raw = require_nas_path(Path(directory) / 'current-health.boot.js').read_bytes()
    status = ('stock_logging_disabled' if raw == NOOP else 'stock_logging_restored') if completed else 'stock_disable_recovery_required'
    save_json(base / 'logging-status.json', {'status': status,
              'checked_at': utc_now(), 'actual_sha256': hashlib.sha256(raw).hexdigest(),
              'verified_scope': 'boot_file_only', 'active_stock_handlers_verified': False,
              'automatic_repair': False, 'reason': 'App Loader or another writer may restore the stock boot file' if raw != NOOP else None})
    return status


async def connected_operation(mode, root, profile, security, directory):
    from bleak import BleakClient
    from tools.install_bangle import UART, find_watch, validate_profile
    validate_profile(profile, security, auditing=True)
    require_bluetooth_nas_storage(root)
    controller = await resolve_identity(profile)
    if not bond_saved_on_nas(root, profile['address'], controller['address']):
        raise ValueError('Selected stock source requires an authenticated NAS bond')
    async def identity():
        await require_identity(controller['name'], controller['address'])
        require_bluetooth_nas_storage(root)
        if not bond_saved_on_nas(root, profile['address'], controller['address']):
            raise ValueError('Authenticated NAS bond disappeared')
    with watch_operation_lock():
        device = await find_watch(profile, controller)
        client = BleakClient(device, pair=False, timeout=60, bluez={'adapter': controller['name']})
        rpc = UART(client, directory)
        try:
            async with reconnect_agent(root, profile, controller, directory / 'agent'):
                await asyncio.wait_for(client.connect(), 60)
                await identity(); await rpc.start()
                actual = await wait_authenticated(lambda: rpc.ask("var s=NRF.getSecurityStatus();return {board:process.env.BOARD,firmware:process.env.VERSION,connected:!!s.connected,encrypted:!!s.encrypted,mitm_protected:!!s.mitm_protected,bonded:!!s.bonded};", secure=False), profile, directory / 'handshake')
                if (not isinstance(actual, dict) or actual.get('board') != 'BANGLEJS2'
                        or actual.get('firmware') != profile['confirmed_firmware']
                        or any(actual.get(key) is not True for key in ('connected','encrypted','mitm_protected','bonded'))):
                    raise ValueError('Live model, firmware and authenticated link must be proved before file access')
            save_json(directory / 'active-link.json', actual)
            if mode == 'archive':
                receipt = await archive_sources(rpc, directory, identity=identity)
                receipt['source_identity'] = source_identity(profile)
                save_json(directory / 'archive.json', receipt)
                base = stock_directory(root)
                save_json(base / 'archive-latest.json', {'archive_id': directory.name,
                          'complete': receipt['complete'], 'all_sources_stable': receipt['all_sources_stable'],
                          'finished_at': receipt['finished_at']})
                return 'stock_archive_saved' if receipt['all_sources_stable'] else 'stock_archive_changed'
            if mode == 'disable':
                return (await disable_stock(rpc, root, profile, security, directory, identity=identity))['status']
            return await check_stock(rpc, root, directory, identity=identity)
        finally:
            try: await rpc.close()
            finally:
                with suppress(Exception): await asyncio.wait_for(client.disconnect(), 5)


async def run(mode='plan'):
    if mode not in MODES: raise ValueError('Unknown stock operation')
    protect_runtime()
    root = data_root(); base = stock_directory(root)
    if mode == 'plan':
        save_json(base / 'plan.json', {'mode': 'plan', 'prepared_at': utc_now(),
                  'archive_fixed_files': list(FIXED), 'archive_optional_files': list(OPTIONAL),
                  'history_filename_scope': 'health-YYYY-M.raw',
                  'max_files': MAX_FILES, 'max_source_bytes': MAX_TOTAL_BYTES,
                  'max_file_bytes': MAX_FILE_BYTES, 'reply_chunk_bytes': CHUNK_BYTES,
                  'disable_target': STOCK_BOOT, 'replacement': LOGGER,
                  'watch_writes': False, 'radio_touched': False,
                  'disable_requires': ['verified complete stable archive', 'explicit NAS disable approval',
                    'actual reviewed boot updater checksum', 'accepted replacement sync proof with imported/acknowledged source',
                    'actual replacement source readback'],
                  'restoration_detection': 'explicit --check reports stock_logging_restored; never automatically rewrites it'})
        return {'status': 'stock_plan_prepared', 'details_saved_on_nas': True}
    from tools.install_bangle import load_security
    profile, security = load_profile(root), load_security(root)
    directory = require_nas_path(base / ('archives' if mode == 'archive' else 'operations') / uuid.uuid4().hex)
    directory.mkdir(parents=True, exist_ok=False)
    save_json(directory / 'operation.json', {'mode': mode, 'started_at': utc_now(),
              'history_decoded': False, 'database_written': False})
    try:
        status = await asyncio.wait_for(connected_operation(mode, root, profile, security, directory), 1800)
        result = {'status': status, 'details_saved_on_nas': True}
        save_json(directory / 'result.json', result)
        return result
    except BaseException as error:
        save_json(directory / 'failure.json', {'failed_at': utc_now(), 'error_type': type(error).__name__,
                  'error': str(error), 'partial_sources_retained': True, 'automatic_rollback': False})
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    for name in ('plan', 'archive', 'disable', 'check'): modes.add_argument('--' + name, action='store_true')
    args = parser.parse_args(argv)
    mode = next((name for name in ('archive', 'disable', 'check') if getattr(args, name)), 'plan')
    try:
        print(json.dumps(asyncio.run(run(mode))))
        return 0
    except BaseException:
        print(json.dumps({'status': 'stock_failed', 'details_saved_on_nas': False}))
        return 1


if __name__ == '__main__': raise SystemExit(main())
