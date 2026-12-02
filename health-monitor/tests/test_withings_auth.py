"""Synthetic local-key ownership, persistence and reciprocal-authentication tests."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from healthdb import withings_auth as auth
from healthdb.storage import StorageError
from healthdb.withings_session import frame, tlv, unpack_tlvs


ADDRESS = '00:00:00:00:00:01'


class KeyTests(unittest.TestCase):
    def test_generated_key_is_retained_and_never_replaced_for_a_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'devices').mkdir()
            with patch.object(auth, 'require_nas_path', side_effect=Path):
                first = auth.local_key(root, ADDRESS, create=True)
                second = auth.local_key(root, ADDRESS, create=True)
                self.assertEqual(first, second)
                with self.assertRaises(ValueError):
                    auth.local_key(root, '00:00:00:00:00:02')
            self.assertEqual(json.loads((root / 'devices' / 'withings-local-auth.json').read_text()), first)

    def test_missing_nas_prevents_generating_a_key_file(self):
        with patch.object(auth, 'require_nas_path', side_effect=StorageError('Synthetic NAS unavailable')), \
             patch.object(auth.os, 'open') as opening:
            with self.assertRaises(StorageError):
                auth.local_key(Path('/synthetic'), ADDRESS, create=True)
            opening.assert_not_called()


class AuthenticationTests(unittest.IsolatedAsyncioTestCase):
    def challenge(self, address=ADDRESS):
        return [frame(296, tlv(290, auth.counted(address.encode()) + auth.counted(b'A' * 16)))]

    async def test_different_device_challenge_is_rejected_before_responding(self):
        exchange = AsyncMock()
        with self.assertRaises(ValueError):
            await auth.authenticate(exchange, self.challenge('00:00:00:00:00:02'), {'account_key': 'a' * 32}, ADDRESS)
        exchange.assert_not_called()

    async def test_wrong_reciprocal_response_is_not_accepted(self):
        exchange = AsyncMock(return_value=[frame(257, tlv(257, b'Synthetic reply') + tlv(291, auth.counted(b'X' * 20)))])
        with self.assertRaises(ValueError):
            await auth.authenticate(exchange, self.challenge(), {'account_key': 'a' * 32}, ADDRESS)

    async def test_reciprocal_response_is_bound_to_our_fresh_challenge(self):
        key = 'a' * 32

        async def exchange(command, payload, **kwargs):
            self.assertEqual(command, 296)
            self.assertEqual(kwargs['response_command'], 257)
            values = dict(unpack_tlvs([frame(command, payload)]))
            outbound = values[290]
            size = outbound[0]
            mac = outbound[1:1 + size]
            challenge = outbound[2 + size:]
            answer = hashlib.sha1(challenge + mac + key.encode()).digest()
            return [frame(257, tlv(257, b'Synthetic reply') + tlv(291, auth.counted(answer)))]

        await auth.authenticate(exchange, self.challenge(), {'account_key': key}, ADDRESS)

    async def test_verified_protocol_identity_can_differ_from_radio_address(self):
        identity = '00:00:00:00:00:02'
        exchange = AsyncMock(return_value=[frame(257, tlv(257, b'Synthetic reply') + tlv(291, auth.counted(
            hashlib.sha1(b'B' * 16 + identity.encode() + b'a' * 32).digest())))])
        value = {'account_key': 'a' * 32, 'device_address': ADDRESS, 'protocol_address': identity}
        with patch.object(auth.secrets, 'token_bytes', return_value=b'B' * 16):
            await auth.authenticate(exchange, self.challenge(identity), value, ADDRESS)

    async def test_failed_nas_checkpoint_prevents_key_change_on_scale(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'devices').mkdir()
            exchange = AsyncMock()

            def checkpoint(stage):
                raise OSError('Synthetic NAS write failure')

            with patch.object(auth, 'require_nas_path', side_effect=Path):
                with self.assertRaises(OSError):
                    identification = frame(257, tlv(257, b'\x00\x01\x00\x05' + auth.counted(b'Synthetic') + auth.counted(ADDRESS.encode())))
                    await auth.provision(exchange, {'frames': [identification.hex()]}, checkpoint, root, ADDRESS)
            exchange.assert_not_called()
