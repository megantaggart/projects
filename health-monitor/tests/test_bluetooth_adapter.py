"""Synthetic hotplug, renumbering, fail-closed selection and bond-isolation tests."""

from pathlib import Path
import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, IsolatedAsyncioTestCase, skipIf
from unittest.mock import patch, AsyncMock

from healthdb.bluetooth_adapter import choose_adapter
from healthdb.bluetooth_adapter import require_identity
from healthdb.withings_agent import bond_saved_on_nas
from healthdb.withings_recovery import other_connections


class AdapterTests(TestCase):
    def test_controller_identity_survives_hci_renumbering(self):
        profile={'adapter_controller_address':'00:00:00:00:00:02'}
        adapters=[{'name':'hci0','address':'00:00:00:00:00:01'},{'name':'hci2','address':'00:00:00:00:00:02'}]
        self.assertEqual(choose_adapter(adapters,profile),'hci2')
        with self.assertRaises(RuntimeError):choose_adapter(adapters[:1],profile)
        with self.assertRaises(RuntimeError):choose_adapter(adapters+[adapters[-1]],profile)

    def test_legacy_default_is_preserved_and_adapter_path_is_validated(self):
        self.assertEqual(choose_adapter([],{}),'hci0')
        with self.assertRaises(ValueError):choose_adapter([],{'adapter':'../../hci0'})
        with self.assertRaises(ValueError):choose_adapter([],{'adapter_controller_address':'not-an-address'})

    @skipIf(os.name == 'nt', 'BlueZ MAC-address directory names require a POSIX filesystem')
    def test_old_radio_bond_cannot_authorize_setup_on_new_radio(self):
        with TemporaryDirectory() as directory:
            root=Path(directory);old='00:00:00:00:00:01';new='00:00:00:00:00:02';scale='00:00:00:00:00:03'
            path=root/'bluetooth'/old/scale/'info';path.parent.mkdir(parents=True)
            path.write_text('[LongTermKey]\nKey='+'0'*32+'\n')
            with patch('healthdb.withings_agent.require_nas_path',side_effect=Path):
                self.assertTrue(bond_saved_on_nas(root,scale,old))
                self.assertFalse(bond_saved_on_nas(root,scale,new))

    def test_recovery_guards_only_the_selected_radio(self):
        connected={'org.bluez.Device1':{'Connected':SimpleNamespace(value=True)}}
        target='/org/bluez/hci1/dev_00_00_00_00_00_03'
        other='/org/bluez/hci1/dev_00_00_00_00_00_04'
        managed={'/org/bluez/hci0/dev_00_00_00_00_00_01':connected,other:connected,target:connected}
        self.assertEqual(other_connections(managed,target),[other])


class HotplugTests(IsolatedAsyncioTestCase):
    async def test_reused_index_cannot_authorize_mutation_of_another_radio(self):
        with patch('healthdb.bluetooth_adapter.resolve_identity',new=AsyncMock(return_value={'name':'hci1','address':'00:00:00:00:00:02'})):
            with self.assertRaises(RuntimeError):
                await require_identity('hci1','00:00:00:00:00:01')
