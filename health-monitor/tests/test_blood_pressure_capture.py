"""Bounded fake-radio checks using synthetic packets and temporary fixtures."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from healthdb import blood_pressure_capture as capture
from healthdb.blood_pressure import FEATURE_UUID, MEASUREMENT_UUID, SERVICE_UUID
from healthdb.storage import StorageError


class BloodPressureCaptureTests(unittest.TestCase):
    def test_unavailable_nas_prevents_any_bluetooth_import_or_scan(self):
        with patch.object(capture, "data_root", side_effect=StorageError("synthetic NAS unavailable")):
            with self.assertRaises(StorageError):
                asyncio.run(capture.discover(1))
            with self.assertRaises(StorageError):
                asyncio.run(capture.capture(1, 1))

    def test_binary_evidence_is_exclusive_and_fsynced(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.bin"
            with patch.object(capture, "require_nas_path", side_effect=Path), patch.object(capture.os, "fsync") as sync:
                capture.preserve_bytes(path, b"\x00\xff\x7f")
                self.assertEqual(path.read_bytes(), b"\x00\xff\x7f")
                sync.assert_called_once()
                with self.assertRaises(FileExistsError):
                    capture.preserve_bytes(path, b"replacement")

    def test_normal_capture_refuses_unconfirmed_model_before_radio(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "devices" / "blood-pressure" / "profile.json"
            profile.parent.mkdir(parents=True)
            profile.write_text(json.dumps({"model": "UA-651BLE", "model_confirmed": False}))
            with patch.object(capture, "data_root", return_value=root), patch.object(capture, "require_nas_path", side_effect=Path), patch.object(capture, "require_bluetooth_nas_storage"):
                with self.assertRaisesRegex(ValueError, "physical model"):
                    asyncio.run(capture.capture(1, 1))

    def test_bond_from_another_controller_cannot_authorize_this_radio(self):
        root = Path("synthetic-root")
        old_controller, new_controller = "00:00:00:00:00:01", "00:00:00:00:00:02"
        monitor = "00:00:00:00:00:03"
        entry = Mock()
        entry.read_text.return_value = "[LongTermKey]\nKey=" + "0" * 32 + "\n"
        directory = Mock()
        directory.glob.side_effect = lambda pattern: [entry] if pattern.startswith(old_controller + "/") else []
        with patch.object(capture, "require_nas_path", side_effect=lambda path: directory if path == root / "bluetooth" else path):
            self.assertTrue(capture.bond_saved_on_nas(root, monitor, old_controller))
            self.assertFalse(capture.bond_saved_on_nas(root, monitor, new_controller))

    def test_fake_bonded_capture_preserves_raw_indication_without_clock_or_vendor_writes(self):
        raw = b"\x04\x7b\x00\x4e\x00\xff\x07\x41\x00"
        characteristics = [SimpleNamespace(uuid=MEASUREMENT_UUID, properties=["indicate"]),
                           SimpleNamespace(uuid=FEATURE_UUID, properties=["read"])]
        class Services(list):
            def get_characteristic(self, identifier):
                return next((item for item in characteristics if item.uuid == identifier), None)
        class Scanner:
            def __init__(self, detection_callback, **kwargs):
                if kwargs.get("bluez") != {"adapter": "hci3"} or "adapter" in kwargs:
                    raise AssertionError("Use Bleak's current BlueZ adapter API")
                self.callback = detection_callback
            async def __aenter__(self):
                self.callback(SimpleNamespace(address="00:00:00:00:00:01"), SimpleNamespace())
            async def __aexit__(self, *args):
                pass
        class Client:
            def __init__(self, device, disconnected_callback, **kwargs):
                if kwargs.get("bluez") != {"adapter": "hci3"} or "adapter" in kwargs:
                    raise AssertionError("Use Bleak's current BlueZ adapter API")
                self.disconnected = disconnected_callback
                self.services = Services([SimpleNamespace(uuid=SERVICE_UUID, characteristics=characteristics)])
            async def connect(self):
                pass
            async def read_gatt_char(self, identifier):
                self.assert_identifier = identifier
                return b"\x00\x00"
            async def start_notify(self, identifier, handler):
                handler(characteristics[0], raw)
                self.disconnected(self)
            async def stop_notify(self, identifier):
                pass
            async def disconnect(self):
                pass
            # Deliberately no pair/write method: this normal session cannot use it.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "devices" / "blood-pressure" / "profile.json"
            profile.parent.mkdir(parents=True)
            profile.write_text(json.dumps({"model": "UA-651BLE", "model_confirmed": True, "device_id": "synthetic-device",
                                           "manual_variant": "synthetic-manual", "address": "00:00:00:00:00:01"}))
            with patch.object(capture, "data_root", return_value=root), patch.object(capture, "require_nas_path", side_effect=Path), \
                 patch.object(capture, "require_bluetooth_nas_storage"), patch.object(capture, "bond_saved_on_nas", return_value=True) as bond, \
                 patch.object(capture, "resolve_identity", new=AsyncMock(return_value={"name": "hci3", "address": "00:00:00:00:00:02"})), \
                 patch.object(capture, "require_identity", new=AsyncMock()), \
                 patch.dict(sys.modules, {"bleak": SimpleNamespace(BleakClient=Client, BleakScanner=Scanner)}):
                result = asyncio.run(capture.capture(1, 1))
            self.assertEqual(result["status"], "capture_saved")
            paths = list((root / "devices" / "blood-pressure" / "captures").glob("*/capture.json"))
            evidence = json.loads(paths[0].read_text())
            self.assertEqual(evidence["frames"][0]["payload_hex"], raw.hex())
            self.assertEqual((paths[0].parent / "measurement-0001.bin").read_bytes(), raw)
            self.assertFalse(evidence["clock_written"])
            self.assertFalse(evidence["radio_settings_changed"])
            self.assertEqual(evidence["adapter"], "hci3")
            bond.assert_called_with(root, "00:00:00:00:00:01", "00:00:00:00:00:02")


if __name__ == "__main__":
    unittest.main()
