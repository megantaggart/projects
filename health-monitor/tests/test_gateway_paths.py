"""Synthetic isolation checks for a staged replacement Bluetooth gateway."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from healthdb import gateway_paths, withings_agent


class GatewayPathsTests(TestCase):
    def test_unset_gateway_preserves_existing_reader_paths(self):
        with patch.dict(os.environ, {}, clear=True):
            root = Path('/synthetic')
            self.assertEqual(gateway_paths.withings_profile(root), root/'devices/withings-scale.json')
            self.assertEqual(gateway_paths.bluetooth_directory(root), root/'bluetooth')
            self.assertEqual(gateway_paths.bluetooth_receipt(root), root/'devices/bluetooth-storage-setup.json')

    def test_new_gateway_does_not_reuse_active_profile_or_bonds(self):
        with patch.dict(os.environ, {'HEALTHDB_GATEWAY':'replacement'}, clear=True):
            root = Path('/synthetic')
            self.assertEqual(gateway_paths.withings_profile(root), root/'devices/gateways/replacement/withings-scale.json')
            self.assertEqual(gateway_paths.bluetooth_directory(root), root/'bluetooth-gateways/replacement')
            self.assertEqual(gateway_paths.bluetooth_receipt(root), root/'devices/gateways/replacement/bluetooth-storage-setup.json')

    def test_gateway_cannot_escape_nas_directory_or_inject_environment(self):
        for invalid in ('', '../active', '/tmp', 'two words', 'a\nOther=value', 'A'):
            with self.subTest(value=invalid), patch.dict(os.environ, {'HEALTHDB_GATEWAY':invalid}, clear=True):
                with self.assertRaises(ValueError):gateway_paths.withings_profile(Path('/synthetic'))

    def test_matching_pid_from_another_host_cannot_authorize_pairing(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {'HEALTHDB_GATEWAY':'replacement'}, clear=True):
            root = Path(directory)
            path = gateway_paths.bluetooth_receipt(root);path.parent.mkdir(parents=True)
            receipt = {'status':'nas_bluetooth_storage_active','service_pid':42,'gateway':'replacement',
                       'bluez_directory':str(gateway_paths.bluetooth_directory(root))}
            path.write_text(json.dumps(receipt))
            response=SimpleNamespace(returncode=0,stdout='42\n')
            with patch.object(withings_agent,'require_nas_path',side_effect=Path), patch.object(withings_agent.subprocess,'run',return_value=response):
                withings_agent.require_pairing_storage(root)
                receipt['gateway']='active-reader';path.write_text(json.dumps(receipt))
                with self.assertRaises(RuntimeError):withings_agent.require_pairing_storage(root)
