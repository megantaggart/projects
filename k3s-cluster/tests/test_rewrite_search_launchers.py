"""Synthetic launchers only; real addon code remains private on NAS."""
import ast
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('rewrite_search_launchers', Path(__file__).parents[1] / 'tools/rewrite_search_launchers.py')
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


class SearchLauncherTests(unittest.TestCase):
    def test_only_explicit_health_wait_is_removed_and_exec_preserved(self):
        source = 'import os\nhealth="http://127.0.0.1:9999/health"\nwhile health:\n pass\nos.environ["MODE"]="synthetic"\nos.execvp("python3",["python3","/app/example.py"])\n'
        result = tool.browser(source)
        self.assertFalse(any(isinstance(n, ast.While) for n in ast.parse(result).body))
        self.assertIn("os.environ['MODE']", result)
        self.assertIn("os.execvp('python3'", result)
        self.assertNotIn('9999', result)

    def test_unrelated_wait_or_missing_exec_fails_closed(self):
        for source in ['while True:\n pass\n', 'x="http://127.0.0.1:9999/"\nwhile x:\n pass\n']:
            with self.assertRaises(ValueError):
                tool.browser(source)

    def test_tor_retains_exec_and_uses_explicit_scoped_socks_bind(self):
        source = '#!/bin/sh\nset -eu\nuntil curl http://127.0.0.1:9999/health; do\n sleep 1\ndone\nexec tor -f /etc/tor/torrc\n'
        result = tool.tor(source)
        self.assertNotIn('until ', result)
        self.assertIn('exec tor -f /etc/tor/torrc --SocksPort "$HOMELAB_TOR_SOCKS_LISTEN"', result)
        self.assertIn('exec /usr/bin/tor ', tool.tor(source.replace('exec tor ', 'exec /usr/bin/tor ')))
        with self.assertRaises(ValueError):
            tool.tor(source.replace('127.0.0.1:9999', 'example.invalid'))


if __name__ == '__main__':
    unittest.main()
