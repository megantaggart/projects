"""Synthetic, read-only metadata-audit gates and bounds; no live watch access."""

import base64
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from tools import bangle_remote, install_bangle_remote


spec = importlib.util.spec_from_file_location(
    'synthetic_bangle_audit_installer',
    Path(__file__).resolve().parents[1] / 'tools' / 'install_bangle.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


def profile():
    return {'model': 'Bangle.js 2', 'model_confirmed': True,
            'address': '00:00:00:00:00:03',
            'adapter_controller_address': '00:00:00:00:00:02',
            'confirmed_firmware': 'synthetic-firmware'}


def security():
    return dict(installer.security_template(), physical_passkey_configured=True,
                programmable_enabled_confirmed=True, passkey='000001')


class MetadataRPC:
    """Read-only synthetic Storage peer; every unrecognised request fails."""
    def __init__(self, files, *, names=None, metadata=None, bad_chunk=False):
        self.files = files
        self.names = sorted(name for name in files if name.endswith('.info')) if names is None else names
        self.metadata = metadata or {}
        self.bad_chunk = bad_chunk
        self.requests = []
        self.before_request = lambda: None

    async def ask(self, expression):
        self.before_request()
        self.requests.append(expression)
        if '.list(' in expression:
            return {'files': self.names}
        match = re.search(r'\.read\(("[^"]+")(?:,(\d+),(\d+))?\)', expression)
        if not match:
            raise AssertionError('Unexpected synthetic audit RPC')
        name = json.loads(match[1])
        if name != 'health.json' and not name.endswith('.info'):
            raise AssertionError('Audit tried to read code or measurement history')
        if match[2] is not None:
            offset, length = int(match[2]), int(match[3])
            if not 0 < length <= 128:
                raise AssertionError('Audit read exceeds a bounded chunk')
            raw = b'' if self.bad_chunk else self.files[name][offset:offset + length]
            return base64.b64encode(raw).decode('ascii')
        if name in self.metadata:
            return self.metadata[name]
        raw = self.files.get(name)
        return {'exists': raw is not None, 'length': len(raw) if raw is not None else 0}


class MetadataAuditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='synthetic-bangle-metadata-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.count = 0
        self.controller = {'name': 'hci1', 'address': '00:00:00:00:00:02'}
        for module in (installer, sys.modules['healthdb.bangle_capture'],
                       sys.modules['healthdb.bangle_agent']):
            guard = mock.patch.object(module, 'require_nas_path', side_effect=Path)
            guard.start()
            self.addCleanup(guard.stop)

    def directory(self):
        self.count += 1
        path = self.root / str(self.count)
        path.mkdir()
        return path

    async def audit(self, rpc, directory):
        with mock.patch.object(installer, 'require_identity', new=mock.AsyncMock()) as identity:
            def checked():
                self.assertEqual(identity.await_count, len(rpc.requests) + 1)
                self.assertEqual(identity.await_args.args,
                                 (self.controller['name'], self.controller['address']))
            rpc.before_request = checked
            result = await installer.audit_metadata(rpc, directory, self.controller)
            self.assertEqual(identity.await_count, len(rpc.requests))
        return result

    async def test_only_metadata_and_settings_are_read_and_exact_sources_are_preserved(self):
        files = {
            'synthetic.info': b'{ "id": "synthetic", "name": "' + b'x' * 250 + b'" }\n',
            'health.info': b'{\n "id": "health", "src": "health.app.js"\n}\n',
            'health.json': b'{ "hrm": 0, "enabled": false }\n',
        }
        rpc, directory = MetadataRPC(files), self.directory()
        self.assertEqual(await self.audit(rpc, directory), 'audit_saved')
        receipt = json.loads((directory / 'metadata-audit.json').read_text())
        self.assertEqual(receipt['status'], 'audit_saved')
        for flag in ('watch_writes', 'measurement_history_read', 'generated_code_read', 'settings_changed'):
            self.assertIs(receipt[flag], False)
        records = {entry['file']: entry for entry in receipt['files']}
        self.assertEqual(set(records), set(files))
        for name, raw in files.items():
            self.assertEqual((directory / 'metadata-source' / name).read_bytes(), raw)
            self.assertEqual(records[name]['metadata'], json.loads(raw))
            self.assertEqual(records[name]['length'], len(raw))
            self.assertEqual(records[name]['sha256'], installer.hashlib.sha256(raw).hexdigest())
        for request in rpc.requests:
            for forbidden in ('.write(', '.erase(', 'eraseAll', 'load(', 'setTime(',
                              'healthmon.boot.js', 'health-2026.log'):
                self.assertNotIn(forbidden, request)
            if 'length:v.length' in request:
                self.assertIn('.readJSON(', request)
                self.assertIn('Array.isArray', request)
        self.assertGreater(sum(request.startswith('return btoa(') for request in rpc.requests), 3)

    async def test_missing_health_settings_are_distinct_from_empty_or_invalid_settings(self):
        directory = self.directory()
        self.assertEqual(await self.audit(MetadataRPC({}), directory), 'audit_saved')
        receipt = json.loads((directory / 'metadata-audit.json').read_text())
        self.assertEqual(receipt['files'], [{'file': 'health.json', 'exists': False}])
        self.assertFalse((directory / 'metadata-source' / 'health.json').exists())
        for raw in (b'', b'[]', b'{'):
            with self.subTest(raw=raw):
                directory = self.directory()
                with self.assertRaises(ValueError):
                    await self.audit(MetadataRPC({'health.json': raw}), directory)
                self.assertFalse((directory / 'metadata-audit.json').exists())

    async def test_invalid_or_excessive_filenames_fail_before_any_file_read(self):
        for names in (['../other.info'], ['health.json'], ['.info'], ['a' * 60 + '.info'],
                      ['bad;load().info'], ['same.info', 'same.info'],
                      [str(index) + '.info' for index in range(65)], 'not-a-list'):
            with self.subTest(names=names):
                rpc = MetadataRPC({}, names=names)
                with self.assertRaises(ValueError):
                    await self.audit(rpc, self.directory())
                self.assertEqual(len(rpc.requests), 1)

    async def test_per_file_bounds_and_disappearing_app_metadata_refuse_readback(self):
        for metadata in ({'exists': True, 'length': 4097}, {'exists': True, 'length': -1},
                         {'exists': True, 'length': True}, {'exists': False, 'length': 1},
                         {'exists': False, 'length': 0}):
            with self.subTest(metadata=metadata):
                rpc = MetadataRPC({}, names=['synthetic.info'], metadata={'synthetic.info': metadata})
                with self.assertRaises(ValueError):
                    await self.audit(rpc, self.directory())
                self.assertFalse(any(request.startswith('return btoa(') for request in rpc.requests))

    async def test_total_byte_limit_prevents_reading_the_over_budget_file(self):
        prefix, suffix = b'{"padding":"', b'"}'
        raw = prefix + b'x' * (4096 - len(prefix) - len(suffix)) + suffix
        rpc = MetadataRPC({f'app{index:02}.info': raw for index in range(17)})
        directory = self.directory()
        with self.assertRaises(ValueError):
            await self.audit(rpc, directory)
        self.assertFalse((directory / 'metadata-audit.json').exists())
        self.assertFalse(any('"app16.info",' in request for request in rpc.requests))
        self.assertEqual(len(list((directory / 'metadata-source').iterdir())), 16)

    async def test_incomplete_chunk_refuses_success_receipt(self):
        rpc, directory = MetadataRPC({'synthetic.info': b'{}'}, bad_chunk=True), self.directory()
        with self.assertRaises(ValueError):
            await self.audit(rpc, directory)
        self.assertFalse((directory / 'metadata-audit.json').exists())


class MetadataListingJavascriptTests(unittest.IsolatedAsyncioTestCase):
    """Execute the actual UART command with a read-only Storage peer.

    Node accepts counted quantifiers that Espruino 2v29 does not. The fixture
    rejects those patterns explicitly so Node cannot conceal this incompatibility.
    """

    @unittest.skipUnless(shutil.which('node'), 'Node is required for the generated watch command')
    async def test_generated_listing_accepts_metadata_and_preserves_watch_side_bounds(self):
        class ListingCaptured(Exception):
            pass

        class CaptureRPC:
            async def ask(self, expression):
                self.expression = expression
                raise ListingCaptured

        rpc = CaptureRPC()
        controller = {'name': 'hci1', 'address': '00:00:00:00:00:02'}
        with mock.patch.object(installer, 'require_identity', new=mock.AsyncMock()):
            with self.assertRaises(ListingCaptured):
                await installer.audit_metadata(rpc, Path('unused-synthetic-path'), controller)

        # This is exactly the source passed over UART, excluding Espruino's
        # leading echo-off control byte. No simplified Python RPC interpreter.
        command = installer.rpc_command(rpc.expression, 'a' * 16).decode('ascii')[1:]
        script = r'''
const fs = require('node:fs'), vm = require('node:vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const replies = [], calls = [];
const context = {
  NRF: {getSecurityStatus: () => ({connected:true, encrypted:true, mitm_protected:true, bonded:true})},
  Bluetooth: {println: line => replies.push(JSON.parse(line.slice('HMIN1 '.length)))},
  require: name => {
    if (name !== 'Storage') throw Error('Unexpected module');
    return {list: pattern => {
      calls.push('list');
      return input.files.filter(name => pattern.test(name));
    }};
  }
};
vm.createContext(context);
vm.runInContext(`
  const nativeTest = RegExp.prototype.test;
  const counted = /\{[0-9]+(,[0-9]*)?\}/;
  RegExp.prototype.test = function(value) {
    if (nativeTest.call(counted, this.source)) throw Error('Unsupported Espruino numeric quantifier');
    return nativeTest.call(this, value);
  };
`, context);
vm.runInContext(input.command, context, {timeout:1000});
process.stdout.write(JSON.stringify({replies, calls}));
'''

        def execute(names):
            result = subprocess.run(['node', '-e', script],
                                    input=json.dumps({'command': command, 'files': names}),
                                    text=True, capture_output=True, timeout=5, check=True)
            value = json.loads(result.stdout)
            self.assertEqual(value['calls'], ['list'])
            self.assertEqual(len(value['replies']), 1)
            self.assertEqual(value['replies'][0]['id'], 'a' * 16)
            return value['replies'][0]

        good = ['health.info', 'setting.info', 'a.info', 'A' + 'x' * 58 + '.info']
        response = execute(good + ['health.json', 'health-20000101.log', 'health.boot.js', 'a.info\n'])
        self.assertTrue(response['ok'])
        self.assertEqual(response['value'], {'files': good})
        for names in ([f'app{index:02}.info' for index in range(65)],
                      ['../other.info'], ['.info'], ['a' * 60 + '.info'],
                      ['bad;load().info'], ['bad\n.info']):
            with self.subTest(names=names):
                response = execute(names)
                self.assertFalse(response['ok'])
                self.assertEqual(response['error'], 'Error: App metadata listing exceeds bounds')


class AuditPolicyTests(unittest.TestCase):
    def test_audit_requires_physical_security_and_firmware_without_install_permission(self):
        installer.validate_profile(profile(), security(), auditing=True)
        installer.validate_profile(profile(), security(), pairing=True)
        with self.assertRaises(ValueError):
            installer.validate_profile(profile(), security())
        for field in ('physical_passkey_configured', 'programmable_enabled_confirmed'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                installer.validate_profile(profile(), dict(security(), **{field: False}), auditing=True)
        for changes in ({'model': 'other'}, {'model_confirmed': False},
                        {'confirmed_firmware': ''}, {'adapter_controller_address': ''}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                installer.validate_profile(dict(profile(), **changes), security(), auditing=True)

    def test_cli_audit_is_explicit_and_mutually_exclusive(self):
        result = {'status': 'audit_saved', 'details_saved_on_nas': True}
        with mock.patch.object(installer, 'run', new=mock.AsyncMock(return_value=result)) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(installer.main(['--audit']), 0)
        run.assert_awaited_once_with('audit', None)
        for other in ('--plan', '--pair', '--install'):
            with self.subTest(other=other), \
                    mock.patch.object(installer, 'run', new=mock.AsyncMock()) as run, \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    installer.main(['--audit', other])
                run.assert_not_called()

    def test_workstation_audit_mode_and_status_are_explicit(self):
        completed = subprocess.CompletedProcess(
            [], 0, stdout=b'{"status":"audit_saved","details_saved_on_nas":true}', stderr=b'')
        with mock.patch.object(install_bangle_remote.subprocess, 'run', return_value=completed) as run, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(install_bangle_remote.main(['--audit']), 0)
        self.assertEqual(json.loads(run.call_args.kwargs['input'])['mode'], 'audit')
        self.assertEqual(json.loads(output.getvalue())['status'], 'audit_saved')
        self.assertIn('audit_saved', bangle_remote.INSTALL_STATUSES)
        self.assertIn('megan@k3s-cp-03.home.arpa', run.call_args.args[0])
        for other in ('--plan', '--pair', '--install'):
            with self.subTest(other=other), \
                    mock.patch.object(install_bangle_remote.subprocess, 'run') as remote, \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    install_bangle_remote.main(['--audit', other])
                remote.assert_not_called()


class AuditLinkGateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='synthetic-bangle-audit-gate-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / 'run'
        self.directory.mkdir()
        for module in (installer, sys.modules['healthdb.bangle_capture'],
                       sys.modules['healthdb.bangle_agent']):
            guard = mock.patch.object(module, 'require_nas_path', side_effect=Path)
            guard.start()
            self.addCleanup(guard.stop)
        self.controller = {'name': 'hci1', 'address': '00:00:00:00:00:02'}

    async def exercise(self, status, *, accepted):
        @contextlib.asynccontextmanager
        async def agent_context(*args):
            yield
        client = SimpleNamespace(connect=mock.AsyncMock(), disconnect=mock.AsyncMock())
        rpc = SimpleNamespace(start=mock.AsyncMock(), close=mock.AsyncMock(),
                              ask=mock.AsyncMock(return_value=status))
        with mock.patch.dict(sys.modules, {'bleak': SimpleNamespace(
                    BleakClient=mock.Mock(return_value=client))}), \
                mock.patch.object(installer, 'bond_saved_on_nas', return_value=True), \
                mock.patch.object(installer, 'find_watch', new=mock.AsyncMock()), \
                mock.patch.object(installer, 'reconnect_agent', side_effect=agent_context), \
                mock.patch('healthdb.bangle_agent.asyncio.sleep', new=mock.AsyncMock()), \
                mock.patch.object(installer, 'watch_operation_lock', side_effect=contextlib.nullcontext), \
                mock.patch.object(installer, 'require_identity', new=mock.AsyncMock()), \
                mock.patch.object(installer, 'UART', return_value=rpc), \
                mock.patch.object(installer, 'audit_metadata',
                                  new=mock.AsyncMock(return_value='audit_saved')) as audit, \
                mock.patch.object(installer, 'install_file', new=mock.AsyncMock()) as install:
            operation = installer.install_watch(self.root, profile(), self.controller,
                                                b'synthetic unused logger', self.directory, audit=True)
            if accepted:
                self.assertEqual(await operation, 'audit_saved')
                audit.assert_awaited_once_with(rpc, self.directory, self.controller)
            else:
                with self.assertRaises(ValueError):
                    await operation
                audit.assert_not_called()
            install.assert_not_called()
        expected_probes = (32 if status.get('bonded') is False
                           and all(status.get(flag) is True for flag in
                                   ('connected', 'encrypted', 'mitm_protected')) else 1)
        self.assertEqual(rpc.ask.await_count, expected_probes)
        self.assertNotIn('Storage', rpc.ask.call_args.args[0])
        client.disconnect.assert_awaited_once()
        rpc.close.assert_awaited_once()

    async def test_verified_model_firmware_and_all_four_security_flags_allow_audit_only(self):
        status = {'board': 'BANGLEJS2', 'firmware': 'synthetic-firmware',
                  'connected': True, 'encrypted': True, 'mitm_protected': True, 'bonded': True,
                  'watch_epoch_ms': 123456000}
        await self.exercise(status, accepted=True)

    async def test_each_failed_live_security_flag_prevents_storage(self):
        valid = {'board': 'BANGLEJS2', 'firmware': 'synthetic-firmware',
                 'connected': True, 'encrypted': True, 'mitm_protected': True, 'bonded': True,
                 'watch_epoch_ms': 123456000}
        for flag in ('connected', 'encrypted', 'mitm_protected', 'bonded'):
            with self.subTest(flag=flag):
                await self.exercise(dict(valid, **{flag: False}), accepted=False)

    async def test_wrong_board_or_firmware_prevents_storage(self):
        valid = {'board': 'BANGLEJS2', 'firmware': 'synthetic-firmware',
                 'connected': True, 'encrypted': True, 'mitm_protected': True, 'bonded': True,
                 'watch_epoch_ms': 123456000}
        for changes in ({'board': 'BANGLEJS'}, {'firmware': 'different-firmware'}):
            with self.subTest(changes=changes):
                await self.exercise(dict(valid, **changes), accepted=False)

    async def test_missing_noninteger_or_out_of_range_watch_epoch_refuses_audit(self):
        valid = {'board': 'BANGLEJS2', 'firmware': 'synthetic-firmware',
                 'connected': True, 'encrypted': True, 'mitm_protected': True, 'bonded': True}
        for value in (None, True, 1.5, 2 ** 53):
            with self.subTest(value=value):
                status = dict(valid)
                if value is not None:
                    status['watch_epoch_ms'] = value
                await self.exercise(status, accepted=False)


if __name__ == '__main__':
    unittest.main()
