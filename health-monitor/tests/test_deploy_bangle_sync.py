"""Synthetic code-only deployment checks; never contact a gateway or NAS."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools import deploy_bangle_sync as deploy


def functions():
    namespace = {}
    exec(deploy.FUNCTIONS + deploy.REMOTE_FUNCTIONS, namespace)
    return namespace


class BundleAndTransportTests(unittest.TestCase):
    def test_current_public_package_has_stable_fingerprint_and_compiles(self):
        files, version = deploy.bundle()
        remote = functions()
        self.assertEqual(remote['bundle_version'](dict(reversed(list(files.items())))), version)
        self.assertIn('healthdb/bangle_sync.py', files)
        self.assertEqual(len(version), 64)
        compile(deploy.worker_code(), 'synthetic-worker', 'exec')
        compile(deploy.remote_bootstrap(), 'synthetic-bootstrap', 'exec')
        self.assertLess(len(deploy.remote_bootstrap()), 4096)

    def test_code_bundle_rejects_traversal_noncode_and_missing_dependencies(self):
        files, _ = deploy.bundle()
        validate = functions()['bundle_version']
        for changed in ({**files, '../outside.py':''}, {**files, 'healthdb/private.json':'{}'},
                        {key:value for key, value in files.items() if key != 'healthdb/storage.py'}):
            with self.subTest(), self.assertRaises(ValueError):
                validate(changed)

    def test_ssh_argv_contains_no_bundle_and_only_fixed_summary_returns(self):
        payload = {'files':{'public.py':'synthetic_public_marker'}, 'version':'public', 'mode':'preflight'}
        result = subprocess.CompletedProcess([], 0,
                    stdout=b'{"status":"sync_preflight_ready","details_saved_on_nas":true}',
                    stderr=b'synthetic private diagnostic never printed')
        output = io.StringIO()
        with patch.object(deploy.subprocess, 'run', return_value=result) as run, redirect_stdout(output):
            self.assertEqual(deploy.run_remote(payload, 'synthetic-gateway.example'), 0)
        command = run.call_args.args[0]
        self.assertNotIn('synthetic_public_marker', ' '.join(command))
        sent = json.loads(run.call_args.kwargs['input'])
        self.assertEqual(sent['files'], payload['files'])
        self.assertIn('execute_sync', sent['worker'])
        self.assertNotIn('diagnostic', output.getvalue())
        self.assertEqual(json.loads(output.getvalue()), {'status':'sync_preflight_ready', 'details_saved_on_nas':True})

    def test_unexpected_remote_payload_is_never_printed(self):
        result = subprocess.CompletedProcess([], 0, stdout=b'{"status":"sync_complete","private":"synthetic-secret"}',
                                             stderr=b'synthetic-secret')
        output = io.StringIO()
        with patch.object(deploy.subprocess, 'run', return_value=result), redirect_stdout(output):
            self.assertEqual(deploy.run_remote({'mode':'once'}, 'synthetic-gateway.example'), 1)
        self.assertNotIn('synthetic-secret', output.getvalue())
        self.assertEqual(json.loads(output.getvalue())['status'], 'sync_failed')

    def test_default_cli_preflight_and_install_is_explicit(self):
        for arguments, expected in [([], 'preflight'), (['--once'], 'once'), (['--install-service'], 'install-service')]:
            with self.subTest(arguments=arguments), patch.object(deploy, 'bundle', return_value=({}, 'synthetic')), \
                    patch.object(deploy, 'run_remote', return_value=0) as run:
                self.assertEqual(deploy.main(arguments), 0)
                self.assertEqual(run.call_args.args[0]['mode'], expected)

    def test_protection_precedes_private_input_and_nas_import(self):
        worker = deploy.worker_code()
        self.assertLess(worker.index('prctl(4, 0'), worker.rindex('json.load(sys.stdin)'))
        self.assertLess(worker.index("memory.swap.max"), worker.rindex('json.load(sys.stdin)'))
        self.assertLess(deploy.APP.index('prctl(4, 0'), deploy.APP.index('request = json.load'))
        self.assertLess(deploy.SERVICE_APP.index('require_network_code(os.environ'), deploy.SERVICE_APP.index('sys.path.insert'))
        self.assertIn('--property=NoNewPrivileges=yes', deploy.remote_bootstrap())
        self.assertNotIn('sudo', deploy.remote_bootstrap())


class CodeMountGuardTests(unittest.TestCase):
    def test_actual_fd_id_selects_cifs_and_nested_local_or_ambiguous_mount_refuses(self):
        namespace = {}
        exec(deploy.NAS_CODE_GUARD, namespace)
        cifs = '12 1 0:50 / /nas rw - cifs //synthetic/share rw\n'
        local = '13 12 8:1 / /nas/code rw - ext4 /dev/synthetic rw\n'
        for actual, mountinfo, accepted in [('12', cifs + local, True), ('13', cifs + local, False),
                                           ('99', cifs + local, False), ('12', cifs + cifs, False)]:
            def read(path, **_kwargs):
                if str(path) == '/proc/self/fdinfo/19':
                    return 'mnt_id:\t' + actual + '\n'
                if str(path) == '/proc/self/mountinfo':
                    return mountinfo
                raise AssertionError('Unexpected synthetic path')
            class KernelPath:
                def __init__(self, value): self.value = str(value)
                def __str__(self): return self.value
                def __fspath__(self): return self.value
                @property
                def parts(self): return PurePosixPath(self.value).parts
                def is_absolute(self): return PurePosixPath(self.value).is_absolute()
                def read_text(self): return read(self)
            namespace['pathlib'] = SimpleNamespace(Path=KernelPath)
            with self.subTest(actual=actual, accepted=accepted), \
                    patch.object(namespace['os'], 'open', return_value=19), \
                    patch.object(namespace['os'], 'close') as close, \
                    patch.object(namespace['os'], 'O_DIRECTORY', getattr(os, 'O_DIRECTORY', 0), create=True), \
                    patch.object(namespace['os'], 'O_NOFOLLOW', getattr(os, 'O_NOFOLLOW', 0), create=True):
                if accepted:
                    self.assertEqual(str(namespace['require_network_code']('/nas/code')), '/nas/code')
                else:
                    with self.assertRaises(ValueError):
                        namespace['require_network_code']('/nas/code')
                close.assert_called_once_with(19)


class RemoteExecutionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='synthetic-bangle-deploy-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / 'home'
        self.namespace = functions()
        self.namespace['runtime'] = Mock(return_value=('/home/megan/venv/bin/python', 'synthetic-pi'))
        self.linger = True
        self.timeout = self.bad_verify = self.foreign_unit = False
        self.commands = []
        self.uid = self.root.stat().st_uid
        self.unit = self.home / '.config/systemd/user' / deploy.SERVICE
        fake_pwd = SimpleNamespace(getpwuid=lambda uid:SimpleNamespace(pw_name='megan'))
        for guard in [patch.dict(sys.modules, {'pwd':fake_pwd}),
                      patch.object(os, 'geteuid', return_value=self.uid, create=True),
                      patch.object(Path, 'home', return_value=self.home),
                      patch.object(subprocess, 'run', side_effect=self.run_command)]:
            guard.start(); self.addCleanup(guard.stop)
        self.files = {name:'' for name in self.namespace['REQUIRED']}
        self.files['healthdb/storage.py'] = ('from pathlib import Path\n'
            'def data_root(): return Path(' + repr(str(self.root / 'nas')) + ')\n'
            'def require_nas_path(path): return Path(path)\n')

    def payload(self, mode):
        return {'files':self.files, 'version':self.namespace['bundle_version'](self.files), 'mode':mode}

    def execute(self, mode):
        return self.namespace['execute_sync'](self.payload(mode), deploy.APP, deploy.SERVICE_APP)

    def run_command(self, command, **options):
        self.commands.append((command, options))
        stdout, code = b'', 0
        if command[0] == '/home/megan/venv/bin/python':
            mode = json.loads(options['input'])['mode']
            if mode == 'once' and self.timeout:
                raise subprocess.TimeoutExpired(command, options['timeout'], output=b'synthetic private reply',
                                                stderr=b'synthetic private error')
            result = {'status':'sync_complete' if mode == 'once' else 'sync_preflight_ready', 'details_saved_on_nas':True}
            if mode == 'once': result.update(files_imported=2, files_acknowledged=2, loss_review_required=getattr(self, 'loss_latch', False))
            stdout = json.dumps(result).encode()
        elif command[0] == 'loginctl':
            stdout = b'yes\n' if self.linger else b'no\n'
        elif command[0] == 'systemd-analyze':
            self.assertFalse(self.unit.exists(), 'Verify public unit before installing it')
        elif command[:3] == ['systemctl', '--user', 'show']:
            if 'MainPID' not in command:
                stdout = (b'ActiveState=inactive\nUnitFileState=disabled\nLoadState=not-found\nFragmentPath=\n'
                          if not self.foreign_unit else b'LoadState=loaded\nFragmentPath=/usr/lib/systemd/user/foreign.service\n')
            else:
                code_dir = self.root / 'nas/collectors/bangle' / self.namespace['bundle_version'](self.files)
                properties = {'ActiveState':'active', 'MainPID':'42', 'UnitFileState':'enabled',
                    'Environment':'PYTHONPATH=' + str(code_dir) + ' HEALTHDB_GATEWAY=synthetic-pi',
                    'MemorySwapMax':'1' if self.bad_verify else '0', 'MemoryMax':'268435456',
                    'LimitCORE':'0', 'NoNewPrivileges':'yes', 'StandardOutput':'null', 'StandardError':'null'}
                properties.update(FragmentPath=str(self.unit), DropInPaths='')
                stdout = '\n'.join(key + '=' + value for key, value in properties.items()).encode()
        return subprocess.CompletedProcess(command, code, stdout=stdout, stderr=b'')

    def test_preflight_stages_immutable_code_and_never_installs_or_starts_service(self):
        summary, code = self.execute('preflight')
        self.assertEqual(code, 0)
        self.assertEqual(summary, {'status':'sync_preflight_ready', 'details_saved_on_nas':True})
        self.assertFalse(self.unit.exists())
        self.assertTrue(all(command[0] == '/home/megan/venv/bin/python' for command, _ in self.commands))
        directory = self.root / 'nas/collectors/bangle' / self.payload('preflight')['version']
        self.assertEqual((directory / 'healthdb/storage.py').read_text(), self.files['healthdb/storage.py'])
        self.execute('preflight')
        (directory / 'healthdb/storage.py').write_text('synthetic changed source')
        with self.assertRaises(ValueError):
            self.execute('preflight')

    def test_wrong_fingerprint_and_failed_nas_guard_never_launch_application(self):
        payload = self.payload('once'); payload['version'] = '0' * 64
        with self.assertRaises(ValueError):
            self.namespace['execute_sync'](payload, deploy.APP, deploy.SERVICE_APP)
        self.assertEqual(self.commands, [])
        self.files['healthdb/storage.py'] = 'def data_root(): raise RuntimeError("Synthetic NAS absent")\ndef require_nas_path(path): return path\n'
        with self.assertRaises(RuntimeError): self.execute('once')
        self.assertEqual(self.commands, [])
        self.assertFalse(self.unit.exists())

    def test_once_projects_counts_away_and_timeout_keeps_raw_output_only_under_nas(self):
        summary, code = self.execute('once')
        self.assertEqual(code, 0)
        self.assertEqual(set(summary), {'status', 'details_saved_on_nas'})
        self.assertEqual(summary['status'], 'sync_complete')
        self.assertEqual(self.commands[-1][1]['timeout'], 180)
        self.timeout = True
        summary, code = self.execute('once')
        self.assertEqual(code, 1)
        self.assertEqual(summary, {'status':'sync_timeout', 'details_saved_on_nas':True})
        logs = list((self.root / 'nas/devices/bangle2/deployments').glob('*/once.stderr.log'))
        self.assertTrue(any(path.read_bytes() == b'synthetic private error' for path in logs))
        self.assertNotIn('private', json.dumps(summary))

    def test_loss_review_latch_is_typed_and_kept_in_nas_evidence(self):
        for value in (False, True):
            self.loss_latch = value
            summary, code = self.execute('once')
            self.assertEqual(code, 0)
            self.assertEqual(summary, {'status':'sync_complete', 'details_saved_on_nas':True})
        self.loss_latch = 'unexpected'
        summary, code = self.execute('once')
        self.assertEqual(code, 1)
        self.assertEqual(summary['status'], 'sync_failed')

    def test_linger_off_refuses_install_without_changing_linger_or_user_service(self):
        self.linger = False
        summary, code = self.execute('install-service')
        self.assertEqual(code, 1)
        self.assertEqual(summary['status'], 'sync_linger_required')
        self.assertFalse(self.unit.exists())
        self.assertEqual([command[0] for command, _ in self.commands], ['loginctl'])

    @unittest.skipUnless(os.name == 'posix', 'Actual service paths are Linux')
    def test_foreign_loaded_unit_refuses_before_local_publication_or_service_mutation(self):
        self.foreign_unit = True
        summary, code = self.execute('install-service')
        self.assertEqual((summary['status'], code), ('sync_failed', 1))
        self.assertFalse(self.unit.exists())
        self.assertTrue(all(not (command[0] == 'systemctl' and 'show' not in command)
                            for command, _ in self.commands))

    @unittest.skipUnless(os.name == 'posix', 'Actual service paths are Linux; rendering is tested separately')
    def test_explicit_service_install_verifies_linger_unit_and_live_protections(self):
        summary, code = self.execute('install-service')
        self.assertEqual((summary['status'], code), ('sync_service_installed', 0))
        text = self.unit.read_text()
        for value in ['MemorySwapMax=0', 'MemoryMax=256M', 'LimitCORE=0', 'NoNewPrivileges=yes',
                      'StandardOutput=null', 'StandardError=null', 'TimeoutStopSec=35s', 'WantedBy=default.target']:
            self.assertIn(value, text)
        self.assertEqual(self.unit.stat().st_mode & 0o777, 0o600)
        self.assertNotIn('withings.service', text)
        self.assertEqual(sum(command[0] == 'loginctl' for command, _ in self.commands), 2)
        self.assertIn(['systemctl', '--user', 'enable', deploy.SERVICE], [command for command, _ in self.commands])

    @unittest.skipUnless(os.name == 'posix', 'Actual service paths are Linux; refusal rendering is portable')
    def test_live_protection_failure_removes_only_new_managed_service(self):
        self.bad_verify = True
        summary, code = self.execute('install-service')
        self.assertEqual((summary['status'], code), ('sync_failed', 1))
        self.assertFalse(self.unit.exists())
        commands = [command for command, _ in self.commands]
        self.assertIn(['systemctl', '--user', 'stop', deploy.SERVICE], commands)
        self.assertIn(['systemctl', '--user', 'disable', deploy.SERVICE], commands)
        self.assertTrue(all('health-monitor-withings.service' not in command for command in commands))


class ServiceRenderingTests(unittest.TestCase):
    def test_service_is_ordinary_user_and_network_guarded_with_no_local_payload(self):
        namespace = functions()
        text = namespace['render_service']('/home/megan/venv/bin/python', 'synthetic-pi',
                                           '/mnt/nas/Health/health-monitor/collectors/bangle/' + 'a' * 64,
                                           deploy.SERVICE_APP)
        self.assertIn('Environment="HEALTHDB_GATEWAY=synthetic-pi"', text)
        self.assertIn('Environment="PYTHONPATH=/mnt/nas/', text)
        self.assertIn('require_network_code', text)
        self.assertNotIn('User=root', text)
        self.assertNotIn('sudo', text)
        self.assertNotIn('profile.json', text)
        for value in ['/usr/bin/python3', '/home/megan/venv/../other/python']:
            with self.assertRaises(ValueError):
                namespace['render_service'](value, 'synthetic-pi', '/nas/code', deploy.SERVICE_APP)


if __name__ == '__main__':
    unittest.main()
