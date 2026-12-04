"""Synthetic dependency preparation: no network, subprocesses, NAS or devices."""
from contextlib import ExitStack, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import radar_build_public as worker


class PublicBuildTests(unittest.TestCase):
    def test_child_environment_excludes_inherited_secrets_and_keeps_owned_paths_inside(self):
        run = Path('/synthetic-run')
        with patch.dict('os.environ', {'HTTP_PROXY': 'synthetic-secret', 'PYTHONPATH': '/outside',
                                       'PIP_EXTRA_INDEX_URL': 'https://invalid.example'}, clear=True):
            environment = worker.child_environment(run)
        self.assertTrue({'HTTP_PROXY', 'PYTHONPATH', 'PIP_EXTRA_INDEX_URL'}.isdisjoint(environment))
        for name in ('HOME', 'TMPDIR', 'TMP', 'TEMP', 'XDG_CACHE_HOME', 'XDG_DATA_HOME',
                     'XDG_CONFIG_HOME', 'PIP_CACHE_DIR'):
            self.assertTrue(Path(environment[name]).is_relative_to(run))
        self.assertEqual(environment['PIP_CONFIG_FILE'], '/dev/null')

    def test_wheel_manifest_requires_exact_compiler_hash_and_rejects_nonwheels(self):
        with tempfile.TemporaryDirectory(prefix='synthetic-public-wheels-') as temporary:
            directory = Path(temporary)
            wheel = directory / f'esphome-{worker.VERSION}-py3-none-any.whl'
            wheel.write_bytes(b'public-synthetic-wheel')
            digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
            with patch.object(worker, 'require_nas_path', side_effect=Path):
                manifest = worker.wheel_manifest(directory, digest)
                self.assertEqual(manifest['wheels'], [{'filename': wheel.name,
                                                      'size': wheel.stat().st_size, 'sha256': digest}])
                with self.assertRaises(ValueError):
                    worker.wheel_manifest(directory, '0' * 64)
                (directory / 'unexpected.tar.gz').write_bytes(b'public-synthetic-source')
                with self.assertRaises(ValueError):
                    worker.wheel_manifest(directory, digest)

    def run_synthetic(self, run, *, bad_hash=False, core_safe=True, fail_download=False):
        payload = b'public-synthetic-wheel'
        backend_payload = b'public-synthetic-backend'
        digest = hashlib.sha256(payload).hexdigest()
        backend_digest = hashlib.sha256(backend_payload).hexdigest()
        tools = run / 'synthetic-public-tools'
        tools.mkdir()
        (run / 'public-current-source-pins.json').write_text(json.dumps({
            'esphome': {'package_version': worker.VERSION, 'wheel_sha256': digest}}))
        events, output = [], io.StringIO()

        def fake_command(directory, environment, arguments, logfile, timeout, **kwargs):
            self.assertEqual(events[0], 'confined')
            self.assertEqual(directory, run)
            self.assertNotIn('HTTP_PROXY', environment)
            if logfile == 'venv.log':
                self.assertTrue((tools / 'lib64').is_dir())
                self.assertIn('--copies', arguments)
                (tools / 'bin').mkdir()
                (tools / 'bin/python').write_bytes(b'public-synthetic-interpreter')
            elif logfile == 'bootstrap-download.log':
                self.assertIn('--only-binary=:all:', arguments)
                self.assertIn('setuptools==84.2.1', arguments)
                (run / 'bootstrap' / worker.SETUPTOOLS).write_bytes(backend_payload)
            elif logfile == 'bootstrap-install.log':
                archives = json.loads((run / 'public-archive-manifest.json').read_text())['archives']
                self.assertEqual(archives[0]['sha256'], backend_digest)
                self.assertIn('--no-index', arguments)
                self.assertIn('--no-deps', arguments)
            elif logfile == 'esptool-wheel.log':
                self.assertTrue((run / 'public-archive-manifest.json').is_file())
                self.assertTrue(Path(environment['TMPDIR']).is_relative_to(tools))
                self.assertTrue(Path(environment['HOME']).is_relative_to(run))
                self.assertIn('--no-index', arguments)
                self.assertIn('--no-deps', arguments)
                self.assertIn('--no-build-isolation', arguments)
                (run / 'wheels/esptool-5.6.0-py3-none-any.whl').write_bytes(b'public-synthetic-built-wheel')
                (run / 'wheels/crcmod-1.7-py3-none-any.whl').write_bytes(b'public-synthetic-checksum-wheel')
            elif logfile == 'download.log':
                self.assertIn('--only-binary=:all:', arguments)
                self.assertIn('--no-cache-dir', arguments)
                if fail_download:
                    raise RuntimeError('Synthetic download failure')
                (tools / 'public-resolver-wheels' / f'esphome-{worker.VERSION}-py3-none-any.whl').write_bytes(
                    b'wrong-public-synthetic-wheel' if bad_hash else payload)
            elif logfile == 'install.log':
                manifest = json.loads((run / 'wheel-manifest.json').read_text())
                self.assertEqual(next(x for x in manifest['wheels'] if x['filename'].startswith('esphome-'))['sha256'], digest)
                self.assertIn('--no-index', arguments)
                self.assertIn('--find-links', arguments)
            elif logfile == 'installed-packages.json':
                self.assertEqual(kwargs['stderr_name'], 'inventory-stderr.log')
            events.append(logfile)

        def fake_fetch(directory):
            path = directory / worker.ESPTOOL_SOURCE
            path.write_bytes(b'public-synthetic-source')
            return {'filename': path.name, 'size': path.stat().st_size,
                    'sha256': worker.ESPTOOL_SHA256, 'source_url': worker.ESPTOOL_URL}

        with ExitStack() as stack:
            stack.enter_context(patch.object(worker, 'zero_swap'))
            stack.enter_context(patch.object(worker.sys, 'version_info', (3, 12, 0)))
            stack.enter_context(patch.object(worker, 'require_nas_path', side_effect=Path))
            stack.enter_context(patch.object(worker, 'WHEEL_SHA256', digest))
            stack.enter_context(patch.object(worker, 'SETUPTOOLS_SHA256', backend_digest))
            stack.enter_context(patch.object(worker, 'command', side_effect=fake_command))
            stack.enter_context(patch.object(worker, 'fetch_esptool', side_effect=fake_fetch))
            stack.enter_context(patch.object(worker, 'fetch_crcmod', return_value={
                'filename': worker.CRCMOD_SOURCE, 'size': 89670, 'sha256': worker.CRCMOD_SHA256,
                'source_url': worker.CRCMOD_URL}))
            stack.enter_context(patch.object(worker, 'fresh_public_tools', return_value=tools))
            stack.enter_context(patch.object(worker, 'public_python', return_value=str(tools / 'bin/python')))
            stack.enter_context(patch.object(worker, 'confine_build_writes',
                                             side_effect=lambda directory, **kwargs: events.append('confined')))
            stack.enter_context(patch.object(worker, 'require_descendant_core_safety',
                                             **({'return_value': 'discarding_pipe'} if core_safe else
                                                {'side_effect': RuntimeError('Unsafe synthetic handler')})))
            stack.enter_context(redirect_stdout(output))
            status = worker.main([str(run)])
        return status, json.loads(output.getvalue()), events

    def test_all_wheels_manifested_before_offline_install_and_public_core_status_is_distinct(self):
        with tempfile.TemporaryDirectory(prefix='synthetic-public-build-') as temporary:
            run = Path(temporary).resolve()
            status, summary, events = self.run_synthetic(run, core_safe=False)
            self.assertEqual(status, 0)
            self.assertTrue(summary['public_dependencies_ready'])
            self.assertFalse(summary['descendant_core_safe'])
            self.assertTrue(summary['details_saved_on_nas'])
            self.assertEqual(events, ['confined', 'venv.log', 'bootstrap-download.log',
                                      'bootstrap-install.log', 'esptool-wheel.log', 'download.log', 'install.log',
                                      'installed-packages.json'])
            receipt = json.loads((run / 'public-result.json').read_text())
            self.assertEqual(receipt['summary'], summary)
            self.assertEqual(receipt['public_tools_directory'], str(run / 'synthetic-public-tools'))

    def test_single_source_fetch_checks_pinned_url_size_and_hash_without_metadata_execution(self):
        payload = (b'public-synthetic-source' * 30000)[:532408]

        class Response(io.BytesIO):
            def geturl(self):
                return worker.ESPTOOL_URL

        for valid in (True, False):
            with self.subTest(valid=valid), tempfile.TemporaryDirectory(prefix='synthetic-source-') as temporary:
                directory = Path(temporary)
                opener = SimpleNamespace(open=lambda url, timeout: Response(payload))
                with patch.object(worker, 'require_nas_path', side_effect=Path), \
                        patch.object(worker.urllib.request, 'build_opener', return_value=opener), \
                        patch.object(worker, 'ESPTOOL_SHA256', hashlib.sha256(payload).hexdigest() if valid else '0' * 64):
                    if valid:
                        entry = worker.fetch_esptool(directory)
                        self.assertEqual(entry['size'], 532408)
                    else:
                        with self.assertRaises(ValueError):
                            worker.fetch_esptool(directory)

    def test_bad_hash_and_download_failure_cannot_reach_install(self):
        for options, phase in (({'bad_hash': True}, 'manifest'), ({'fail_download': True}, 'download')):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory(prefix='synthetic-public-fail-') as temporary:
                run = Path(temporary).resolve()
                status, summary, events = self.run_synthetic(run, **options)
                self.assertEqual(status, 1)
                self.assertFalse(summary['public_dependencies_ready'])
                self.assertNotIn('install.log', events)
                self.assertEqual(json.loads((run / 'public-result.json').read_text())['failure']['phase'], phase)

    def test_subprocess_output_is_written_to_files_without_console_capture(self):
        with tempfile.TemporaryDirectory(prefix='synthetic-public-logs-') as temporary:
            run = Path(temporary)

            def fake_run(arguments, **kwargs):
                self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
                self.assertTrue(kwargs['close_fds'])
                self.assertNotIn('capture_output', kwargs)
                kwargs['stdout'].write(b'[]\n')
                kwargs['stderr'].write(b'public-synthetic-diagnostic\n')
                return subprocess.CompletedProcess(arguments, 0)

            with patch.object(worker, 'require_nas_path', side_effect=Path), \
                    patch.object(worker.subprocess, 'run', side_effect=fake_run):
                worker.command(run, {}, ['synthetic-command'], 'inventory.json', 1, stderr_name='errors.log')
            self.assertEqual(json.loads((run / 'inventory.json').read_text()), [])
            self.assertEqual((run / 'errors.log').read_text(), 'public-synthetic-diagnostic\n')


if __name__ == '__main__':
    unittest.main()
