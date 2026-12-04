"""Installed Ubuntu LTS updates stay bounded to approved release pockets."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('os_updates_policy', Path(__file__).resolve().parents[1] / 'tools/os_updates.py')
updates = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updates)


class UpdatePolicyTests(unittest.TestCase):
    def test_resolute_updates_preserve_security_defaults_and_controlled_reboots(self):
        result = updates.policy('ubuntu', 'resolute')
        self.assertIn('origin=Ubuntu,archive=resolute-updates', result)
        self.assertNotIn('noble-updates', result)
        self.assertIn('Unattended-Upgrade::Automatic-Reboot "false"', result)
        self.assertIn('"^k3s"', result)
        self.assertIn('"^containerd"', result)

    def test_uninspected_releases_still_require_review(self):
        for system, codename in (('ubuntu', 'future'), ('debian', 'resolute')):
            with self.subTest(system=system, codename=codename):
                with self.assertRaises(ValueError):
                    updates.policy(system, codename)


if __name__ == '__main__':
    unittest.main()
