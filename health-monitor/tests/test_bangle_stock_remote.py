"""Synthetic protected transport checks. No SSH, NAS or watch is contacted."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from healthdb import bangle_stock as stock
from tools import bangle_stock_remote as remote


def functions():
    namespace = {}
    exec(remote.FUNCTIONS + remote.REMOTE_FUNCTIONS, namespace)
    return namespace


class StockRemoteTests(unittest.TestCase):
    def test_bundle_is_exact_public_python_and_fingerprint_is_order_independent(self):
        files, version = remote.bundle()
        namespace = functions()
        self.assertEqual(set(files), namespace['REQUIRED'])
        self.assertEqual(namespace['bundle_version'](dict(reversed(list(files.items())))), version)
        self.assertEqual(len(version), 64)
        self.assertEqual(remote.STATUSES, stock.STATUSES)
        for code in (remote.worker_code(), remote.APP, remote.remote_bootstrap()):
            compile(code, 'synthetic-stock-code', 'exec')
        self.assertLess(len(remote.remote_bootstrap()), 4096)
        self.assertLess(len(remote.worker_code()), 131072)

    def test_missing_extra_nontext_or_oversized_code_is_refused_before_runtime(self):
        files, version = remote.bundle()
        namespace = functions()
        namespace['runtime'] = mock.Mock(side_effect=AssertionError('Must reject before runtime'))
        bad = [{**files, '../private.json': '{}'},
               {name: value for name, value in files.items() if name != 'healthdb/storage.py'},
               {**files, 'healthdb/storage.py': None},
               {**files, 'healthdb/storage.py': ' ' * (2 * 1048576 + 1)}]
        for changed in bad:
            with self.subTest(), self.assertRaises(ValueError):
                namespace['execute_stock']({'files': changed, 'version': version, 'mode': 'archive'}, '', remote.STATUSES)
        namespace['runtime'].assert_not_called()

    def test_modes_are_explicit_and_no_args_is_radio_free_plan(self):
        for arguments, mode in [([], 'plan'), (['--plan'], 'plan'), (['--archive'], 'archive'),
                                (['--disable'], 'disable'), (['--check'], 'check')]:
            with self.subTest(arguments=arguments), mock.patch.object(remote, 'bundle', return_value=({}, 'synthetic')), \
                    mock.patch.object(remote, 'run_remote', return_value=0) as run:
                self.assertEqual(remote.main(arguments), 0)
                self.assertEqual(run.call_args.args[0]['mode'], mode)
        with mock.patch.object(remote, 'run_remote') as run, redirect_stderr(io.StringIO()):
            for arguments in (['--archive', '--disable'], ['--host', '../outside'], ['--unknown']):
                with self.assertRaises(SystemExit):
                    remote.main(arguments)
            run.assert_not_called()

    def test_ssh_only_sees_public_code_options_and_returns_two_fixed_fields(self):
        payload = {'files': {'public.py': 'synthetic public source marker'}, 'version': 'public', 'mode': 'archive'}
        result = subprocess.CompletedProcess([], 0,
            stdout=b'{"status":"stock_archive_saved","details_saved_on_nas":true}',
            stderr=b'synthetic private diagnostic')
        output = io.StringIO()
        with mock.patch.object(remote.subprocess, 'run', return_value=result) as run, redirect_stdout(output):
            self.assertEqual(remote.run_remote(payload, 'synthetic-gateway.example'), 0)
        command = run.call_args.args[0]
        self.assertNotIn('synthetic public source marker', ' '.join(command))
        request = json.loads(run.call_args.kwargs['input'])
        self.assertEqual(request['files'], payload['files'])
        self.assertIn('execute_stock', request['worker'])
        self.assertNotIn('private', output.getvalue())
        self.assertEqual(json.loads(output.getvalue()), {'status': 'stock_archive_saved', 'details_saved_on_nas': True})
        for unexpected in (b'{"status":"stock_archive_saved","private":"synthetic secret"}',
                           b'{"status":"unknown","details_saved_on_nas":true}', b'synthetic secret'):
            output = io.StringIO()
            result.stdout = unexpected
            with mock.patch.object(remote.subprocess, 'run', return_value=result), redirect_stdout(output):
                self.assertEqual(remote.run_remote(payload, 'synthetic-gateway.example'), 1)
            self.assertEqual(json.loads(output.getvalue()), {'status': 'stock_failed', 'details_saved_on_nas': False})

    def test_private_inputs_follow_dump_swap_nas_guards_and_no_privileged_shell(self):
        worker = remote.worker_code()
        self.assertLess(worker.index('prctl(4, 0'), worker.rindex('json.load(sys.stdin)'))
        self.assertLess(worker.index('memory.swap.max'), worker.rindex('json.load(sys.stdin)'))
        self.assertLess(remote.APP.index('prctl(4, 0'), remote.APP.index('request = json.load'))
        self.assertLess(remote.APP.index("require_network_code(request['directory'])"), remote.APP.index('sys.path.insert'))
        self.assertIn('--property=MemorySwapMax=0', remote.remote_bootstrap())
        self.assertIn('--property=NoNewPrivileges=yes', remote.remote_bootstrap())
        self.assertNotIn('sudo', remote.remote_bootstrap())

    def test_exact_immutable_bundle_runs_in_reader_interpreter_and_diagnostics_stay_in_nas_mock(self):
        with tempfile.TemporaryDirectory(prefix='synthetic-stock-remote-') as temporary:
            root = Path(temporary)
            files, _version = remote.bundle()
            # This test-only storage stub redirects the NAS guard to synthetic
            # temporary files; no production guard accepts these local paths.
            files['healthdb/storage.py'] = (
                'from pathlib import Path\n'
                'def data_root(): return Path(' + repr(str(root)) + ')\n'
                'def require_nas_path(path): return Path(path)\n')
            namespace = functions()
            version = namespace['bundle_version'](files)
            namespace['runtime'] = lambda: ('/synthetic/reader/python', 'synthetic-gateway')
            result = subprocess.CompletedProcess([], 0,
                stdout=b'{"status":"stock_plan_prepared","details_saved_on_nas":true}',
                stderr=b'synthetic diagnostic must stay in NAS mock')
            with mock.patch.object(namespace['subprocess'], 'run', return_value=result) as run:
                summary, code = namespace['execute_stock'](
                    {'files': files, 'version': version, 'mode': 'plan'}, remote.APP, remote.STATUSES)
            self.assertEqual(code, 0)
            self.assertEqual(summary['status'], 'stock_plan_prepared')
            self.assertEqual(run.call_args.args[0], ['/synthetic/reader/python', '-I', '-c', remote.APP])
            request = json.loads(run.call_args.kwargs['input'])
            directory = Path(request['directory'])
            self.assertEqual(request['gateway'], 'synthetic-gateway')
            for name, source in files.items():
                self.assertEqual((directory / name).read_bytes(), source.encode())
            self.assertEqual((root / 'devices/bangle2/stock-health/last-operation.stderr.log').read_bytes(), result.stderr)
            # A previous immutable filename can never silently acquire new code.
            (directory / 'healthdb/bangle_stock.py').write_text('synthetic conflict')
            with self.assertRaises(ValueError), mock.patch.object(namespace['subprocess'], 'run') as run:
                namespace['execute_stock']({'files': files, 'version': version, 'mode': 'plan'}, remote.APP, remote.STATUSES)
                run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
