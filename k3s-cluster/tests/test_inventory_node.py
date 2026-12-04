"""Root-device selection never guesses from the first detected disk."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('node_inventory', Path(__file__).resolve().parents[1] / 'tools/inventory_node.py')
inventory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inventory)


class RootDiskTests(unittest.TestCase):
    def test_unused_usb_and_data_drives_are_not_selected(self):
        root = {'type': 'disk', 'path': '/dev/sda', 'children': [
            {'type': 'part', 'mountpoints': ['/'], 'path': '/dev/sda2'}]}
        unrelated = {'type': 'disk', 'path': '/dev/sdb', 'tran': 'usb', 'mountpoints': ['/backup']}
        self.assertEqual(inventory.root_disks([unrelated, root]), [root])

    def test_lvm_graph_selects_all_actual_ancestors_once(self):
        logical = {'type': 'lvm', 'path': '/dev/mapper/root', 'mountpoints': ['/']}
        first = {'type': 'disk', 'path': '/dev/sda', 'children': [logical, logical]}
        second = {'type': 'disk', 'path': '/dev/sdb', 'children': [logical]}
        self.assertEqual(inventory.root_disks([first, second]), [first, second])

    def test_no_disk_root_mapping_has_no_guessed_fallback(self):
        self.assertEqual(inventory.root_disks([{'type': 'disk', 'path': '/dev/sda'}]), [])


if __name__ == '__main__':
    unittest.main()
