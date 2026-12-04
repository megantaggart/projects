"""Synthetic Linux-monitor packets; no actual keys, identities or radio access."""
from contextlib import redirect_stdout, redirect_stderr
import io
import struct
import unittest
from unittest.mock import patch

from healthdb import bangle_link_proof as proof

ADDRESS = '02:00:00:00:00:01'
OTHER = '02:00:00:00:00:02'
KEY = bytes(range(16))
PROFILE = b'P' * 32
HEADER = struct.pack('>8sII', b'btsnoop\0', 1, 2001)
INDEX, HANDLE = 7, 11


def record(kind, packet=b'', *, index=INDEX, drops=0, original=None):
    return struct.pack('>IIIIQ', len(packet) if original is None else original,
                       len(packet), index << 16 | kind, drops, 0) + packet


def event(kind, parameters):
    return bytes((kind, len(parameters))) + parameters


def command(opcode, parameters):
    return struct.pack('<HB', opcode, len(parameters)) + parameters


def connected(*, handle=HANDLE, address=ADDRESS, enhanced=False):
    parameters = bytes((10 if enhanced else 1, 0)) + struct.pack('<H', handle) + b'\0\1'
    parameters += bytes.fromhex(address.replace(':', ''))[::-1]
    if enhanced:
        parameters += b'\0' * 12
    parameters += struct.pack('<HHHB', 24, 0, 200, 0)
    return event(0x3E, parameters)


def start(*, handle=HANDLE, key=KEY):
    return command(0x2019, struct.pack('<H', handle) + b'\0' * 10 + key)


def encrypted(*, handle=HANDLE, status=0, enabled=1, version=1, size=16):
    parameters = bytes((status,)) + struct.pack('<H', handle) + bytes((enabled,))
    if version == 2:
        parameters += bytes((size,))
    return event(0x08 if version == 1 else 0x59, parameters)


def acl(payload, *, handle=HANDLE, boundary=0):
    return struct.pack('<HH', handle | boundary << 12, len(payload)) + payload


def ready_stream(*, enhanced=False, version=1):
    return HEADER + record(3, connected(enhanced=enhanced)) + record(2, start()) + record(3, encrypted(version=version))


class StoredKeyProofTests(unittest.TestCase):
    def make(self):
        snapshot = proof.BondSnapshot(INDEX, ADDRESS, KEY, authenticated=True, enc_size=16)
        token = object()
        instance = proof.StoredLtkLinkProof(snapshot, client_connection=token, profile_fingerprint=PROFILE)
        arguments = dict(client_connection=token, profile_fingerprint=PROFILE,
                         key_fingerprint=snapshot.key_fingerprint, connected=True,
                         encrypted=True, mitm_protected=True, bonded=False)
        return instance, arguments, snapshot

    def test_split_stream_accepts_new_exact_connection_key_encryption_and_bonded_false(self):
        for enhanced, version in ((False, 1), (True, 1), (True, 2)):
            with self.subTest(enhanced=enhanced, version=version):
                instance, arguments, _ = self.make()
                for byte in ready_stream(enhanced=enhanced, version=version):
                    self.assertTrue(instance.feed(bytes((byte,))))
                self.assertTrue(instance.assert_usable(**arguments))
                self.assertEqual(instance.connection_generation, 1)
                self.assertTrue(instance.status()['proof_ready'])
                self.assertTrue(all(type(value) is bool for value in instance.status().values()))

    def test_snapshot_requires_authenticated_full_size_key_and_redacts_private_values(self):
        for options in ({'authenticated': False}, {'authenticated': 1}, {'enc_size': 7},
                        {'key': b'\0' * 16}, {'key': b'short'}, {'watch_address': 'invalid'}):
            values = dict(adapter_index=INDEX, watch_address=ADDRESS, key=KEY, authenticated=True, enc_size=16)
            values.update(options)
            with self.subTest(options=tuple(options)), self.assertRaises(proof.LinkProofError) as error:
                proof.BondSnapshot(**values)
            self.assertNotIn(KEY.hex(), str(error.exception))
            self.assertNotIn(ADDRESS, str(error.exception))
        instance, arguments, snapshot = self.make()
        self.assertNotIn(KEY.hex(), repr(snapshot))
        self.assertNotIn(ADDRESS, repr(snapshot))
        self.assertNotIn(PROFILE.hex(), repr(instance))
        self.assertNotIn(snapshot.key_fingerprint.hex(), repr(instance))

    def test_missing_connection_foreign_adapter_foreign_handle_and_reversed_key_never_prove(self):
        streams = (
            HEADER + record(2, start()) + record(3, encrypted()),
            HEADER + record(3, connected(), index=INDEX + 1) + record(2, start(), index=INDEX + 1)
            + record(3, encrypted(), index=INDEX + 1),
            HEADER + record(3, connected()) + record(2, start(handle=HANDLE + 1))
            + record(3, encrypted(handle=HANDLE + 1)),
            HEADER + record(3, connected()) + record(2, start(key=KEY[::-1])) + record(3, encrypted()),
            HEADER + record(3, connected(address=OTHER)) + record(2, start()) + record(3, encrypted()),
        )
        for stream in streams:
            with self.subTest(stream_length=len(stream)):
                instance, arguments, _ = self.make()
                instance.feed(stream)
                self.assertFalse(instance.status()['proof_ready'])
                with self.assertRaises(proof.LinkProofError):
                    instance.assert_usable(**arguments)

    def test_pairing_before_or_after_encryption_revokes_including_fragmented_smp(self):
        pairing = struct.pack('<HH', 7, 6) + b'\x01' + b'\0' * 6
        response = struct.pack('<HH', 7, 6) + b'\x02' + b'\0' * 6
        fragments = record(4, acl(pairing[:2])) + record(4, acl(pairing[2:], boundary=1))
        security_packets = (record(4, acl(pairing)), record(5, acl(response)), fragments,
                            record(2, command(0x042E, bytes.fromhex(ADDRESS.replace(':', ''))[::-1] + b'\0' * 4)),
                            record(3, event(0x34, bytes.fromhex(ADDRESS.replace(':', ''))[::-1])))
        for packet in security_packets:
            for after in (False, True):
                with self.subTest(packet_length=len(packet), after=after):
                    instance, arguments, _ = self.make()
                    if after:
                        instance.feed(ready_stream())
                        instance.feed(packet)
                    else:
                        instance.feed(HEADER + record(3, connected()) + packet
                                      + record(2, start()) + record(3, encrypted()))
                    self.assertTrue(instance.status()['revoked'])
                    self.assertTrue(instance.status()['pairing_seen'])
                    with self.assertRaises(proof.LinkProofError):
                        instance.assert_usable(**arguments)

    def test_security_request_and_unrelated_handles_do_not_create_pairing_or_proof(self):
        instance, arguments, _ = self.make()
        instance.feed(ready_stream())
        security_request = struct.pack('<HH', 2, 6) + b'\x0b\x0d'
        self.assertTrue(instance.feed(record(5, acl(security_request))))
        pairing = struct.pack('<HH', 7, 6) + b'\x01' + b'\0' * 6
        self.assertTrue(instance.feed(record(5, acl(pairing, handle=HANDLE + 1))))
        self.assertFalse(instance.status()['pairing_seen'])
        self.assertTrue(instance.assert_usable(**arguments))

    def test_current_flags_and_identity_bind_to_same_client_profile_and_key(self):
        for change in ({'client_connection': object()}, {'profile_fingerprint': b'Q' * 32},
                       {'key_fingerprint': b'R' * 32}, {'connected': False},
                       {'encrypted': False}, {'mitm_protected': False}, {'bonded': 0}):
            with self.subTest(change=tuple(change)):
                instance, arguments, _ = self.make()
                instance.feed(ready_stream())
                with self.assertRaises(proof.LinkProofError):
                    instance.assert_usable(**dict(arguments, **change))
                self.assertTrue(instance.status()['revoked'])
                with self.assertRaises(proof.LinkProofError):
                    instance.assert_usable(**arguments)

    def test_disconnect_reconnect_handle_reuse_adapter_change_and_nas_loss_are_permanent(self):
        invalidators = (record(3, event(5, b'\0' + struct.pack('<H', HANDLE) + b'\x13')),
                        record(3, connected()), record(3, connected(handle=HANDLE + 1)),
                        record(3, connected(address=OTHER)), record(1), record(9),
                        record(2, command(0x0C03, b'')), record(3, event(0x10, b'\1')))
        for invalidator in invalidators:
            instance, arguments, _ = self.make()
            instance.feed(ready_stream())
            instance.feed(invalidator)
            self.assertTrue(instance.status()['revoked'])
            self.assertFalse(instance.feed(ready_stream()))
            with self.assertRaises(proof.LinkProofError):
                instance.assert_usable(**arguments)
        instance, arguments, _ = self.make()
        instance.feed(ready_stream())
        instance.revoke('nas_loss')
        with self.assertRaises(proof.LinkProofError):
            instance.assert_usable(**arguments)

    def test_failed_encryption_or_missing_key_start_cannot_become_proof(self):
        endings = (encrypted(status=1), encrypted(enabled=0), encrypted(version=2, size=7),
                   event(0x0F, b'\1\1' + struct.pack('<H', 0x2019)),
                   event(0x5A, b'\0' + struct.pack('<H', HANDLE) + b'\1\x10\4\0\0'))
        for ending in endings:
            instance, arguments, _ = self.make()
            instance.feed(HEADER + record(3, connected()) + record(2, start()) + record(3, ending))
            with self.assertRaises(proof.LinkProofError):
                instance.assert_usable(**arguments)
            self.assertTrue(instance.status()['revoked'])
        instance, arguments, _ = self.make()
        instance.feed(HEADER + record(3, connected()) + record(3, encrypted()))
        self.assertTrue(instance.status()['revoked'])

    def test_record_loss_truncation_wrong_format_overflow_and_eof_revoke(self):
        bad_suffixes = (record(12, drops=1), record(12, b'x', original=2),
                        record(3, b'\x08\4\0'), record(4, b'\0'),
                        record(3, event(0x3E, b'')), record(4, acl(struct.pack('<HH', 0, 6))),
                        struct.pack('>IIIIQ', proof.MAX_PACKET + 1, proof.MAX_PACKET + 1, INDEX << 16, 0, 0))
        for suffix in bad_suffixes:
            instance, _, _ = self.make()
            instance.feed(ready_stream())
            self.assertFalse(instance.feed(suffix))
            self.assertTrue(instance.status()['revoked'])
            self.assertFalse(instance.status()['stream_complete'])
        for header in (b'badmagic' + HEADER[8:], struct.pack('>8sII', b'btsnoop\0', 1, 1002)):
            instance, _, _ = self.make()
            self.assertFalse(instance.feed(header))
        for suffix in (b'', b'\0', record(4, acl(b'\1'))):
            instance, arguments, _ = self.make()
            instance.feed(ready_stream() + suffix)
            instance.finish()
            with self.assertRaises(proof.LinkProofError):
                instance.assert_usable(**arguments)
        instance, _, _ = self.make()
        self.assertFalse(instance.feed(b'x' * (proof.MAX_CHUNK + 1)))
        with patch.object(proof, 'MAX_RECORDS', 2):
            instance, _, _ = self.make()
            self.assertFalse(instance.feed(ready_stream()))
        with patch.object(proof, 'MAX_TOTAL', 16):
            instance, _, _ = self.make()
            self.assertFalse(instance.feed(HEADER + b'x'))

    def test_partial_packets_block_use_until_complete_and_parser_prints_nothing(self):
        instance, arguments, _ = self.make()
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            instance.feed(ready_stream())
            message = record(12, b'public-synthetic-note')
            instance.feed(message[:-1])
            self.assertFalse(instance.status()['proof_ready'])
            with self.assertRaises(proof.LinkProofError):
                instance.assert_usable(**arguments)
            instance.feed(message[-1:])
            self.assertTrue(instance.assert_usable(**arguments))
        self.assertEqual(output.getvalue(), '')
        self.assertEqual(errors.getvalue(), '')


if __name__ == '__main__':
    unittest.main()
