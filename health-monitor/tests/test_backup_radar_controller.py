"""Synthetic two-read pipeline and fixed-output boundaries; no device/network."""
import asyncio
import base64
import hashlib
from contextlib import redirect_stdout
import inspect
import io
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from healthdb import controller_backup as core
from tools import backup_radar_controller as backup


class FakeCommands:
    def __init__(self, rpc, sources):
        self.rpc, self.sources, self.calls = rpc, sources, []
        self.short_at = None

    def read_flash(self, esp, offset, count, **kwargs):
        self.calls.append((offset, count, kwargs))
        raw = self.sources[self.rpc.number][offset:offset + count]
        return raw[:-1] if len(self.calls) == self.short_at else raw


class FakeRPC:
    def __init__(self, writer):
        self.writer, self.number, self.frames = writer, None, []
        self.chunks = 0
        self.lose_ack_at = None
        self.bad_start = False

    def request(self, value):
        self.frames.append(value)
        if value['op'] == 'event': return {'saved': True}
        if value['op'] == 'start_pass':
            self.number = value['pass']
            reply = self.writer.begin(value['pass'], value['length'])
            return {**reply, 'pass': True} if self.bad_start else reply
        if value['op'] == 'image_chunk':
            self.chunks += 1
            raw = base64.b64decode(value['data_b64'], validate=True)
            reply = self.writer.append(value['pass'], value['offset'], raw)
            if self.chunks == self.lose_ack_at:
                raise OSError('synthetic NAS acknowledgement lost')
            return reply
        if value['op'] == 'end_pass':
            reply = self.writer.finish(value['pass'], value['sha256'])
            return {'saved': False, 'error': 'image_mismatch'} if value['pass'] == 2 and not reply['two_passes_match'] else reply
        raise AssertionError('Unexpected synthetic backup RPC')


class PipelineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='synthetic-rom-pipeline-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        patcher = mock.patch.object(core, 'require_nas_path', side_effect=Path)
        patcher.start(); self.addCleanup(patcher.stop)

    def prepare(self, raw, second=None):
        writer = core.OriginalWriter(self.root / 'session', len(raw))
        self.addCleanup(writer.close)
        rpc = FakeRPC(writer)
        commands = FakeCommands(rpc, {1: raw, 2: raw if second is None else second})
        return writer, rpc, commands

    def run_pipeline(self, writer, rpc, commands, state, *, block=8):
        try:
            backup.read_two_originals(object(), commands,
                {'flash_size_bytes': writer.expected_size, 'flash_size_label': '4MB'},
                rpc.request, lambda: None, state, chunk_limit=block)
        except BaseException as error:
            writer.fail(error); writer.close(); raise

    def test_two_full_independent_reads_include_tail_and_return_no_hash_in_summary(self):
        raw = b'\x00\xffsynthetic-original\r\n' * 3 + b'!'
        writer, rpc, commands = self.prepare(raw)
        state = backup.summary()
        self.run_pipeline(writer, rpc, commands, state)
        offsets = list(range(0, len(raw), 8))
        self.assertEqual([call[0] for call in commands.calls], offsets + offsets)
        self.assertTrue(all(call[2] == {'output': None, 'flash_size': '4MB', 'no_progress': True} for call in commands.calls))
        self.assertTrue(state['backup_verified'])
        self.assertTrue(state['originals_agree'])
        for number in (1, 2):
            self.assertEqual((writer.directory / f'pass-{number}.flash.bin').read_bytes(), raw)
        self.assertNotIn('sha256', json.dumps(backup.validate_summary(state)))

    def test_lost_nas_ack_stops_before_a_third_rom_read_and_preserves_durable_prefix(self):
        raw = bytes(range(48))
        writer, rpc, commands = self.prepare(raw)
        rpc.lose_ack_at = 2
        state = backup.summary()
        with self.assertRaises(OSError): self.run_pipeline(writer, rpc, commands, state)
        self.assertEqual(len(commands.calls), 2)
        self.assertEqual((writer.directory / 'pass-1.flash.bin').read_bytes(), raw[:16])
        self.assertFalse((writer.directory / 'pass-2.flash.bin').exists())
        self.assertFalse(state['backup_verified'])
        self.assertTrue(writer.receipt['partial_originals_retained'])

    def test_short_rom_reply_is_preserved_on_nas_then_stops_without_second_pass(self):
        raw = bytes(range(48))
        writer, rpc, commands = self.prepare(raw)
        commands.short_at = 2
        state = backup.summary()
        with self.assertRaises(ValueError): self.run_pipeline(writer, rpc, commands, state)
        self.assertEqual(len(commands.calls), 2)
        self.assertEqual((writer.directory / 'pass-1.flash.bin').read_bytes(), raw[:15])
        self.assertFalse(writer.receipt['passes'][0]['complete'])
        self.assertFalse((writer.directory / 'pass-2.flash.bin').exists())

    def test_mismatched_independent_originals_remain_separate_and_are_not_verified(self):
        raw = bytes(range(33)); changed = raw[:-1] + b'X'
        writer, rpc, commands = self.prepare(raw, changed)
        state = backup.summary()
        with self.assertRaises(backup.OriginalsDiffer): self.run_pipeline(writer, rpc, commands, state)
        self.assertEqual((writer.directory / 'pass-1.flash.bin').read_bytes(), raw)
        self.assertEqual((writer.directory / 'pass-2.flash.bin').read_bytes(), changed)
        self.assertFalse(state['backup_verified'])

    def test_malformed_start_ack_prevents_any_image_read(self):
        writer, rpc, commands = self.prepare(bytes(range(16)))
        rpc.bad_start = True
        with self.assertRaises(ValueError): self.run_pipeline(writer, rpc, commands, backup.summary())
        self.assertEqual(commands.calls, [])
        self.assertEqual((writer.directory / 'pass-1.flash.bin').read_bytes(), b'')

    def test_measured_rate_over_fixed_deadline_stops_after_durable_first_chunk(self):
        raw = bytes(range(32))
        writer, rpc, commands = self.prepare(raw)
        state = backup.summary()
        clock = SimpleNamespace(monotonic=mock.Mock(side_effect=[0, backup.READ_DEADLINE]))
        with mock.patch.object(backup, 'time', clock), \
                self.assertRaises(backup.ReadTooSlow):
            self.run_pipeline(writer, rpc, commands, state)
        self.assertEqual(len(commands.calls), 1)
        self.assertEqual((writer.directory / 'pass-1.flash.bin').read_bytes(), raw[:8])
        self.assertTrue(any(frame.get('kind') == 'read-rate' for frame in rpc.frames))
        self.assertFalse(state['backup_verified'])

    def test_capture_failure_requests_normal_reset_and_closes_the_loader(self):
        size = 1048576
        raw = b'\x00\xffsynthetic-source' * (size // 18 + 1)
        raw = raw[:size]
        self.assertEqual(len(raw), size)
        writer, rpc, commands = self.prepare(raw)
        rpc.lose_ack_at = 1
        calls = []
        class Esp:
            CHIP_NAME, IS_STUB, secure_download_mode = 'ESP32-C6', False, False
            def __enter__(self): return self
            def __exit__(self, *_args): calls.append('close')
            def read_mac(self): return (170, 187, 204, 221, 238, 255)
            def get_security_info(self): return {'flash_crypt_cnt': 0, 'parsed_flags': {'SECURE_BOOT_EN': False, 'SECURE_DOWNLOAD_ENABLE': False}}
            def hard_reset(self, **kwargs): calls.append(('reset', kwargs))
        esp = Esp()
        commands.detect_chip = lambda **kwargs: esp
        commands.attach_flash = lambda _esp: None
        commands.detect_flash_size = lambda _esp: '1MB'
        class Bridge:
            failed = False
            def before_step(self):
                if self.failed: raise RuntimeError('synthetic NAS lost')
            def event(self, *_args): pass
            def begin_cleanup(self): calls.append('cleanup')
            def request(self, value):
                try: return rpc.request(value)
                except BaseException: self.failed = True; raise
        bridge, state, active = Bridge(), backup.summary(), {}
        expected = {'chip_name': 'ESP32-C6', 'flash_size_bytes': size, 'flash_size_label': '1MB',
                    'factory_base_mac': 'aabbccddeeff', 'security': esp.get_security_info()}
        with mock.patch.object(core, 'PUBLIC_FLASH_BYTES', size), self.assertRaises(OSError):
            backup.capture_rom('/dev/ttyACM0', expected, {'expected_mac': 'aabbccddeeff'}, commands,
                               lambda _: size, bridge, state, active)
        self.assertEqual(len(commands.calls), 1)
        self.assertTrue(state['normal_reset_requested'])
        self.assertTrue(state['flash_size_known'])
        self.assertEqual(backup.validate_summary(state), state)
        self.assertEqual(calls, ['cleanup', ('reset', {'uses_usb': True}), 'close'])
        self.assertEqual(active, {})


class ThreadBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_durable_ack_latches_reads_but_cleanup_logging_cannot_block_reset(self):
        sink = SimpleNamespace(request=mock.AsyncMock(side_effect=OSError('synthetic NAS lost')))
        bridge = backup.ThreadBridge(sink, asyncio.get_running_loop())
        with self.assertRaises(OSError):
            await asyncio.to_thread(bridge.request, {'op': 'start_pass', 'pass': 1, 'length': 8})
        with self.assertRaises(RuntimeError): bridge.before_step()
        with self.assertRaises(RuntimeError):
            await asyncio.to_thread(bridge.request, {'op': 'image_chunk'})
        self.assertEqual(sink.request.await_count, 1)
        bridge.begin_cleanup()
        bridge.event('log', {'message': 'x' * 20000})
        bridge.event('normal-reset', {'requested': True})
        self.assertTrue(bridge.cleanup_truncated)
        self.assertEqual(sink.request.await_count, 1)


class RamReaderTests(unittest.TestCase):
    def prepare(self):
        raw = json.dumps({'text': base64.b64encode(b'synthetic-code').decode(),
                          'data': base64.b64encode(b'synthetic-data').decode(),
                          'text_start': 100, 'data_start': 200, 'entry': 100, 'bss_start': 300}).encode()
        path = Path('/synthetic/stub/2/esp32c6.json').resolve()
        spec = SimpleNamespace(text=b'synthetic-code', data=bytearray(b'synthetic-data'),
                               text_start=100, data_start=200, entry=100, bss_start=300, plugin_segments=[],
                               _get_json_path=lambda _name, _chip: path)
        class Factory:
            def __new__(cls, target, plugins=None):
                if plugins is not None: raise AssertionError('Plugins must be disabled')
                return spec
            @staticmethod
            def _get_json_path(_name, _chip): return path
        port = object()
        running = SimpleNamespace(IS_STUB=True, CHIP_NAME='ESP32-C6', _port=port,
                                  read_mac=mock.Mock(return_value=(170, 187, 204, 221, 238, 255)))
        rom = SimpleNamespace(IS_STUB=False, CHIP_NAME='ESP32-C6', _port=port,
                              STUB_CLASS=SimpleNamespace(stub_json_name=lambda _: 'esp32c6'),
                              stub_is_disabled=False, sync_stub_detected=False,
                              run_stub=mock.Mock(return_value=running))
        bridge = SimpleNamespace(event=mock.Mock(), before_step=mock.Mock())
        artifact = {'path': path, 'raw': raw, 'factory': Factory}
        return raw, spec, rom, running, bridge, artifact

    def test_exact_preserved_object_is_uploaded_then_same_port_and_fresh_mac_verified(self):
        raw, spec, rom, running, bridge, artifact = self.prepare()
        state = backup.summary(read_method='ram-stub')
        with mock.patch.object(core, 'PINNED_STUB_SHA256', hashlib.sha256(raw).hexdigest()):
            self.assertIs(backup.activate_packaged_stub(rom, artifact, 'aabbccddeeff', bridge, state), running)
        rom.run_stub.assert_called_once_with(spec)
        running.read_mac.assert_called_once_with()
        self.assertTrue(state['stub_upload_attempted'])
        self.assertTrue(state['stub_uploaded'])
        self.assertTrue(state['stub_running_verified'])
        self.assertFalse(state['flash_read'])
        self.assertEqual(backup.validate_summary(state), state)

    def test_fallback_modified_segments_or_plugins_are_rejected_before_ram_upload(self):
        for kind in ('fallback', 'text', 'address', 'plugins', 'preexisting'):
            raw, spec, rom, _running, bridge, artifact = self.prepare()
            if kind == 'fallback': artifact['path'] = Path('/synthetic/stub/1/esp32c6.json').resolve()
            elif kind == 'text': spec.text = b'other-code'
            elif kind == 'address': spec.entry += 1
            elif kind == 'plugins': spec.plugin_segments = ['unreviewed']
            else: rom.sync_stub_detected = True
            with self.subTest(kind=kind), mock.patch.object(core, 'PINNED_STUB_SHA256', hashlib.sha256(raw).hexdigest()), \
                    self.assertRaises(ValueError):
                backup.activate_packaged_stub(rom, artifact, 'aabbccddeeff', bridge, backup.summary(read_method='ram-stub'))
            rom.run_stub.assert_not_called()

    def test_uploaded_loader_with_wrong_identity_never_becomes_verified(self):
        raw, _spec, rom, running, bridge, artifact = self.prepare()
        running.read_mac.return_value = (0, 0, 0, 0, 0, 1)
        state = backup.summary(read_method='ram-stub')
        with mock.patch.object(core, 'PINNED_STUB_SHA256', hashlib.sha256(raw).hexdigest()), self.assertRaises(ValueError):
            backup.activate_packaged_stub(rom, artifact, 'aabbccddeeff', bridge, state)
        self.assertTrue(state['stub_uploaded'])
        self.assertFalse(state['stub_running_verified'])
        self.assertFalse(state['flash_read'])


class PublicBoundaryTests(unittest.TestCase):
    def test_cli_default_preflight_and_cleanup_failure_exit_status(self):
        cases = [([], backup.summary('controller_backup_preflight_ready', details_saved_on_nas=True), 0),
                 (['--ram-stub'], backup.summary('controller_backup_preflight_ready', details_saved_on_nas=True, read_method='ram-stub'), 0),
                 (['--backup'], backup.summary('controller_backup_saved', details_saved_on_nas=True,
                    backup_verified=True, originals_agree=True, flash_read=True, usb_cleanup_required=True), 1)]
        for arguments, result, expected in cases:
            with self.subTest(arguments=arguments):
                completed = subprocess.CompletedProcess([], 0, stdout=json.dumps(result).encode(), stderr=b'synthetic private diagnostic')
                output = io.StringIO()
                with mock.patch.object(backup.subprocess, 'run', return_value=completed) as launch, redirect_stdout(output):
                    self.assertEqual(backup.main(arguments), expected)
                self.assertEqual(json.loads(output.getvalue()), result)
                request = json.loads(launch.call_args.kwargs['input'])
                self.assertEqual(request['allowed'], '--backup' in arguments)
                self.assertEqual(request['ram_stub'], '--ram-stub' in arguments)
                self.assertNotIn('synthetic private', output.getvalue())
                compile(launch.call_args.args[0][-1], 'synthetic-protected-worker', 'exec')

    def test_public_summary_rejects_images_hashes_or_claim_without_two_verified_originals(self):
        for value in ({**backup.summary(), 'sha256': '0' * 64}, {**backup.summary(), 'image_b64': 'synthetic'},
                      backup.summary(backup_verified=True, flash_read=True)):
            with self.subTest(value=value), self.assertRaises(ValueError): backup.validate_summary(value)

    def test_guarded_nas_server_compiles_and_raw_reader_has_no_permanent_write_or_stub_api(self):
        compile('SOURCES={}\n' + backup.NAS_SERVER, 'synthetic-backup-server', 'exec')
        self.assertLess(backup.NAS_SERVER.index('prctl(4, 0'), backup.NAS_SERVER.index('inventory_raw,old_inventory_raw'))
        self.assertLess(backup.NAS_SERVER.index('memory.swap.max'), backup.NAS_SERVER.index('while True:'))
        source = inspect.getsource(backup.read_two_originals) + inspect.getsource(backup.capture_rom)
        for forbidden in ('write_flash(', 'erase_flash(', 'burn_'):
            self.assertNotIn(forbidden, source)
        self.assertIn('output=None', source)
        self.assertIn('no_progress=True', source)


if __name__ == '__main__': unittest.main()
