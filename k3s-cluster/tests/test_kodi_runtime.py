"""Synthetic mount/display checks; no network, service or device operations."""
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

spec = importlib.util.spec_from_file_location('kodi_runtime', Path(__file__).parents[1] / 'tools/kodi_runtime.py')
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


class KodiGuardTests(unittest.TestCase):
    def test_local_fallback_is_never_media_ready(self):
        self.assertFalse(runtime.valid_mount({'filesystems': [
            {'target': '/mnt/media', 'fstype': 'ext4', 'options': 'ro'}]}, '/mnt/media'))

    def test_parent_mount_is_not_the_expected_share(self):
        self.assertFalse(runtime.valid_mount({'filesystems': [
            {'target': '/', 'fstype': 'cifs', 'options': 'ro'}]}, '/mnt/media'))

    def test_writable_network_mount_is_rejected(self):
        self.assertFalse(runtime.valid_mount({'filesystems': [
            {'target': '/mnt/media', 'fstype': 'cifs', 'options': 'rw,soft'}]}, '/mnt/media'))

    def test_correct_readonly_network_mount_is_accepted(self):
        self.assertTrue(runtime.valid_mount({'filesystems': [
            {'target': '/mnt/media', 'fstype': 'cifs', 'options': 'ro,soft'}]}, '/mnt/media'))

    def test_disconnected_display_is_not_faked(self):
        with TemporaryDirectory() as directory:
            root = Path(directory); connector = root / 'card1-HDMI-A-1'; connector.mkdir()
            status = connector / 'status'; status.write_text('disconnected\n')
            self.assertFalse(runtime.display_connected(root))
            status.write_text('connected\n')
            self.assertTrue(runtime.display_connected(root))


if __name__ == '__main__':
    unittest.main()
