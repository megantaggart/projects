"""Two immutable NAS originals for an explicitly authorized controller flash read.

This module has no device interface. It validates contiguous, bounded byte chunks,
durable NAS readbacks and two independent complete originals. Real bytes/digests
never leave the NAS writer's protected runtime through its public result.
"""
from __future__ import annotations

from contextlib import suppress
from datetime import datetime, timezone
import hashlib
import base64
from functools import wraps
import json
import os
from pathlib import Path
import re
import time
import uuid

from .storage import require_nas_path

CHUNK_BYTES = 65536
MAX_FLASH_BYTES = 16 * 1048576
PUBLIC_FLASH_BYTES = 4 * 1048576
PINNED_STUB_SHA256 = '12f5f0d9aef5bfaafb67f1ddac4fa0263e8a9023e0c8bff181d2167976ce2cf6'
STUB_SOURCE = 'https://github.com/espressif/esptool/blob/v5.7.0/esptool/targets/stub_flasher/2/esp32c6.json'


def initial_operation_evidence(read_method):
    """Keep the requested method distinct from the reader's initial state."""
    if read_method not in {'rom', 'ram-stub'}:
        raise ValueError('Unreviewed controller read method')
    return {'operation': 'two_original_flash_reads', 'read_method': read_method,
            'reader_status_at_start': {'stub_upload_attempted': False,
                                       'stub_uploaded': False,
                                       'stub_running_verified': False}}


def stub_artifact_details(raw):
    """Only the reviewed public C6 v2 artifact; no caller-supplied hash pin."""
    if (not isinstance(raw, bytes) or not 1 <= len(raw) <= 65536
            or hashlib.sha256(raw).hexdigest() != PINNED_STUB_SHA256):
        raise ValueError('Packaged C6 RAM-stub artifact differs from its reviewed pin')
    value = json.loads(raw)
    if not isinstance(value, dict): raise ValueError('RAM-stub artifact is not an object')
    text = base64.b64decode(value['text'], validate=True)
    data = base64.b64decode(value['data'], validate=True) if value.get('data') else b''
    for name in ('entry', 'text_start', 'data_start'):
        integer(value.get(name), high=0xFFFFFFFF)
    if value.get('bss_start') is not None: integer(value['bss_start'], high=0xFFFFFFFF)
    return {'package': 'esptool', 'package_version': '5.7.0', 'upstream_stub_release': 'esp-flasher-stub v2.0.0',
            'artifact_relative_path': '2/esp32c6.json', 'source_url': STUB_SOURCE,
            'artifact_sha256': hashlib.sha256(raw).hexdigest(),
            'text_sha256': hashlib.sha256(text).hexdigest(), 'data_sha256': hashlib.sha256(data).hexdigest(),
            'text_length': len(text), 'data_length': len(data), 'plugins_uploaded': False}


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def integer(value, low=0, high=MAX_FLASH_BYTES):
    if type(value) is not int or not low <= value <= high:
        raise ValueError('Backup integer exceeds exact bounds')
    return value


def security_allows_rom_backup(security):
    """C6 encryption uses parity of SET BITS in its three-bit counter."""
    if not isinstance(security, dict) or not isinstance(security.get('parsed_flags'), dict):
        raise ValueError('Known ROM security metadata is required')
    flags = security['parsed_flags']
    if any(type(flags.get(key)) is not bool for key in ('SECURE_BOOT_EN', 'SECURE_DOWNLOAD_ENABLE')):
        raise ValueError('Explicit ROM security flags are required')
    count = integer(security.get('flash_crypt_cnt'), high=7)
    if flags['SECURE_BOOT_EN'] or flags['SECURE_DOWNLOAD_ENABLE'] or count.bit_count() % 2:
        raise ValueError('Secure boot, encrypted flash or restricted download requires separate review')
    return True


def matching_live_metadata(actual, expected):
    if (not isinstance(actual, dict) or not isinstance(expected, dict)
            or actual.get('chip_name') != 'ESP32-C6' or expected.get('chip_name') != 'ESP32-C6'
            or actual.get('factory_base_mac') != expected.get('factory_base_mac')
            or not isinstance(actual.get('factory_base_mac'), str)
            or not re.fullmatch(r'[0-9a-f]{12}', actual['factory_base_mac'])
            or actual.get('flash_size_label') != expected.get('flash_size_label')
            or actual.get('flash_size_bytes') != expected.get('flash_size_bytes')
            or type(actual.get('flash_size_bytes')) is not int
            or actual['flash_size_bytes'] != PUBLIC_FLASH_BYTES):
        raise ValueError('Exact saved identity and published controller size must match')
    security_allows_rom_backup(expected.get('security'))
    security_allows_rom_backup(actual.get('security'))
    if (actual['security']['flash_crypt_cnt'] != expected['security']['flash_crypt_cnt']
            or actual['security']['parsed_flags'] != expected['security']['parsed_flags']):
        raise ValueError('ROM security state differs from the reviewed probe')
    return True


def fail_closed(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except BaseException as error:
            self.fail(error)
            self.close()
            raise
    return call


class OriginalWriter:
    """One NAS session; failed/partial originals are kept and never resumed."""
    def __init__(self, directory, expected_size, read_method='rom'):
        self.directory = require_nas_path(Path(directory))
        self.directory.mkdir(parents=True, exist_ok=True)
        if any(require_nas_path(self.directory / name).exists()
               for name in ('images.json', 'pass-1.flash.bin', 'pass-2.flash.bin')):
            raise FileExistsError('An existing original-backup session cannot be reused')
        self.expected_size = integer(expected_size, low=1)
        if read_method not in {'rom', 'ram-stub'}: raise ValueError('Unreviewed controller read method')
        self.active = None
        self.handle = None
        self.digest = None
        self.received = 0
        self.failed = False
        self.pass_started = None
        self.receipt = {'kind': 'original_controller_flash_backup', 'started_at': utc_now(),
                        'expected_size': expected_size, 'chunk_limit': CHUNK_BYTES, 'passes': [],
                        'two_passes_match': False, 'backup_verified': False,
                        'originals_never_overwritten': True, 'flash_written': False,
                        'read_method': read_method, 'stub_upload_attempted': False,
                        'stub_uploaded': False, 'stub_running_verified': False}
        self.save()

    @fail_closed
    def preserve_stub_artifact(self, raw):
        if self.failed or self.receipt['read_method'] != 'ram-stub' or self.receipt['passes']:
            raise ValueError('RAM-stub provenance is outside this operation scope')
        details = stub_artifact_details(raw)
        path = require_nas_path(self.directory / 'public-c6-ram-stub.json')
        with path.open('xb') as output:
            output.write(raw); output.flush(); os.fsync(output.fileno())
        if require_nas_path(path).read_bytes() != raw: raise OSError('RAM-stub provenance readback differs')
        self.receipt['stub_provenance'] = details
        self.save()
        return details

    @fail_closed
    def record_stub_status(self, attempted, uploaded, verified):
        if (self.failed or self.receipt['read_method'] != 'ram-stub' or self.receipt['passes']
                or 'stub_provenance' not in self.receipt
                or any(type(value) is not bool for value in (attempted, uploaded, verified))
                or uploaded and not attempted or verified and not uploaded):
            raise ValueError('RAM-stub status lacks its reviewed provenance or sequence')
        update = {'stub_upload_attempted': attempted, 'stub_uploaded': uploaded, 'stub_running_verified': verified}
        if any(self.receipt[key] is True and value is not True for key, value in update.items()):
            raise ValueError('RAM-stub proof cannot move backwards')
        self.receipt.update(update)
        self.save()

    def save(self):
        path = require_nas_path(self.directory / 'images.json')
        raw = json.dumps(self.receipt, ensure_ascii=True, allow_nan=False, indent=2).encode()
        pending = require_nas_path(path.with_name('images-' + uuid.uuid4().hex + '.pending'))
        try:
            with pending.open('xb') as output:
                output.write(raw); output.flush(); os.fsync(output.fileno())
            require_nas_path(path)
            os.replace(pending, path)
            if require_nas_path(path).read_bytes() != raw:
                raise OSError('NAS image receipt readback differs')
        finally:
            with suppress(Exception): pending.unlink(missing_ok=True)

    def row(self):
        return self.receipt['passes'][self.active - 1]

    @fail_closed
    def begin(self, number, length):
        integer(number, low=1, high=2)
        if self.failed or self.active is not None or number != len(self.receipt['passes']) + 1:
            raise ValueError('Backup pass is out of order or session has failed')
        if self.receipt['read_method'] == 'ram-stub' and self.receipt['stub_running_verified'] is not True:
            raise ValueError('RAM-stub identity must be proved before an image pass')
        if integer(length, low=1) != self.expected_size:
            raise ValueError('Backup length differs from the verified flash size')
        if number == 2 and self.receipt['passes'][0].get('complete') is not True:
            raise ValueError('First original is not durably complete')
        path = require_nas_path(self.directory / ('pass-' + str(number) + '.flash.bin'))
        self.handle = path.open('xb')
        self.active, self.received, self.digest = number, 0, hashlib.sha256()
        self.pass_started = time.monotonic()
        self.receipt['passes'].append({'number': number, 'source': str(path), 'received': 0,
            'complete': False, 'started_at': utc_now()})
        self.save()
        return {'saved': True, 'pass': number, 'next_offset': 0}

    @fail_closed
    def append(self, number, offset, raw):
        integer(number, low=1, high=2); integer(offset)
        if self.failed or self.active != number or self.handle is None:
            raise ValueError('Backup chunk has no active owned pass')
        if (offset != self.received or not isinstance(raw, bytes) or not 0 < len(raw) <= CHUNK_BYTES
                or offset + len(raw) > self.expected_size):
            raise ValueError('Backup chunk is noncontiguous or exceeds bounds')
        path = require_nas_path(self.directory / ('pass-' + str(number) + '.flash.bin'))
        written = self.handle.write(raw)
        self.handle.flush(); os.fsync(self.handle.fileno())
        if written != len(raw): raise OSError('NAS original write is incomplete')
        with require_nas_path(path).open('rb') as source:
            source.seek(offset)
            readback = source.read(len(raw))
        if readback != raw:
            raise OSError('NAS original chunk readback differs')
        self.digest.update(raw); self.received += len(raw)
        self.row()['received'] = self.received
        self.row()['last_durable_chunk_at'] = utc_now()
        elapsed = max(0.001, time.monotonic() - self.pass_started)
        rate = self.received / elapsed
        self.row().update(elapsed_seconds=elapsed, observed_bytes_per_second=rate,
            estimated_capture_remaining_seconds=((2 - number) * self.expected_size
                + self.expected_size - self.received) / rate)
        self.save()
        return {'saved': True, 'pass': number, 'next_offset': self.received}

    @fail_closed
    def finish(self, number, expected_digest):
        integer(number, low=1, high=2)
        if (self.failed or self.active != number or self.handle is None or self.received != self.expected_size
                or not isinstance(expected_digest, str) or not re.fullmatch(r'[0-9a-f]{64}', expected_digest)):
            raise ValueError('Original is incomplete or its expected digest is invalid')
        self.handle.flush(); os.fsync(self.handle.fileno()); self.handle.close(); self.handle = None
        path = require_nas_path(self.directory / ('pass-' + str(number) + '.flash.bin'))
        digest, size = hashlib.sha256(), 0
        with path.open('rb') as source:
            while raw := source.read(CHUNK_BYTES):
                size += len(raw)
                if size > self.expected_size: raise ValueError('NAS original grew beyond its bounds')
                digest.update(raw)
        checksum = digest.hexdigest()
        if size != self.expected_size or checksum != expected_digest or checksum != self.digest.hexdigest():
            raise OSError('Complete NAS original length or digest differs')
        self.row().update(complete=True, length=size, sha256=checksum, readback_verified=True, finished_at=utc_now())
        self.active = None
        matched = False
        if number == 2:
            one, two = self.receipt['passes']
            matched = one['length'] == two['length'] and one['sha256'] == two['sha256']
            if matched:
                with require_nas_path(self.directory / 'pass-1.flash.bin').open('rb') as first, \
                        require_nas_path(self.directory / 'pass-2.flash.bin').open('rb') as second:
                    while True:
                        left, right = first.read(CHUNK_BYTES), second.read(CHUNK_BYTES)
                        if left != right: matched = False; break
                        if not left: break
            self.receipt.update(two_passes_match=matched, backup_verified=matched, finished_at=utc_now(),
                source_consistency='two independent full controller flash reads agree' if matched else 'different originals retained; review required')
        self.save()
        return {'saved': True, 'pass': number, 'pass_complete': True, 'two_passes_match': matched}

    def fail(self, error):
        self.failed = True
        self.receipt.update(backup_verified=False, failed_at=utc_now(), error_type=type(error).__name__,
                            error=str(error), partial_originals_retained=True)
        with suppress(Exception): self.save()

    def close(self):
        if self.handle is not None:
            with suppress(Exception): self.handle.flush(); os.fsync(self.handle.fileno())
            with suppress(Exception): self.handle.close()
            self.handle = None
