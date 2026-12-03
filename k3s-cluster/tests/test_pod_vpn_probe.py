"""Synthetic packet checks: unrelated DNS traffic must not prove UDP egress."""
import importlib.util
from pathlib import Path
import struct
import unittest

spec = importlib.util.spec_from_file_location('pod_vpn_probe', Path(__file__).parents[1] / 'tools/pod_vpn_probe.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class PodVPNProbeTests(unittest.TestCase):
    def packet(self, ident=42, flags=0x8180, questions=1, answers=1, question=None):
        return struct.pack('!HHHHHH', ident, flags, questions, answers, 0, 0) + (probe.QUESTION if question is None else question)

    def test_matching_successful_response_is_accepted(self):
        self.assertTrue(probe.valid_dns_response(self.packet(), 42))

    def test_unrelated_error_truncated_or_question_packets_cannot_pass(self):
        for packet in [b'', self.packet(ident=43), self.packet(flags=0x0100),
                       self.packet(flags=0x8183), self.packet(flags=0x8380),
                       self.packet(questions=0), self.packet(answers=0),
                       self.packet(question=b'\x07invalid\x03com\x00\x00\x01\x00\x01')]:
            with self.subTest(packet=packet):
                self.assertFalse(probe.valid_dns_response(packet, 42))


if __name__ == '__main__':
    unittest.main()
