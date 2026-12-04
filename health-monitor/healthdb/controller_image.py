"""Bounded offline ESP32-C6 image metadata; never executes firmware or writes it.

All input and returned metadata are private. Call only in the protected NAS
runtime. NVS container checks do not establish application schema compatibility.
Layouts follow Espressif's ESP-IDF app, partition-table and NVS format documents.
"""
from __future__ import annotations

import hashlib
import struct
import zlib

MAX_IMAGE_BYTES = 16 * 1048576
TABLE_BYTES = 0xC00
SECTOR_BYTES = 4096


def bounded(raw, offset, length):
    if (type(offset) is not int or type(length) is not int or offset < 0
            or length < 0 or offset + length > len(raw)):
        raise ValueError('Offline image range exceeds preserved source')
    return raw[offset:offset + length]


def c_string(raw):
    if b'\0' not in raw:
        raise ValueError('Metadata string is not terminated')
    value = raw.split(b'\0', 1)[0].decode('ascii')
    if any(ord(character) < 32 or ord(character) > 126 for character in value):
        raise ValueError('Metadata string has control characters')
    return value


def partition_table(raw, offset=0x8000):
    """Require an intact MD5-bearing table at an explicit, sector-aligned offset."""
    if (not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_IMAGE_BYTES
            or type(offset) is not int or offset < 0x1000 or offset % SECTOR_BYTES):
        raise ValueError('Offline source or table offset is invalid')
    table = bounded(raw, offset, TABLE_BYTES)
    entries, digest, checked, ended = [], hashlib.md5(), False, False
    for cursor in range(0, TABLE_BYTES, 32):
        item = table[cursor:cursor + 32]
        if item == b'\xff' * 32:
            ended = True
            if table[cursor:] != b'\xff' * (TABLE_BYTES - cursor):
                raise ValueError('Nonempty data follows partition-table end')
            break
        if item[:2] == b'\xeb\xeb':
            if checked or not entries or item[2:16] != b'\xff' * 14 or item[16:] != digest.digest():
                raise ValueError('Partition-table checksum differs')
            checked = True
            continue
        if checked or len(entries) >= 95:
            raise ValueError('Partition entry follows checksum or exceeds bounds')
        magic, kind, subtype, start, size, name, flags = struct.unpack('<HBBII16sI', item)
        if (magic != 0x50AA or size == 0 or start % SECTOR_BYTES or size % SECTOR_BYTES
                or start < offset + SECTOR_BYTES or start + size > len(raw)
                or kind == 0 and start % 0x10000):
            raise ValueError('Partition layout exceeds alignment or source bounds')
        label = name.split(b'\0', 1)[0].decode('utf-8')
        if any(ord(character) < 32 for character in label):
            raise ValueError('Partition label contains control characters')
        if not label or any(row['label'] == label for row in entries):
            raise ValueError('Partition labels are empty or duplicated')
        if any(start < row['offset'] + row['size'] and row['offset'] < start + size for row in entries):
            raise ValueError('Partition ranges overlap')
        entries.append({'label': label, 'type': kind, 'subtype': subtype,
                        'offset': start, 'size': size, 'flags': flags,
                        'encrypted_flag': bool(flags & 1), 'readonly_flag': bool(flags & 2),
                        'unknown_flags': flags & ~3})
        digest.update(item)
    if not checked or not ended:
        raise ValueError('Complete checksummed partition table is required')
    return {'offset': offset, 'md5_verified': True, 'entries': entries}


def app_description(raw, partition):
    """Verify C6 image bounds/checksum/hash and parse only the stable descriptor prefix."""
    start, capacity = partition['offset'], partition['size']
    image = bounded(raw, start, capacity)
    header = bounded(image, 0, 24)
    count, chip = header[1], struct.unpack_from('<H', header, 12)[0]
    if header[0] != 0xE9 or not 1 <= count <= 16 or chip != 13 or header[23] not in (0, 1):
        raise ValueError('Expected bounded C6 app header is absent')
    cursor, checksum, first_length = 24, 0xEF, None
    for index in range(count):
        _load, length = struct.unpack('<II', bounded(image, cursor, 8))
        cursor += 8
        data = bounded(image, cursor, length)
        if length % 4:
            raise ValueError('Image segment length is not word aligned')
        if index == 0: first_length = length
        for value in data: checksum ^= value
        cursor += length
    check_offset = cursor + (15 - cursor % 16)
    if bounded(image, check_offset, 1)[0] != checksum:
        raise ValueError('Application segment checksum differs')
    end = check_offset + 1
    has_hash = header[23] == 1
    if has_hash:
        if bounded(image, end, 32) != hashlib.sha256(image[:end]).digest():
            raise ValueError('Application appended hash differs')
        end += 32
    if first_length is None or first_length < 256:
        raise ValueError('First segment cannot contain the app descriptor')
    desc = bounded(image, 32, 256)
    magic, secure_version = struct.unpack_from('<II', desc)
    if magic != 0xABCD5432:
        raise ValueError('App descriptor magic differs')
    return {'partition': partition['label'], 'partition_offset': start,
            'image_length': end, 'chip_id_matches_c6': True, 'segment_checksum_verified': True,
            'sha256_appended': has_hash, 'appended_sha256_verified': has_hash,
            'secure_version': secure_version, 'version': c_string(desc[16:48]),
            'project_name': c_string(desc[48:80]), 'compile_time': c_string(desc[80:96]),
            'compile_date': c_string(desc[96:112]), 'idf_version': c_string(desc[112:144]),
            'elf_sha256': desc[144:176].hex(), 'reserved_tail_interpreted': False,
            'active_application_proven': False}


def nvs_metadata(raw, partition):
    """Inspect page headers only, without parsing keys or credential/value payloads."""
    data = bounded(raw, partition['offset'], partition['size'])
    if partition['type'] != 1 or partition['subtype'] != 2 or len(data) % SECTOR_BYTES:
        raise ValueError('An aligned NVS data partition is required')
    pages = []
    valid = True
    for offset in range(0, len(data), SECTOR_BYTES):
        page = data[offset:offset + SECTOR_BYTES]
        if page == b'\xff' * SECTOR_BYTES:
            pages.append({'offset': offset, 'erased': True})
            continue
        state, sequence = struct.unpack_from('<II', page)
        version = page[8]
        crc_ok = (zlib.crc32(page[4:28], 0xFFFFFFFF) & 0xFFFFFFFF) == struct.unpack_from('<I', page, 28)[0]
        state_known = state in (0xFFFFFFFE, 0xFFFFFFFC, 0xFFFFFFF8)
        page_ok = crc_ok and state_known and version in (0xFF, 0xFE)
        pages.append({'offset': offset, 'erased': False, 'state': state, 'sequence': sequence,
                      'format_version': 256 - version, 'header_crc_verified': crc_ok,
                      'known_readable_state': state_known})
        valid &= page_ok
    return {'partition': partition['label'], 'offset': partition['offset'], 'size': partition['size'],
            'partition_encrypted_flag': partition['encrypted_flag'],
            'container_metadata_readable': bool(valid and any(not p['erased'] for p in pages)),
            'credential_values_returned': False, 'application_schema_compatibility_proven': False,
            'entry_or_key_parsing_attempted': False, 'pages': pages}


def inspect_image(raw, table_offset=0x8000):
    table = partition_table(raw, table_offset)
    apps, nvs = [], []
    for entry in table['entries']:
        if entry['type'] == 0:
            if bounded(raw, entry['offset'], entry['size']) == b'\xff' * entry['size']:
                apps.append({'partition': entry['label'], 'empty': True})
            else:
                apps.append(app_description(raw, entry))
        if entry['type'] == 1 and entry['subtype'] == 2:
            nvs.append(nvs_metadata(raw, entry))
    return {'kind': 'offline_controller_image_metadata', 'partition_table': table,
            'applications': apps, 'nvs': nvs, 'image_modified': False,
            'credential_values_returned': False, 'active_application_proven': False,
            'candidate_layout_compatibility_proven': False,
            'application_schema_compatibility_proven': False}
