"""Synthetic framing checks for passwordless and password-required SSH sudo."""
from pathlib import Path
import runpy
from subprocess import CompletedProcess
from unittest import TestCase


class SudoTransportTests(TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / 'tools/deploy_withings_collector.py'
        source = runpy.run_path(str(path))['SUDO_INPUT']
        namespace = {'__name__':'synthetic_transport_test'}
        exec(compile(source, 'sudo-input-test', 'exec'), namespace)
        cls.run_privileged = staticmethod(namespace['run_privileged'])

    def exercise(self, returncodes):
        calls = []
        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            return CompletedProcess(command, returncodes[len(calls)-1], b'{"status":"synthetic"}', b'')
        result = self.run_privileged('SYNTHETIC_PROGRAM', b'{"data":"synthetic"}',
                                     b'synthetic-password', run=fake_run)
        return calls, result

    def test_passwordless_or_cached_sudo_receives_json_without_password_prefix(self):
        calls, result = self.exercise([0, 0])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], ['sudo', '-n', 'true'])
        self.assertEqual(calls[1][0], ['sudo', '-n', 'python3', '-c', 'SYNTHETIC_PROGRAM'])
        self.assertEqual(calls[1][1]['input'], b'{"data":"synthetic"}')
        self.assertEqual(result.returncode, 0)

    def test_password_authentication_and_program_payload_use_separate_inputs(self):
        calls, result = self.exercise([1, 0, 0])
        self.assertEqual(calls[1][0], ['sudo', '-S', '-p', '', '-v'])
        self.assertEqual(calls[1][1]['input'], b'synthetic-password\n')
        self.assertEqual(calls[2][1]['input'], b'{"data":"synthetic"}')
        self.assertEqual(result.returncode, 0)

    def test_failed_authentication_never_starts_privileged_program(self):
        calls, result = self.exercise([1, 1])
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b'{"status": "sudo_authentication_failed"}\n')

    def test_password_with_embedded_newline_is_rejected_before_sudo(self):
        def unexpected(*args, **kwargs):
            self.fail('sudo must not be run for an invalid password frame')
        with self.assertRaises(ValueError):
            self.run_privileged('SYNTHETIC_PROGRAM', b'{}', b'first\nsecond', run=unexpected)
