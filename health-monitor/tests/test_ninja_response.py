"""Synthetic invocation policy tests; no compiler, device or private files."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from tools.ninja_response import keep_response_files


class NinjaResponseTests(unittest.TestCase):
    def test_only_exact_ninja_changes_and_all_other_arguments_are_preserved(self):
        with tempfile.TemporaryDirectory(prefix='synthetic-ninja-policy-') as temporary:
            root = Path(temporary); ninja = root / 'ninja'; ninja.write_bytes(b'synthetic tool')
            foreign = root / 'foreign-ninja'; foreign.write_bytes(b'other synthetic tool')
            original = mock.Mock(return_value=7); module = SimpleNamespace(run_build_tool=original)
            environment, log = {'PUBLIC': 'synthetic'}, root / 'synthetic.log'
            command = [str(ninja), '-j', '4', 'all', 'size']
            with keep_response_files(module, ninja) as evidence:
                self.assertEqual(module.run_build_tool(command, 'positional', cwd=root,
                                 env=environment, log_path=log, progress=True), 7)
                original.assert_called_once_with([str(ninja), '-d', 'keeprsp', '-j', '4', 'all', 'size'],
                                 'positional', cwd=root, env=environment, log_path=log, progress=True)
                self.assertEqual(command, [str(ninja), '-j', '4', 'all', 'size'])
                foreign_command = [str(foreign), '--version']
                module.run_build_tool(foreign_command, env=environment)
                self.assertIs(original.call_args.args[0], foreign_command)
                self.assertEqual(evidence['ninja_calls_modified'], 1)
            self.assertIs(module.run_build_tool, original)

    def test_wrapper_is_restored_after_failed_invocation(self):
        with tempfile.TemporaryDirectory(prefix='synthetic-ninja-failure-') as temporary:
            ninja = Path(temporary) / 'ninja'; ninja.write_bytes(b'synthetic tool')
            original = mock.Mock(side_effect=OSError('synthetic filesystem failure'))
            module = SimpleNamespace(run_build_tool=original)
            with self.assertRaises(OSError):
                with keep_response_files(module, ninja): module.run_build_tool([str(ninja), 'all'])
            self.assertIs(module.run_build_tool, original)


if __name__ == '__main__': unittest.main()
