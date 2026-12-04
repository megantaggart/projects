"""Synthetic ESPHome metadata boundaries; no network, NAS or hardware access."""

import asyncio
import base64
from dataclasses import dataclass
import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from healthdb import radar_esphome as radar


def confirmed_profile(**changes):
    profile = radar.profile_template()
    profile.update(model_confirmed=True, factory_esphome_confirmed=True,
                   metadata_identification_allowed=True, host="192.168.50.40",
                   expected_name="synthetic-radar", expected_mac="aabbccddeeff",
                   api_noise_psk=base64.b64encode(bytes(range(32))).decode())
    profile.update(changes)
    return profile


@dataclass
class SyntheticModel:
    name: str = "synthetic-radar"
    project_name: str = radar.PROJECT
    mac_address: str = "AA:BB:CC:DD:EE:FF"


class MetadataGateTests(unittest.TestCase):
    def test_template_cannot_contact_anything(self):
        template = radar.profile_template()
        self.assertFalse(all(radar.profile_gates(template).values()))
        self.assertEqual(template["host"], "")
        self.assertEqual(template["api_noise_psk"], "")
        self.assertFalse(template["plaintext_metadata_allowed"])

    def test_requires_each_physical_permission_identity_and_security_gate(self):
        self.assertTrue(all(radar.profile_gates(confirmed_profile()).values()))
        for key, value in (("model_confirmed", False), ("factory_esphome_confirmed", False),
                           ("metadata_identification_allowed", False), ("expected_name", ""),
                           ("expected_mac", ""), ("api_noise_psk", ""), ("timeout_seconds", float("nan")),
                           ("timeout_seconds", True), ("port", True), ("port", 80),
                           ("host", "127.0.0.1"), ("host", "8.8.8.8")):
            with self.subTest(key=key, value=value):
                self.assertFalse(all(radar.profile_gates(confirmed_profile(**{key: value})).values()))

    def test_literal_private_address_only(self):
        for value in ("10.10.10.50", "172.16.0.8", "192.168.4.1", "fd00::1234"):
            self.assertTrue(radar.valid_host(value), value)
        for value in (None, "", "https://192.168.4.1", "192.168.4.1:6053", "10.0.0.1\n",
                      "radar.local", "localhost", "100.64.0.1", "169.254.1.2", "::1", "ff02::1", "fd00::1%eth0"):
            self.assertFalse(radar.valid_host(value), str(value))

    def test_plaintext_is_explicit_metadata_only_and_cannot_mix_with_a_key(self):
        profile = confirmed_profile(connection_mode="plaintext-identification-only", api_noise_psk="")
        self.assertFalse(radar.profile_gates(profile)["transport_security"])
        profile["plaintext_metadata_allowed"] = True
        self.assertTrue(radar.profile_gates(profile)["transport_security"])
        profile["api_noise_psk"] = confirmed_profile()["api_noise_psk"]
        self.assertFalse(radar.profile_gates(profile)["transport_security"])

    def test_only_canonical_32_byte_psks(self):
        for value in (None, "", "synthetic", base64.b64encode(bytes(31)).decode(),
                      base64.b64encode(bytes(32)).decode(),
                      confirmed_profile()["api_noise_psk"] + "\n"):
            self.assertFalse(radar.valid_key(value))

    def test_public_zero_noise_key_cannot_authorize_encrypted_identification(self):
        profile = confirmed_profile(api_noise_psk=base64.b64encode(bytes(32)).decode())
        self.assertFalse(radar.profile_gates(profile)["transport_security"])

    def test_reported_identity_normalization_is_bounded_and_rejects_garbage(self):
        for value in ("AA:BB:CC:DD:EE:FF", "aa-bb-cc-dd-ee-ff", "AABBCCDDEEFF"):
            self.assertEqual(radar.normalized_mac(value), "aabbccddeeff")
        for value in (None, "", "aa:bb-cc:dd:ee:ff", "aa:bb:cc:dd:ee:ff\n",
                      " aa:bb:cc:dd:ee:ff", "aa.bb.cc.dd.ee.ff", "a" * 10000):
            self.assertIsNone(radar.normalized_mac(value))
        self.assertEqual(radar.normalized_name("Synthetic-RADAR"), "synthetic-radar")
        for value in (None, "", "synthetic-radar\n", " synthetic-radar", "radar.local",
                      "synthetic_thing", "é-radar", "a" * 64):
            self.assertIsNone(radar.normalized_name(value))

    def test_preflight_imports_no_client_and_exposes_no_profile(self):
        profile = confirmed_profile()
        with patch.object(radar, "protect_runtime"), patch.object(radar, "load_profile", return_value=profile):
            result = radar.preflight()
        self.assertFalse(result["network_opened"])
        self.assertEqual(result["status"], "metadata_preflight_ready")
        text = json.dumps(result)
        for private in (profile["host"], profile["expected_mac"], profile["api_noise_psk"]):
            self.assertNotIn(private, text)

    def test_runtime_failure_prevents_private_profile_read(self):
        with patch.object(radar, "protect_runtime", side_effect=RuntimeError("synthetic guard")), \
             patch.object(radar, "load_profile") as read:
            with self.assertRaises(RuntimeError):
                radar.preflight()
            read.assert_not_called()


class MetadataSessionTests(unittest.IsolatedAsyncioTestCase):
    def make_client(self):
        client = Mock(spec=("connect", "device_info", "list_entities_services", "force_disconnect", "api_version"))
        client.connect = AsyncMock()
        client.device_info = AsyncMock(return_value=SyntheticModel())
        client.list_entities_services = AsyncMock(return_value=([SyntheticModel()], []))
        client.api_version = {"major": 1, "minor": 10}
        return client

    async def test_only_metadata_methods_and_no_time_or_dialback(self):
        client = self.make_client()
        factory = Mock(return_value=client)
        profile = confirmed_profile()
        result = await radar.identify_metadata(profile, client_factory=factory)
        self.assertEqual([call[0] for call in client.method_calls],
                         ["connect", "device_info", "list_entities_services", "force_disconnect"])
        self.assertFalse(factory.call_args.kwargs["provide_time"])
        self.assertFalse(factory.call_args.kwargs["outgoing_connection_target"])
        self.assertEqual(factory.call_args.kwargs["noise_psk"], profile["api_noise_psk"])
        self.assertFalse(client.connect.call_args.kwargs["log_errors"])
        self.assertTrue(result["peer_authenticated_by_psk"])
        self.assertTrue(result["published_project_matches"])
        self.assertFalse(result["health_capture_enabled"])
        self.assertFalse(result["states_subscribed"])

    async def test_bad_security_gates_never_construct_client(self):
        factory = Mock()
        for key in ("", base64.b64encode(bytes(32)).decode()):
            with self.assertRaises(ValueError):
                await radar.identify_metadata(confirmed_profile(api_noise_psk=key), client_factory=factory)
        factory.assert_not_called()

    async def test_failed_encryption_closes_once_without_plaintext_retry(self):
        client = self.make_client()
        client.connect.side_effect = RuntimeError("synthetic private connection detail")
        factory = Mock(return_value=client)
        with self.assertRaises(RuntimeError):
            await radar.identify_metadata(confirmed_profile(), client_factory=factory)
        self.assertEqual(factory.call_count, 1)
        client.force_disconnect.assert_called_once()
        client.device_info.assert_not_called()

    async def test_explicit_plaintext_report_does_not_claim_authentication(self):
        client = self.make_client()
        profile = confirmed_profile(connection_mode="plaintext-identification-only", api_noise_psk="",
                                    plaintext_metadata_allowed=True)
        result = await radar.identify_metadata(profile, client_factory=Mock(return_value=client))
        self.assertFalse(result["peer_authenticated_by_psk"])

    async def test_missing_or_wrong_identity_stops_before_entity_listing_in_both_modes(self):
        malformed = ({"name": "synthetic-radar"},
                     {"name": "synthetic-radar", "mac_address": ""},
                     {"name": "synthetic-radar", "mac_address": "aa:bb:cc:dd:ee:00"},
                     {"mac_address": "aa:bb:cc:dd:ee:ff"},
                     {"name": "", "mac_address": "aa:bb:cc:dd:ee:ff"},
                     {"name": "other-radar", "mac_address": "aa:bb:cc:dd:ee:ff"},
                     {"name": "synthetic-radar\n", "mac_address": "aa:bb:cc:dd:ee:ff"},
                     {"name": "synthetic-radar", "mac_address": "aa:bb:cc:dd:ee:ff\n"})
        for mode in ("encrypted", "plaintext-identification-only"):
            profile = confirmed_profile() if mode == "encrypted" else confirmed_profile(
                connection_mode=mode, api_noise_psk="", plaintext_metadata_allowed=True)
            for info in malformed:
                with self.subTest(mode=mode, info=info):
                    client = self.make_client()
                    client.device_info.return_value = info
                    with self.assertRaises(ValueError):
                        await radar.identify_metadata(profile, client_factory=Mock(return_value=client))
                    client.list_entities_services.assert_not_called()
                    client.force_disconnect.assert_called_once()

    async def test_conventional_mac_and_name_forms_match_before_entity_listing(self):
        for mode in ("encrypted", "plaintext-identification-only"):
            profile = confirmed_profile() if mode == "encrypted" else confirmed_profile(
                connection_mode=mode, api_noise_psk="", plaintext_metadata_allowed=True)
            client = self.make_client()
            client.device_info.return_value = {"name": "Synthetic-RADAR", "mac_address": "AA-BB-CC-DD-EE-FF"}
            result = await radar.identify_metadata(profile, client_factory=Mock(return_value=client))
            client.list_entities_services.assert_awaited_once()
            self.assertEqual(result["device_info"]["mac_address"], "AA-BB-CC-DD-EE-FF")
            self.assertEqual(result["peer_authenticated_by_psk"], mode == "encrypted")

    async def test_nas_started_receipt_failure_prevents_contact(self):
        with patch.object(radar, "protect_runtime"), \
             patch.object(radar, "load_profile", return_value=confirmed_profile()), \
             patch.object(radar, "data_root", return_value=Path("synthetic")), \
             patch.object(radar, "require_nas_path", return_value=MagicMock()), \
             patch.object(radar, "save_json", side_effect=OSError("synthetic NAS unavailable")), \
             patch.object(radar, "identify_metadata", new_callable=AsyncMock) as contact:
            with self.assertRaises(OSError):
                await radar.identify_from_profile()
            contact.assert_not_called()


if __name__ == "__main__":
    unittest.main()
