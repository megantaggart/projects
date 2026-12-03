from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from qbittorrent_host_wrapper import without_inner_vpn_wait

class HostWrapper(unittest.TestCase):
    def test_removes_only_proved_inner_health_wait(self):
        before = '#!/bin/sh\nset -eu\numask 002\n'
        after = '\nexec "$@"\n'
        source = before + 'while ! curl -fsS http://127.0.0.1:9999/health >/dev/null; do\n  echo "Waiting for VPN"\n  sleep 1\ndone\n' + after
        result = without_inner_vpn_wait(source)
        self.assertTrue(result.startswith(before))
        self.assertTrue(result.endswith(after))
        self.assertNotIn('curl', result)
    def test_unrelated_or_effectful_waits_are_not_removed(self):
        for endpoint, body in [('http://127.0.0.1:8080/', 'sleep 1'), ('http://127.0.0.1:9999/health', 'touch /config/example')]:
            source = f'#!/bin/sh\nwhile ! curl {endpoint}; do\n{body}\ndone\nexec "$@"\n'
            with self.assertRaises(ValueError):without_inner_vpn_wait(source)
    def test_inspected_absolute_image_entrypoint_is_preserved(self):
        final = 'exec /entrypoint.sh "$@"\n'
        source = '#!/bin/sh\nwhile ! curl http://localhost:8000/health; do\nsleep 1\ndone\n' + final
        self.assertTrue(without_inner_vpn_wait(source).endswith(final))
        with self.assertRaises(ValueError):without_inner_vpn_wait(source.replace('/entrypoint.sh', '/tmp/../entrypoint.sh'))
