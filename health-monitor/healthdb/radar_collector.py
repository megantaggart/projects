"""NAS-only ESPHome model capture and compact receipt-minute summaries.

Raw API model fields are retained before interpretation. They are not UART or
protobuf wire bytes. A caller holds the lifetime NAS lock and supplies the
deployment lease's synchronous assert_owner; this module never takes over a
lease, removes a stale database lock, flashes, or changes device settings.
"""
from __future__ import annotations

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import hashlib
from itertools import islice
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import time
from uuid import uuid4

from . import radar_esphome, store
from .storage import data_root, require_nas_path

SCHEMA = 'mr60bha2-esphome-collector-v1'
SUMMARY_VERSION = 'mr60bha2-api-last-receipt-minute-v1'
MAX_RAW_BYTES = 4 * 1048576
MAX_EVENT_BYTES = 65536
MAX_SHARD_BYTES = 64 * 1048576
ROLES = {
    'heart_rate': 'radar_heart_rate_estimate',
    'breathing_rate': 'radar_breathing_rate_estimate',
    'distance': 'radar_target_distance_estimate',
    'target_count': 'radar_target_count_estimate',
    'presence': 'radar_target_presence_report',
}
BASE_FLAGS = ['contactless_radar_estimate', 'not_clinically_validated',
              'sensor_measurement_time_unknown', 'target_association_unverified',
              'confidence_unknown', 'sample_freshness_unverified', 'last_report_per_receipt_minute']


def assert_owned(fence):
    result = fence()
    if result is not None and result is not True:
        raise RuntimeError('Collector ownership fence denied')


def encoded(value):
    return (json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':')) + '\n').encode()


def read_bounded(path, limit):
    with require_nas_path(path).open('rb') as source: raw = source.read(limit + 1)
    if len(raw) > limit: raise ValueError('Collector evidence exceeded its read bound')
    return raw


def profile_gates(profile):
    if not isinstance(profile, dict): return {'profile_shape': False}
    identity = dict(profile)
    mode = profile.get('connection_mode')
    if mode == 'plaintext-lan-capture':
        identity.update(connection_mode='plaintext-identification-only',
                        plaintext_metadata_allowed=profile.get('plaintext_capture_allowed') is True)
    gates = radar_esphome.profile_gates(identity)
    bindings = profile.get('entity_bindings')
    valid = isinstance(bindings, list) and 1 <= len(bindings) <= len(ROLES)
    keys, roles = set(), set()
    for item in bindings if valid else ():
        if not isinstance(item, dict): valid = False; break
        key, role = item.get('key'), item.get('role')
        kind = 'binary_sensor' if role == 'presence' else 'sensor'
        if (type(key) is not int or not 0 <= key <= 0xFFFFFFFF or key in keys
                or not isinstance(role, str) or role not in ROLES or role in roles or item.get('kind') != kind
                or not isinstance(item.get('object_id'), str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', item['object_id'])):
            valid = False; break
        keys.add(key); roles.add(role)
    gates.update(collector_schema=profile.get('collector_schema') == SCHEMA,
                 capture_permission=profile.get('health_capture_allowed') is True,
                 explicit_capture_mode=mode == 'encrypted' or
                    (mode == 'plaintext-lan-capture' and profile.get('plaintext_capture_allowed') is True),
                 explicit_entity_bindings=valid)
    return gates


def model_record(model):
    return {'model_type': type(model).__name__, 'fields': radar_esphome.metadata_value(model)}


def bind_entities(records, bindings):
    if len(records) > 128: raise ValueError('Entity metadata exceeded collector bound')
    result = {}
    for binding in bindings:
        expected = 'BinarySensorInfo' if binding['kind'] == 'binary_sensor' else 'SensorInfo'
        candidates = [item for item in records if item['model_type'] == expected
                      and item['fields'].get('key') == binding['key']]
        if len(candidates) != 1 or candidates[0]['fields'].get('object_id') != binding['object_id']:
            raise ValueError('Returned entity differs from its explicit binding')
        fields = candidates[0]['fields']
        unit = fields.get('unit_of_measurement')
        if unit is not None and (not isinstance(unit, str) or len(unit) > 128):
            raise ValueError('Reported entity unit is invalid')
        result[binding['key']] = {**binding, 'unit': unit, 'metadata': candidates[0]}
    return result


def relative_path(device_dir, relative):
    if not isinstance(relative, str): raise ValueError('Relative capture path required')
    path = PurePosixPath(relative)
    if path.is_absolute() or '..' in path.parts or not path.parts or '\\' in relative or ':' in relative:
        raise ValueError('Capture reference escaped its device directory')
    result = require_nas_path(device_dir / Path(*path.parts))
    if not result.is_relative_to(device_dir): raise ValueError('Capture reference redirected outside its device directory')
    return result


def save_new(path, payload, fence):
    assert_owned(fence); path = require_nas_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as output:
        output.write(payload); output.flush(); os.fsync(output.fileno())
    assert_owned(fence)
    if require_nas_path(path).read_bytes() != payload: raise OSError('NAS capture readback differs')


def receipt_minute(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None or stamp.utcoffset().total_seconds() != 0:
        raise ValueError('Host receipt timestamp must have an explicit UTC offset')
    return stamp.replace(second=0, microsecond=0).isoformat()


class BoundedInbox:
    def __init__(self, *, max_events=512, max_bytes=2 * 1048576):
        if not 1 <= max_events <= 4096 or not 1024 <= max_bytes <= 8 * 1048576:
            raise ValueError('Inbox bounds are invalid')
        self.items, self.byte_count = deque(), 0
        self.max_events, self.max_bytes = max_events, max_bytes

    def put(self, event):
        raw = encoded(event)
        if len(raw) > MAX_EVENT_BYTES or len(self.items) >= self.max_events or self.byte_count + len(raw) > self.max_bytes:
            raise OverflowError('Collector inbox overflow; connection must stop')
        self.items.append((event, raw)); self.byte_count += len(raw)

    def drain(self, limit=64):
        result = []
        while self.items and len(result) < limit:
            event, raw = self.items.popleft(); self.byte_count -= len(raw); result.append((event, raw))
        return result


class MinuteJournal:
    """Append/fsync first, seal closed files, retain partial originals on failure."""
    def __init__(self, device_dir, metadata, fence, *, session_id=None):
        self.device_dir = require_nas_path(device_dir)
        self.fence, self.metadata = fence, metadata
        self.session = session_id or uuid4().hex
        if not re.fullmatch(r'[a-f0-9]{32}', self.session): raise ValueError('Generic session UUID required')
        self.metadata_ref = f'metadata/{self.session}.json'
        metadata_raw = encoded(metadata)
        if len(metadata_raw) > 1048576: raise ValueError('Metadata exceeded collector bound')
        save_new(relative_path(self.device_dir, self.metadata_ref), metadata_raw, fence)
        self.metadata_sha = hashlib.sha256(metadata_raw).hexdigest()
        self.handle = None; self.minute = None; self.counter = 0
        self.count = 0; self.length = 0; self.digest = None; self.marker = None

    def _start(self, minute):
        assert_owned(self.fence); self.counter += 1; self.minute = minute
        stem = f'{self.session}-{self.counter:08d}'
        self.final_ref = f'raw/{self.session}/{stem}.jsonl'
        self.partial_ref = self.final_ref + '.partial'
        self.marker = relative_path(self.device_dir, f'pending/{stem}.json')
        save_new(self.marker, encoded({'schema': SCHEMA, 'raw': self.final_ref,
                                      'partial': self.partial_ref}), self.fence)
        self.partial = relative_path(self.device_dir, self.partial_ref)
        self.partial.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.partial.open('xb')
        self.count, self.length, self.digest = 0, 0, hashlib.sha256()
        self._append(encoded({'kind': 'minute', 'schema': SCHEMA, 'session_id': self.session,
                              'receipt_window_start_utc': minute, 'metadata_ref': self.metadata_ref,
                              'metadata_sha256': self.metadata_sha}))

    def _append(self, raw):
        if self.length + len(raw) > MAX_RAW_BYTES: raise ValueError('Raw minute exceeded bounded size')
        self.handle.write(raw); self.length += len(raw); self.digest.update(raw)

    def append_batch(self, batch):
        sealed = []
        for event, raw in batch:
            minute = receipt_minute(event['received_at'])
            if self.handle is not None and minute != self.minute: sealed.append(self.seal())
            if self.handle is None: self._start(minute)
            assert_owned(self.fence); self._append(raw); self.count += 1
        if batch and self.handle is not None:
            assert_owned(self.fence); require_nas_path(self.partial)
            self.handle.flush(); os.fsync(self.handle.fileno()); assert_owned(self.fence)
        return sealed

    def seal(self):
        if self.handle is None: return None
        assert_owned(self.fence)
        trailer = encoded({'kind': 'end', 'records': self.count, 'body_sha256': self.digest.hexdigest(),
                           'recovered_after_interruption': False})
        self.handle.write(trailer); self.handle.flush(); os.fsync(self.handle.fileno())
        self.handle.close(); self.handle = None
        assert_owned(self.fence); final = relative_path(self.device_dir, self.final_ref)
        if final.exists(): raise FileExistsError('Immutable raw minute already exists')
        os.rename(require_nas_path(self.partial), final); assert_owned(self.fence)
        return self.marker

    def close_partial(self):
        if self.handle is not None:
            self.handle.close(); self.handle = None

    def seal_elapsed(self, received_at):
        if self.handle is not None and receipt_minute(received_at) != self.minute:
            return self.seal()
        return None


def read_raw(device_dir, marker):
    marker_data = json.loads(read_bounded(marker, 32768))
    if marker_data.get('schema') != SCHEMA: raise ValueError('Unknown raw intent schema')
    raw_path = relative_path(device_dir, marker_data['raw'])
    with raw_path.open('rb') as source: raw = source.read(MAX_RAW_BYTES + 1)
    if len(raw) > MAX_RAW_BYTES: raise ValueError('Raw minute exceeded read bound')
    lines = raw.splitlines(keepends=True)
    if not lines or any(not line.endswith(b'\n') for line in lines): raise ValueError('Raw minute is incomplete')
    records = [json.loads(line) for line in lines]
    header, end = records[0], records[-1]
    if (header.get('kind') != 'minute' or header.get('schema') != SCHEMA or end.get('kind') != 'end'
            or end.get('records') != len(records) - 2
            or end.get('body_sha256') != hashlib.sha256(b''.join(lines[:-1])).hexdigest()):
        raise ValueError('Raw minute durability/checksum structure differs')
    metadata_raw = read_bounded(relative_path(device_dir, header['metadata_ref']), 1048576)
    if hashlib.sha256(metadata_raw).hexdigest() != header['metadata_sha256']:
        raise ValueError('Raw metadata reference differs')
    return marker_data, raw, header, records[1:-1], end, json.loads(metadata_raw)


def summarize_minute(device_dir, marker):
    intent, raw, header, events, end, metadata = read_raw(device_dir, marker)
    bindings = {int(key): value for key, value in metadata['bindings'].items()}
    digest = hashlib.sha256(raw).hexdigest()
    reference = {'path': intent['raw'], 'sha256': digest, 'byte_start': 0, 'byte_end': len(raw),
                 'metadata_ref': header['metadata_ref'], 'metadata_sha256': header['metadata_sha256']}
    groups, issues = {}, []
    if end.get('recovered_after_interruption'):
        issues.append({'kind': 'interrupted_capture_recovered', 'unparsed_tail_bytes': end.get('unparsed_tail_bytes', 0)})
    for event in events:
        if event.get('kind') != 'state': continue
        key = event.get('fields', {}).get('key')
        if type(key) is not int or key not in bindings: continue
        expected = 'BinarySensorState' if bindings[key]['kind'] == 'binary_sensor' else 'SensorState'
        if event.get('model_type') != expected:
            issues.append({'kind': 'bound_entity_state_type_mismatch', 'sequence': event.get('sequence')}); continue
        groups.setdefault(key, []).append(event)
    observations = []
    for key, reports in groups.items():
        binding, last = bindings[key], reports[-1]
        fields = last['fields']; value = fields.get('state'); missing = fields.get('missing_state') is True or value is None
        flags = list(BASE_FLAGS)
        if metadata['connection_mode'] == 'plaintext-lan-capture': flags.append('transport_unauthenticated')
        if end.get('recovered_after_interruption'): flags.append('recovered_after_interruption')
        if missing: text, value_type = 'missing', 'text'; flags.append('missing_state')
        elif isinstance(value, dict) and 'nonfinite_float' in value:
            text, value_type = value['nonfinite_float'], 'text'; flags.append('nonfinite_state')
        elif type(value) is bool and binding['kind'] == 'binary_sensor':
            text, value_type = str(value).lower(), 'category'
        elif type(value) in (int, float) and math.isfinite(value):
            text, value_type = repr(value), 'numeric'
            if value == 0: flags.append('zero_reported')
            if binding['role'] in ('heart_rate', 'breathing_rate') and value <= 0:
                flags.append('rate_unavailable_or_invalid')
        else: text, value_type = json.dumps(value, sort_keys=True), 'text'; flags.append('unexpected_state_type')
        finite = [Decimal(repr(report['fields']['state'])) for report in reports
                  if report['fields'].get('missing_state') is not True
                  and type(report['fields'].get('state')) in (int, float)
                  and math.isfinite(report['fields']['state'])]
        with localcontext() as decimal_context:
            decimal_context.prec = 40
            statistics = {'count': len(finite), 'min': str(min(finite)) if finite else None,
                          'max': str(max(finite)) if finite else None,
                          'mean': str(sum(finite) / len(finite)) if finite else None}
        initials = sum(report.get('initial_state') is True for report in reports)
        if initials: flags.append('contains_initial_or_reconnect_state')
        if last.get('initial_state') is True: flags.append('last_report_is_initial_or_reconnect_state')
        observations.append({'record_id': f'{SUMMARY_VERSION}:{digest}:{key}',
            'source_kind': 'contactless_radar_estimate', 'metric': ROLES[binding['role']],
            'value': text, 'value_type': value_type, 'unit': binding['unit'], 'measured_at': None,
            'measurement_method': SUMMARY_VERSION, 'value_origin': 'estimated',
            'device': metadata['device_info'], 'flags': flags,
            'context': {'raw': reference, 'summary_method': 'last_api_report_in_host_receipt_minute',
                        'receipt_window_start_utc': header['receipt_window_start_utc'],
                        'first_received_at': reports[0]['received_at'], 'last_received_at': last['received_at'],
                        'first_sequence': reports[0]['sequence'], 'last_sequence': last['sequence'],
                        'api_report_count': len(reports), 'initial_report_count': initials,
                        'missing_report_count': sum(report['fields'].get('missing_state') is True
                                                    or report['fields'].get('state') is None for report in reports),
                        'zero_report_count': sum(report['fields'].get('missing_state') is not True
                                                and type(report['fields'].get('state')) in (int, float)
                                                and report['fields']['state'] == 0 for report in reports),
                        'nonfinite_report_count': sum(isinstance(report['fields'].get('state'), dict)
                                                     and 'nonfinite_float' in report['fields']['state'] for report in reports),
                        'confidence': None,
                        'finite_api_report_statistics': statistics, 'entity_metadata': binding['metadata']}})
    parsed = {'observations': observations, 'issues': issues,
              'metadata': {'schema': SUMMARY_VERSION, 'raw': reference,
                           'time_semantics': 'host_receipt_window_only', 'sensor_time_known': False,
                           'raw_references_relative_to': 'device_dir'},
              'provenance': {'acquisition_method': 'automatic_device', 'source_system': 'MR60BHA2 ESPHome API',
                             'collection_id': header['session_id'], 'capture_era': 'current', 'review_state': 'unreviewed'}}
    manifest = encoded({'schema': SUMMARY_VERSION, 'raw': reference, 'observations': observations,
                        'issues': issues, 'receipt_window_start_utc': header['receipt_window_start_utc']})
    day = datetime.fromisoformat(header['receipt_window_start_utc']).date().isoformat()
    return day, digest, manifest, parsed


class DayShardWriter:
    """One bounded daily RAM database; stale lock recovery is caller-injected."""
    def __init__(self, device_dir, fence, *, before_open=None, writer_factory=None):
        self.device_dir, self.fence = require_nas_path(device_dir), fence
        self.before_open = before_open
        self.writer_factory = writer_factory or (lambda path: store.connect(
            path, before_publish=lambda: assert_owned(fence)))
        self.connection = None; self.day = None; self.gaps = 0; self.minute_imports = 0

    def import_minute(self, marker):
        assert_owned(self.fence)
        day, digest, manifest, parsed = summarize_minute(self.device_dir, marker)
        manifest_path = relative_path(self.device_dir, f'manifests/{digest}.json')
        if manifest_path.exists():
            if manifest_path.read_bytes() != manifest: raise ValueError('Immutable summary manifest differs')
        else: save_new(manifest_path, manifest, self.fence)
        if self.day != day:
            self.close(); path = relative_path(self.device_dir, f'daily/{day}.sqlite3')
            if path.exists() and path.stat().st_size > MAX_SHARD_BYTES:
                raise ValueError('Daily shard exceeded its bounded-memory size; raw data retained')
            assert_owned(self.fence)
            if self.before_open is not None: self.before_open(path)
            self.connection = self.writer_factory(path); self.day = day
        assert_owned(self.fence)
        result = store.import_parsed(self.connection, manifest_path, manifest,
                    'mr60bha2-esphome', SUMMARY_VERSION, parsed)
        assert_owned(self.fence)
        receipt = relative_path(self.device_dir, f'receipts/{digest}.json')
        payload = encoded({'schema': SUMMARY_VERSION, 'raw_sha256': digest, 'daily_shard': f'daily/{day}.sqlite3',
                           'import_committed': True})
        if receipt.exists():
            if receipt.read_bytes() != payload: raise ValueError('Import receipt differs')
        else: save_new(receipt, payload, self.fence)
        assert_owned(self.fence); require_nas_path(marker).unlink()
        self.minute_imports += 1
        return result

    def replay_pending(self, limit=128):
        pending = relative_path(self.device_dir, 'pending'); pending.mkdir(parents=True, exist_ok=True)
        count = 0
        for marker in islice(pending.glob('*.json'), limit):
            assert_owned(self.fence)
            intent = json.loads(read_bounded(marker, 32768))
            final = relative_path(self.device_dir, intent['raw'])
            if not final.exists():
                try: self._recover_partial(intent)
                except (ValueError, FileNotFoundError):
                    gap = relative_path(self.device_dir, f'gaps/{marker.stem}.json')
                    payload = encoded({'kind': 'raw_recovery_needs_review', 'raw_intent': intent,
                                       'source_preserved': True, 'no_observations_imported': True})
                    if not gap.exists(): save_new(gap, payload, self.fence)
                    assert_owned(self.fence); require_nas_path(marker).unlink(); self.gaps += 1; count += 1
                    continue
            self.import_minute(marker); count += 1
        return count

    def _recover_partial(self, intent):
        # Caller has acquired the lifetime NAS flock before invoking replay.
        # Preserve the entire original; only copy its complete JSONL prefix.
        partial = relative_path(self.device_dir, intent['partial'])
        with partial.open('rb') as source: original = source.read(MAX_RAW_BYTES + 1)
        if len(original) > MAX_RAW_BYTES: raise ValueError('Interrupted raw file exceeded bound')
        prefix = original[:original.rfind(b'\n') + 1]
        lines = prefix.splitlines(keepends=True)
        if not lines: raise ValueError('Interrupted raw header is incomplete; original retained')
        records = [json.loads(line) for line in lines]
        if records[0].get('kind') != 'minute': raise ValueError('Interrupted raw header is invalid')
        if records[-1].get('kind') != 'end':
            prefix += encoded({'kind': 'end', 'records': len(records) - 1,
                               'body_sha256': hashlib.sha256(prefix).hexdigest(),
                               'recovered_after_interruption': True,
                               'original_partial': intent['partial'],
                               'original_partial_sha256': hashlib.sha256(original).hexdigest(),
                               'unparsed_tail_bytes': len(original) - sum(map(len, lines))})
        save_new(relative_path(self.device_dir, intent['raw']), prefix, self.fence)

    def close(self):
        if self.connection is not None:
            self.connection.close(); self.connection = None; self.day = None


async def capture_connection(profile, *, device_dir=None, assert_owner, stop_event,
                             before_open_shard=None, writer_factory=None, client_factory=None,
                             runtime_check=radar_esphome.protect_runtime, flush_seconds=1.0, progress=None):
    """One connection; caller owns reconnect/backoff, lifetime flock and lease.

    No sensor calls occur until explicit capture gates/runtime/NAS readiness pass.
    NAS blocking work uses one thread, preserving SQLite affinity and allowing the
    event loop to renew its lease. Errors propagate without printing private data.
    """
    runtime_check()
    if not all(profile_gates(profile).values()): raise ValueError('Collector profile gates are incomplete')
    if not 0.05 <= flush_seconds <= 1: raise ValueError('Raw flush interval must be bounded')
    assert_owned(assert_owner)
    if stop_event.is_set():
        return {'status': 'capture_stopped', 'raw_states_received': 0, 'durable_reports': 0,
                'minute_imports': 0, 'capture_gaps': 0}
    directory = require_nas_path(device_dir or data_root() / 'devices/mr60bha2')
    directory.mkdir(parents=True, exist_ok=True)
    session = uuid4().hex
    save_new(relative_path(directory, f'starts/{session}.json'),
             encoded({'schema': SCHEMA, 'session_id': session, 'states_subscribed': False}), assert_owner)
    if client_factory is None:
        from aioesphomeapi import APIClient
        client_factory = APIClient
    client = client_factory(profile['host'], profile['port'], noise_psk=profile['api_noise_psk'] or None,
                 expected_name=profile['expected_name'], expected_mac=profile['expected_mac'],
                 provide_time=False, outgoing_connection_target=False, client_info='health-monitor-radar-collector')
    inbox = BoundedInbox(); disconnected = asyncio.Event(); failure = None; dropped = 0
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='nas-radar')
    loop = asyncio.get_running_loop(); journal = shards = None
    durable_reports = 0
    def report(state):
        if progress is not None:
            progress(state=state, durable_reports=durable_reports,
                     minute_imports=shards.minute_imports if shards is not None else 0,
                     capture_gaps=shards.gaps if shards is not None else 0)
    async def io(function, *arguments): return await loop.run_in_executor(pool, function, *arguments)
    async def on_stop(_expected): disconnected.set()
    seen, sequence = set(), 0
    accepted = {(binding['key'], 'BinarySensorState' if binding['kind'] == 'binary_sensor' else 'SensorState')
                for binding in profile['entity_bindings']}
    def on_state(state):
        nonlocal sequence, failure, dropped
        if failure is not None: dropped += 1; return
        if (getattr(state, 'key', None), type(state).__name__) not in accepted: return
        try:
            assert_owned(assert_owner); sequence += 1
            record = model_record(state); key = record['fields'].get('key')
            initial = (record['model_type'], key) not in seen
            seen.add((record['model_type'], key))
            inbox.put({'kind': 'state', **record, 'sequence': sequence, 'initial_state': initial,
                       'received_at': datetime.now(timezone.utc).isoformat(timespec='microseconds'),
                       'monotonic_ns': time.monotonic_ns()})
        except BaseException as error:
            failure = error; dropped += 1; client.force_disconnect(); disconnected.set()
    try:
        async with asyncio.timeout(profile['timeout_seconds']):
            await client.connect(on_stop=on_stop, login=True, log_errors=False)
            info = radar_esphome.metadata_value(await client.device_info())
            radar_esphome.validate_device_identity(info, profile)
            entities, _services = await client.list_entities_services()
        records = [model_record(entity) for entity in entities]
        bindings = bind_entities(records, profile['entity_bindings'])
        metadata = {'schema': SCHEMA, 'device_info': info, 'entities': records,
                    'bindings': bindings, 'connection_mode': profile['connection_mode'],
                    'peer_authenticated_by_psk': profile['connection_mode'] == 'encrypted',
                    'source_representation': 'aioesphomeapi_model_fields', 'wire_bytes_available': False}
        journal = await io(lambda: MinuteJournal(directory, metadata, assert_owner, session_id=session))
        shards = await io(lambda: DayShardWriter(directory, assert_owner, before_open=before_open_shard,
                                                writer_factory=writer_factory))
        while True:
            recovered = await io(shards.replay_pending, 16); report('recovering')
            if recovered < 16: break
        assert_owned(assert_owner); client.subscribe_states(on_state)
        report('connected')
        while not stop_event.is_set() and not disconnected.is_set() and failure is None:
            await asyncio.sleep(flush_seconds); assert_owned(assert_owner)
            batch = inbox.drain()
            sealed = await io(journal.append_batch, batch)
            durable_reports += len(batch); report('connected')
            for marker in sealed:
                await io(shards.import_minute, marker); report('connected')
            if not inbox.items:
                marker = await io(journal.seal_elapsed, datetime.now(timezone.utc).isoformat())
                if marker is not None:
                    await io(shards.import_minute, marker); report('connected')
        client.force_disconnect()
        while inbox.items:
            batch = inbox.drain(); sealed = await io(journal.append_batch, batch)
            durable_reports += len(batch); report('stopping')
            for marker in sealed:
                await io(shards.import_minute, marker); report('stopping')
        marker = await io(journal.seal)
        if marker is not None:
            await io(shards.import_minute, marker); report('stopping')
        if failure is not None:
            await io(save_new, relative_path(directory, f'gaps/{session}-inbox.json'),
                     encoded({'kind': 'callback_capture_stopped', 'unpreserved_report_count_at_least': dropped,
                              'error_type': type(failure).__name__}), assert_owner)
            raise failure
        if disconnected.is_set() and not stop_event.is_set(): raise ConnectionError('Radar API connection stopped')
        report('stopped')
        return {'status': 'capture_stopped', 'raw_states_received': sequence,
                'durable_reports': durable_reports, 'minute_imports': shards.minute_imports,
                'capture_gaps': shards.gaps}
    finally:
        client.force_disconnect()
        if journal is not None: await io(journal.close_partial)
        if shards is not None: await io(shards.close)
        pool.shutdown(wait=True, cancel_futures=True)
