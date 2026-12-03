"""Synthetic command results; no actual service, time or NAS operations."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest

spec = importlib.util.spec_from_file_location('status_probe', Path(__file__).parents[1] / 'tools/status_probe.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class StatusProbeTests(unittest.TestCase):
    def test_unsynchronised_clock_is_unhealthy(self):
        result = SimpleNamespace(returncode=0, stdout='Stratum : 0\nLeap status : Not synchronised\n')
        self.assertFalse(probe.check({'kind': 'clock'}, run=lambda *_a, **_k: result))

    def test_synchronised_clock_is_healthy(self):
        result = SimpleNamespace(returncode=0, stdout='Stratum : 2\nLeap status : Normal\n')
        self.assertTrue(probe.check({'kind': 'clock'}, run=lambda *_a, **_k: result))

    def test_inactive_service_is_unhealthy(self):
        self.assertFalse(probe.check({'kind': 'service', 'unit': 'synthetic.service'},
                                     run=lambda *_a, **_k: SimpleNamespace(returncode=3)))

    def test_arbitrary_commands_are_rejected(self):
        with self.assertRaises(ValueError):
            probe.check({'kind': 'service', 'unit': 'synthetic.service; reboot'})
        with self.assertRaises(ValueError):
            probe.check({'kind': 'shell', 'command': 'reboot'})


if __name__ == '__main__':
    unittest.main()
