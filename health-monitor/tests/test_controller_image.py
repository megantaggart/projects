"""Synthetic offline controller metadata; no device, real firmware or credentials."""
import hashlib
import json
import struct
import unittest
import zlib

from healthdb import controller_image as image


def table(entries):
    raw = b''.join(struct.pack('<HBBII16sI', 0x50AA, kind, subtype, start, size,
                               name.encode(), flags)
                   for name, kind, subtype, start, size, flags in entries)
    raw += b'\xeb\xeb' + b'\xff' * 14 + hashlib.md5(raw).digest()
    return raw + b'\xff' * (0xC00 - len(raw))


def application(*, chip=13, descriptor_magic=0xABCD5432):
    desc = bytearray(256)
    struct.pack_into('<II', desc, 0, descriptor_magic, 0)
    for start, value in ((16, b'synthetic-1'), (48, b'synthetic-project'),
                         (80, b'12:34:56'), (96, b'Jan 01 2020'), (112, b'v5.1.5')):
        desc[start:start + len(value)] = value
    header = bytearray(24)
    header[:4] = bytes((0xE9, 1, 2, 0x2F))
    struct.pack_into('<H', header, 12, chip)
    header[23] = 1
    raw = bytes(header) + struct.pack('<II', 0x42800020, len(desc)) + bytes(desc)
    checksum = 0xEF
    for value in desc: checksum ^= value
    raw += b'\0' * (15 - len(raw) % 16) + bytes((checksum,))
    return raw + hashlib.sha256(raw).digest()


def source():
    raw = bytearray(b'\xff' * 0x30000)
    raw[0x8000:0x8C00] = table([('nvs', 1, 2, 0x9000, 0x6000, 0),
                               ('app', 0, 0, 0x10000, 0x10000, 0),
                               ('ota_0', 0, 0x10, 0x20000, 0x10000, 0)])
    app = application(); raw[0x10000:0x10000 + len(app)] = app
    header = bytearray(b'\xff' * 32)
    struct.pack_into('<II', header, 0, 0xFFFFFFFE, 0)
    header[8] = 0xFE
    struct.pack_into('<I', header, 28, zlib.crc32(header[4:28], 0xFFFFFFFF) & 0xFFFFFFFF)
    raw[0x9000:0x9020] = header
    raw[0x9040:0x9054] = b'synthetic-nvs-secret'
    return raw


class OfflineImageTests(unittest.TestCase):
    def test_valid_bounded_metadata_keeps_nvs_payload_and_active_schema_claims_out(self):
        result = image.inspect_image(bytes(source()))
        self.assertTrue(result['partition_table']['md5_verified'])
        app, empty = result['applications']
        self.assertEqual(app['version'], 'synthetic-1')
        self.assertEqual(app['idf_version'], 'v5.1.5')
        self.assertTrue(app['segment_checksum_verified'])
        self.assertTrue(app['appended_sha256_verified'])
        self.assertTrue(empty['empty'])
        self.assertTrue(result['nvs'][0]['container_metadata_readable'])
        self.assertFalse(result['nvs'][0]['entry_or_key_parsing_attempted'])
        self.assertFalse(result['active_application_proven'])
        self.assertFalse(result['application_schema_compatibility_proven'])
        self.assertFalse(result['candidate_layout_compatibility_proven'])
        self.assertNotIn('synthetic-nvs-secret', json.dumps(result))

    def test_corrupt_partition_checksum_overlap_and_out_of_source_refuse(self):
        raw = source(); raw[0x800A] ^= 1
        with self.assertRaises(ValueError): image.inspect_image(bytes(raw))
        for entries in ([('a', 1, 2, 0x9000, 0x8000, 0), ('b', 0, 0, 0x10000, 0x10000, 0)],
                        [('a', 0, 0, 0x20000, 0x20000, 0)]):
            raw = source(); raw[0x8000:0x8C00] = table(entries)
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                image.partition_table(bytes(raw))

    def test_missing_checksum_or_terminator_is_not_a_verified_table(self):
        raw = source(); raw[0x8060:0x8080] = b'\xff' * 32
        with self.assertRaises(ValueError): image.partition_table(bytes(raw))
        raw = source(); raw[0x8080:0x8C00] = b'\0' * (0xC00 - 128)
        with self.assertRaises(ValueError): image.partition_table(bytes(raw))

    def test_segment_checksum_appended_digest_chip_and_descriptor_are_independent_gates(self):
        for kind in ('segment', 'hash', 'chip', 'descriptor', 'bounds'):
            raw = source()
            if kind == 'segment': raw[0x10050] ^= 1
            elif kind == 'hash': raw[0x10000 + len(application()) - 1] ^= 1
            elif kind == 'bounds': struct.pack_into('<I', raw, 0x1001C, 0x10000)
            else:
                app = application(chip=12) if kind == 'chip' else application(descriptor_magic=0)
                raw[0x10000:0x10000 + len(app)] = app
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                image.inspect_image(bytes(raw))

    def test_unreadable_or_new_nvs_headers_do_not_claim_application_compatibility(self):
        for kind in ('crc', 'new', 'corrupt', 'partly_erased'):
            raw = source()
            if kind == 'crc': raw[0x9004] ^= 1
            elif kind == 'new':
                raw[0x9008] = 0xFD
                struct.pack_into('<I', raw, 0x901C,
                                 zlib.crc32(raw[0x9004:0x901C], 0xFFFFFFFF) & 0xFFFFFFFF)
            elif kind == 'corrupt': struct.pack_into('<I', raw, 0x9000, 0xFFFFFFF0)
            else: struct.pack_into('<I', raw, 0x9000, 0xFFFFFFFF)
            with self.subTest(kind=kind):
                result = image.inspect_image(bytes(raw))
                self.assertFalse(result['nvs'][0]['container_metadata_readable'])
                self.assertFalse(result['application_schema_compatibility_proven'])


if __name__ == '__main__': unittest.main()
