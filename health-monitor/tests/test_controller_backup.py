"""Synthetic NAS original-image durability and ROM security gates."""
import hashlib
import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from healthdb import controller_backup as core


def security(counter=0, **flags):
    return {'flash_crypt_cnt': counter, 'parsed_flags': {
        'SECURE_BOOT_EN': False, 'SECURE_DOWNLOAD_ENABLE': False, **flags}}


def metadata(**changes):
    return {'chip_name': 'ESP32-C6', 'factory_base_mac': 'aabbccddeeff',
            'flash_size_label': '4MB', 'flash_size_bytes': 4194304,
            'security': security(), **changes}


class RomSecurityTests(unittest.TestCase):
    def test_initial_evidence_names_the_requested_method_without_claiming_its_final_state(self):
        for method in ('rom', 'ram-stub'):
            with self.subTest(method=method):
                initial = core.initial_operation_evidence(method)
                self.assertEqual(initial['operation'], 'two_original_flash_reads')
                self.assertEqual(initial['read_method'], method)
                self.assertNotIn('stub_uploaded', initial)
                self.assertEqual(initial['reader_status_at_start'], {
                    'stub_upload_attempted': False, 'stub_uploaded': False,
                    'stub_running_verified': False})
        with self.assertRaises(ValueError): core.initial_operation_evidence('unreviewed')

    def test_three_bit_counter_uses_bit_parity_not_numeric_parity(self):
        for counter in range(8):
            with self.subTest(counter=counter):
                if counter in {0, 3, 5, 6}:
                    self.assertTrue(core.security_allows_rom_backup(security(counter)))
                else:
                    with self.assertRaises(ValueError): core.security_allows_rom_backup(security(counter))

    def test_unknown_restricted_encrypted_or_secure_boot_states_refuse(self):
        for value in (None, {}, security(True), security(8), security(-1),
                      security(0, SECURE_BOOT_EN=True), security(0, SECURE_DOWNLOAD_ENABLE=True),
                      security(0, SECURE_DOWNLOAD_ENABLE='false')):
            with self.subTest(value=value), self.assertRaises(ValueError): core.security_allows_rom_backup(value)

    def test_live_identity_size_and_security_must_match_reviewed_probe(self):
        expected = metadata()
        self.assertTrue(core.matching_live_metadata(expected, expected))
        for changed in (metadata(chip_name='other'), metadata(factory_base_mac='000000000001'),
                        metadata(flash_size_bytes=True), metadata(flash_size_bytes=8388608, flash_size_label='8MB'),
                        metadata(security=security(3))):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                core.matching_live_metadata(changed, expected)


class OriginalWriterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='synthetic-original-backup-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        patcher = mock.patch.object(core, 'require_nas_path', side_effect=Path)
        patcher.start(); self.addCleanup(patcher.stop)

    def writer(self, size):
        value = core.OriginalWriter(self.root / 'session', size)
        self.addCleanup(value.close)
        return value

    def complete(self, writer, number, raw, block=11):
        self.assertEqual(writer.begin(number, len(raw)), {'saved': True, 'pass': number, 'next_offset': 0})
        for offset in range(0, len(raw), block):
            piece = raw[offset:offset + block]
            self.assertEqual(writer.append(number, offset, piece),
                             {'saved': True, 'pass': number, 'next_offset': offset + len(piece)})
        return writer.finish(number, hashlib.sha256(raw).hexdigest())

    def test_two_independent_exact_binary_originals_and_durable_receipt(self):
        raw = b'\x00\xff\r\nsynthetic-original\x7f' * 7
        writer = self.writer(len(raw))
        self.assertFalse(self.complete(writer, 1, raw)['two_passes_match'])
        self.assertTrue(self.complete(writer, 2, raw)['two_passes_match'])
        for number in (1, 2):
            self.assertEqual((writer.directory / f'pass-{number}.flash.bin').read_bytes(), raw)
        receipt = json.loads((writer.directory / 'images.json').read_text())
        self.assertTrue(receipt['backup_verified'])
        self.assertEqual(receipt['source_consistency'], 'two independent full controller flash reads agree')
        self.assertFalse(receipt['flash_written'])
        self.assertFalse(receipt['stub_uploaded'])
        self.assertEqual(len(receipt['passes']), 2)
        for row in receipt['passes']:
            self.assertTrue(row['complete'])
            self.assertTrue(row['readback_verified'])
            self.assertEqual(row['length'], len(raw))
            self.assertEqual(row['sha256'], hashlib.sha256(raw).hexdigest())
            self.assertGreater(row['observed_bytes_per_second'], 0)

    def test_different_second_original_is_retained_without_verified_backup(self):
        first, second = b'first-synthetic-source', b'other-synthetic-source'
        self.assertEqual(len(first), len(second))
        writer = self.writer(len(first))
        self.complete(writer, 1, first)
        result = self.complete(writer, 2, second)
        self.assertFalse(result['two_passes_match'])
        self.assertFalse(writer.receipt['backup_verified'])
        self.assertEqual((writer.directory / 'pass-1.flash.bin').read_bytes(), first)
        self.assertEqual((writer.directory / 'pass-2.flash.bin').read_bytes(), second)

    def test_noncontiguous_chunk_latches_failure_and_keeps_verified_prefix(self):
        writer = self.writer(12)
        writer.begin(1, 12); writer.append(1, 0, b'abcd')
        with self.assertRaises(ValueError): writer.append(1, 8, b'efgh')
        with self.assertRaises(ValueError): writer.append(1, 4, b'efgh')
        self.assertTrue(writer.failed)
        self.assertFalse(writer.receipt['backup_verified'])
        self.assertTrue(writer.receipt['partial_originals_retained'])
        self.assertEqual((writer.directory / 'pass-1.flash.bin').read_bytes(), b'abcd')

    def test_duplicate_bool_offset_and_overlarge_chunk_refuse_before_new_bytes(self):
        cases = [(False, b'x'), (1, b'x'), (0, b'x' * (core.CHUNK_BYTES + 1))]
        for index, (offset, raw) in enumerate(cases):
            writer = core.OriginalWriter(self.root / str(index), core.CHUNK_BYTES + 4)
            self.addCleanup(writer.close)
            writer.begin(1, core.CHUNK_BYTES + 4)
            with self.subTest(index=index), self.assertRaises(ValueError): writer.append(1, offset, raw)
            self.assertEqual((writer.directory / 'pass-1.flash.bin').read_bytes(), b'')

    def test_premature_or_bad_digest_never_marks_source_complete(self):
        for index, digest in enumerate((hashlib.sha256(b'abcd').hexdigest(), '0' * 64)):
            writer = core.OriginalWriter(self.root / str(index), 8 if index == 0 else 4)
            self.addCleanup(writer.close)
            writer.begin(1, writer.expected_size); writer.append(1, 0, b'abcd')
            with self.assertRaises((ValueError, OSError)): writer.finish(1, digest)
            self.assertFalse(writer.receipt['passes'][0]['complete'])
            self.assertEqual((writer.directory / 'pass-1.flash.bin').read_bytes(), b'abcd')

    def test_second_pass_before_first_complete_and_session_reuse_refuse(self):
        writer = self.writer(8)
        with self.assertRaises(ValueError): writer.begin(2, 8)
        before = (writer.directory / 'images.json').read_bytes()
        with self.assertRaises(FileExistsError): core.OriginalWriter(writer.directory, 8)
        self.assertEqual((writer.directory / 'images.json').read_bytes(), before)

    def test_nas_guard_loss_has_no_fallback_and_stops_future_chunks(self):
        writer = self.writer(8); writer.begin(1, 8)
        def unavailable(path):
            path = Path(path)
            if path.name == 'pass-1.flash.bin': raise OSError('synthetic NAS unavailable')
            return path
        with mock.patch.object(core, 'require_nas_path', side_effect=unavailable):
            with self.assertRaises(OSError): writer.append(1, 0, b'abcd')
        with self.assertRaises(ValueError): writer.append(1, 0, b'abcd')
        self.assertEqual((writer.directory / 'pass-1.flash.bin').read_bytes(), b'')
        self.assertTrue(writer.failed)

    def test_ram_reader_requires_preserved_pin_and_verified_upload_identity(self):
        raw = json.dumps({'text': base64.b64encode(b'synthetic-code').decode(),
                          'data': base64.b64encode(b'synthetic-data').decode(),
                          'text_start': 100, 'data_start': 200, 'entry': 100}).encode()
        with mock.patch.object(core, 'PINNED_STUB_SHA256', hashlib.sha256(raw).hexdigest()):
            writer = core.OriginalWriter(self.root / 'ram', 8, read_method='ram-stub')
            self.addCleanup(writer.close)
            writer.preserve_stub_artifact(raw)
            writer.record_stub_status(True, False, False)
            writer.record_stub_status(True, True, False)
            writer.record_stub_status(True, True, True)
            self.complete(writer, 1, b'abcdefgh')
            self.assertTrue(self.complete(writer, 2, b'abcdefgh')['two_passes_match'])
            self.assertEqual((writer.directory / 'public-c6-ram-stub.json').read_bytes(), raw)
            self.assertTrue(writer.receipt['stub_uploaded'])
            self.assertTrue(writer.receipt['stub_running_verified'])
            self.assertEqual(writer.receipt['read_method'], 'ram-stub')
            self.assertEqual(writer.receipt['source_consistency'], 'two independent full controller flash reads agree')
            unverified = core.OriginalWriter(self.root / 'unverified', 8, read_method='ram-stub')
            self.addCleanup(unverified.close)
            unverified.preserve_stub_artifact(raw)
            with self.assertRaises(ValueError): unverified.begin(1, 8)
            self.assertFalse((unverified.directory / 'pass-1.flash.bin').exists())

    def test_unreviewed_stub_bytes_and_unproven_status_fail_closed(self):
        writer = core.OriginalWriter(self.root / 'ram', 8, read_method='ram-stub')
        self.addCleanup(writer.close)
        with self.assertRaises(ValueError): writer.preserve_stub_artifact(b'synthetic unpinned artifact')
        self.assertTrue(writer.failed)
        self.assertFalse(writer.receipt['stub_uploaded'])
        other = core.OriginalWriter(self.root / 'other', 8, read_method='ram-stub')
        self.addCleanup(other.close)
        with self.assertRaises(ValueError): other.record_stub_status(True, True, True)
        self.assertFalse(other.receipt['stub_uploaded'])


if __name__ == '__main__': unittest.main()
