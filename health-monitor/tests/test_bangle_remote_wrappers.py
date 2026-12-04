"""Synthetic workstation routing, runtime selection and privacy regressions."""

import contextlib
import io
import json
import subprocess
import unittest
from unittest.mock import Mock, patch

from tools import bangle_remote, check_bangle, install_bangle_remote


class CollectorRuntimeTests(unittest.TestCase):
    def setUp(self):
        namespace = {}
        exec(bangle_remote.FUNCTIONS, namespace)
        self.validate = namespace['validate_runtime']
        self.interpreter = '/home/megan/new-reader/.venv/bin/python'
        self.properties = {
            'User': 'megan', 'ActiveState': 'active', 'MainPID': '123',
            'Environment': ('PYTHONPATH=/mnt/nas/Health/health-monitor/collectors/withings/synthetic '
                            'HEALTHDB_GATEWAY=k3s-cp-03 PYTHONDONTWRITEBYTECODE=1'),
            'ExecStart': ('{ path=' + self.interpreter + ' ; argv[]=' + self.interpreter
                          + ' -m healthdb.withings_collector ; ignore_errors=no ; '
                            'start_time=[synthetic] ; stop_time=[n/a] ; pid=123 ; '
                            'code=(null) ; status=0/0 }'),
        }

    def validate_properties(self, **changes):
        return self.validate(dict(self.properties, **changes), 1000, 1000,
                             lambda path: path == self.interpreter)

    def test_uses_actual_active_collector_interpreter_and_gateway(self):
        executable = Mock(return_value=True)
        self.assertEqual(self.validate(self.properties, 1000, 1000, executable),
                         (self.interpreter, 'k3s-cp-03'))
        executable.assert_called_once_with(self.interpreter)

    def test_root_or_different_service_account_is_rejected(self):
        for current, account, user in ((0, 0, 'root'), (0, 1000, 'megan'),
                                       (1000, 0, 'root'), (1001, 1000, 'megan')):
            with self.subTest(current=current, account=account, user=user):
                with self.assertRaises(ValueError):
                    self.validate(dict(self.properties, User=user), current, account,
                                  lambda path: True)

    def test_inactive_or_missing_process_is_rejected(self):
        for changes in ({'ActiveState': 'inactive'}, {'ActiveState': 'failed'},
                        {'MainPID': '0'}, {'MainPID': ''}, {'MainPID': 'not-a-pid'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.validate_properties(**changes)

    def test_missing_or_invalid_gateway_is_rejected(self):
        for environment in ('PYTHONPATH=/synthetic', 'HEALTHDB_GATEWAY=',
                            'HEALTHDB_GATEWAY=../../other',
                            'HEALTHDB_GATEWAY="two words"',
                            'HEALTHDB_GATEWAY=K3S-CP-03',
                            'HEALTHDB_GATEWAY=first HEALTHDB_GATEWAY=second'):
            with self.subTest(environment=environment), self.assertRaises(ValueError):
                self.validate_properties(Environment=environment)

    def test_unexpected_collector_command_is_rejected(self):
        valid = self.properties['ExecStart']
        for command in ('', valid.replace('healthdb.withings_collector', 'healthdb.other'),
                        valid.replace(' -m healthdb.withings_collector',
                                      ' -m healthdb.withings_collector --unexpected'),
                        valid.replace('argv[]=' + self.interpreter,
                                      'argv[]=/usr/bin/python3'),
                        valid + ' { path=/usr/bin/other ; argv[]=/usr/bin/other ; status=0 }'):
            with self.subTest(command=command), self.assertRaises(ValueError):
                self.validate_properties(ExecStart=command)

    def test_unavailable_interpreter_is_rejected(self):
        with self.assertRaises(ValueError):
            self.validate(self.properties, 1000, 1000, lambda path: False)


class ProtectedRemoteProgramTests(unittest.TestCase):
    def setUp(self):
        self.functions = {}
        exec(bangle_remote.FUNCTIONS, self.functions)

    def test_generated_programs_compile_and_guard_private_input_first(self):
        for kind in ('check', 'install'):
            worker = bangle_remote.worker_code(kind)
            bootstrap = bangle_remote.remote_bootstrap(kind)
            compile(worker, 'synthetic-worker', 'exec')
            compile(bootstrap, 'synthetic-bootstrap', 'exec')
            self.assertTrue(worker.startswith(bangle_remote.GUARD))
            self.assertLess(worker.index(bangle_remote.GUARD),
                            worker.index('execute(json.load(sys.stdin)'))
        compile(bangle_remote.APP, 'synthetic-app', 'exec')
        self.assertTrue(bangle_remote.APP.startswith(bangle_remote.GUARD))
        self.assertLess(bangle_remote.APP.index(bangle_remote.GUARD),
                        bangle_remote.APP.index('request = json.load(sys.stdin)'))
        self.assertIn("[interpreter, '-I', '-c', app]", bangle_remote.FUNCTIONS)
        self.assertIn("os.environ['HEALTHDB_GATEWAY'] = request['gateway']", bangle_remote.APP)

    def test_remote_checker_rejects_unsafe_modes_duplicates_and_deadlines(self):
        validate = self.functions['checker_arguments']
        for payload in ({'arguments': ['--pair'], 'timeout': 300},
                        {'arguments': ['--discover', '--capture'], 'timeout': 300},
                        {'arguments': ['--export-backlog'], 'timeout': 300},
                        {'arguments': ['--capture', '--capture'], 'timeout': 300},
                        {'arguments': ['--scan-seconds', '1', '--scan-seconds', '2'], 'timeout': 300},
                        {'arguments': [], 'timeout': True},
                        {'arguments': [], 'timeout': 1},
                        {'arguments': [], 'timeout': 3001}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                validate(payload)

    def test_remote_checker_accepts_sufficient_explicit_capture_deadline(self):
        arguments = ['--scan-seconds', '15', '--capture-seconds', '720',
                     '--reconnects', '1', '--capture']
        self.assertEqual(self.functions['checker_arguments']({'arguments': arguments, 'timeout': 1680}),
                         (arguments, 1680))


class WorkstationRoutingTests(unittest.TestCase):
    @staticmethod
    def completion(status, *, returncode=0, stdout=None, stderr=b''):
        if stdout is None:
            stdout = json.dumps({'status': status, 'details_saved_on_nas': True}).encode()
        return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)

    def invoke(self, wrapper, arguments, completion):
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(wrapper.subprocess, 'run', return_value=completion) as run, \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            result = wrapper.main(arguments)
        return result, run, output.getvalue(), errors.getvalue()

    def test_defaults_route_to_current_gateway_and_ship_gateway_paths(self):
        for wrapper, success, gateway_file in (
                (check_bangle, 'preflight_ready', 'gateway_paths.py'),
                (install_bangle_remote, 'install_plan_prepared', 'healthdb/gateway_paths.py')):
            with self.subTest(wrapper=wrapper.__name__):
                result, run, _, _ = self.invoke(wrapper, [], self.completion(success))
                self.assertEqual(result, 0)
                run.assert_called_once()
                command = run.call_args.args[0]
                self.assertIn('megan@k3s-cp-03.home.arpa', command)
                self.assertNotIn('megan@shackubu.home.arpa', command)
                payload = json.loads(run.call_args.kwargs['input'])
                self.assertIn(gateway_file, payload['files'])
                self.assertEqual(bangle_remote.DEFAULT_HOST, 'k3s-cp-03.home.arpa')
                if wrapper is install_bangle_remote:
                    self.assertEqual(set(payload), {'files', 'mode'})
                    self.assertEqual(payload['mode'], 'plan')
                else:
                    self.assertEqual(set(payload), {'files', 'arguments', 'timeout'})
                    self.assertTrue({'--pair', '--install', '--discover', '--capture',
                                     '--prepare-profile', '--export-backlog'}.isdisjoint(payload['arguments']))
                    self.assertGreater(run.call_args.kwargs['timeout'], payload['timeout'])

    def test_installer_only_sends_the_explicitly_selected_action(self):
        for action, status in (('pair', 'authenticated_pairing_saved_on_nas'),
                               ('install', 'installed_verified_not_started')):
            with self.subTest(action=action):
                result, run, _, _ = self.invoke(install_bangle_remote, ['--' + action],
                                               self.completion(status))
                self.assertEqual(result, 0)
                self.assertEqual(json.loads(run.call_args.kwargs['input'])['mode'], action)

    def test_checker_only_sends_explicit_discovery_or_capture_actions(self):
        for arguments, status in ((['--discover'], 'discovery_saved'),
                                  (['--capture', '--export-backlog'], 'capture_saved')):
            with self.subTest(arguments=arguments):
                result, run, _, _ = self.invoke(check_bangle, arguments, self.completion(status))
                self.assertEqual(result, 0)
                sent = json.loads(run.call_args.kwargs['input'])['arguments']
                actions = {'--discover', '--capture', '--export-backlog', '--prepare-profile'}
                self.assertEqual(actions.intersection(sent), set(arguments))

    def test_private_remote_output_is_never_echoed_on_failure(self):
        private = 'SYNTHETIC_PRIVATE_REMOTE_PAYLOAD'
        for wrapper, failure in ((check_bangle, 'check_failed'),
                                 (install_bangle_remote, 'install_check_failed')):
            for raw in (private.encode(), json.dumps({'status': private,
                                                     'details_saved_on_nas': True}).encode(),
                        json.dumps({'status': failure, 'details_saved_on_nas': True,
                                    'raw': private}).encode(),
                        json.dumps({'status': failure,
                                    'details_saved_on_nas': private}).encode()):
                with self.subTest(wrapper=wrapper.__name__, raw=raw):
                    result, _, output, errors = self.invoke(
                        wrapper, [], self.completion(failure, returncode=1, stdout=raw,
                                                   stderr=private.encode()))
                    self.assertEqual(result, 1)
                    self.assertEqual(json.loads(output), {'status': failure,
                                                         'details_saved_on_nas': False})
                    self.assertNotIn(private, output + errors)

    def test_ssh_timeout_returns_only_fixed_failure_summary(self):
        private = b'SYNTHETIC_PRIVATE_TIMEOUT_PAYLOAD'
        for wrapper, failure in ((check_bangle, 'check_failed'),
                                 (install_bangle_remote, 'install_check_failed')):
            with self.subTest(wrapper=wrapper.__name__):
                output, errors = io.StringIO(), io.StringIO()
                timeout = subprocess.TimeoutExpired('synthetic ssh', 1, output=private, stderr=private)
                with patch.object(wrapper.subprocess, 'run', side_effect=timeout), \
                        contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                    self.assertEqual(wrapper.main([]), 1)
                self.assertEqual(json.loads(output.getvalue()),
                                 {'status': failure, 'details_saved_on_nas': False})
                self.assertNotIn(private.decode(), output.getvalue() + errors.getvalue())

    def test_invalid_cli_modes_and_limits_fail_before_ssh(self):
        for wrapper, arguments in (
                (install_bangle_remote, ['--pair', '--install']),
                (install_bangle_remote, ['--unknown']),
                (check_bangle, ['--discover', '--capture']),
                (check_bangle, ['--export-backlog']),
                (check_bangle, ['--capture-seconds', '0']),
                (check_bangle, ['--capture-seconds', '1201']),
                (check_bangle, ['--reconnects', '2'])):
            with self.subTest(wrapper=wrapper.__name__, arguments=arguments):
                with patch.object(wrapper.subprocess, 'run') as run, \
                        contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        wrapper.main(arguments)
                run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
