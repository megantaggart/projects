"""Synthetic native-USB metadata boundary tests; no sockets or hardware."""
from contextlib import redirect_stdout
import io
import json
import stat
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

from tools import probe_radar_controller as probe


def inventory():
    return {'serial_opened': False, 'source': 'user_confirmed_internal_upload_socket',
            'devices': [{'class': 'USB', 'status': 'OK', 'instance_id': r'USB\VID_303A&PID_1001\SYNTHETIC'},
                        {'class': 'Ports', 'status': 'OK', 'instance_id': r'USB\VID_303A&PID_1001&MI_00\SYNTHETIC'},
                        {'class': 'USBDevice', 'status': 'OK', 'instance_id': r'USB\VID_303A&PID_1001&MI_02\SYNTHETIC'}]}


def lease():
    return {'source': 'user_pasted_dhcp_lease', 'mac': 'AA:BB:CC:DD:EE:FF'}


class FakeEsp:
    CHIP_NAME = 'ESP32-C6'
    IS_STUB = False
    secure_download_mode = False

    def __init__(self): self.calls = []
    def __enter__(self): return self
    def __exit__(self, *_args): self.calls.append('close')
    def read_mac(self): self.calls.append('mac'); return (170, 187, 204, 221, 238, 255)
    def get_security_info(self):
        self.calls.append('security')
        return {'parsed_flags': {'SECURE_DOWNLOAD_ENABLE': False}, 'flash_crypt_cnt': 0}
    def hard_reset(self, **kwargs): self.calls.append(('reset', kwargs))


class FakeCommands:
    def __init__(self, esp): self.esp = esp; self.calls = []
    def detect_chip(self, **kwargs): self.calls.append(('connect', kwargs)); return self.esp
    def attach_flash(self, esp): self.calls.append('attach_flash_metadata')
    def detect_flash_size(self, esp): self.calls.append('size'); return '4MB'


class ControllerSelectionTests(unittest.TestCase):
    def test_one_physical_parent_and_one_serial_child_produce_private_selection(self):
        selected = probe.selected_identity(inventory(), lease())
        self.assertEqual(selected['expected_mac'], 'aabbccddeeff')
        self.assertEqual(selected['instance_id'], inventory()['devices'][0]['instance_id'])

    def test_missing_unhealthy_or_ambiguous_parent_and_port_refuse(self):
        changes = []
        value = inventory(); value['devices'][0]['status'] = 'Error'; changes.append(value)
        value = inventory(); value['devices'].append(dict(value['devices'][0], instance_id=r'USB\VID_303A&PID_1001\OTHER')); changes.append(value)
        value = inventory(); value['devices'] = value['devices'][1:]; changes.append(value)
        value = inventory(); value['devices'].append(value['devices'][1]); changes.append(value)
        value = inventory(); value['source'] = 'unconfirmed'; changes.append(value)
        for value in changes:
            with self.subTest(), self.assertRaises(ValueError): probe.selected_identity(value, lease())

    def test_current_machine_state_must_match_exact_preserved_physical_instance(self):
        selection = probe.selected_identity(inventory(), lease())
        row = {'InstanceId': selection['instance_id'], 'BusId': 'synthetic-bus',
               'PersistedGuid': None, 'ClientIPAddress': None, 'StubInstanceId': None, 'IsForced': False}
        probe.current_usb_matches({'Devices': [row]}, selection)
        for value in ({'Devices': [row, row]}, {'Devices': []}, {'Devices': [{**row, 'InstanceId': row['InstanceId'] + 'OTHER'}]},
                      {'Devices': [{**row, 'BusId': None}]}):
            with self.subTest(), self.assertRaises(ValueError): probe.current_usb_matches(value, selection)

    def test_serial_selection_is_unique_model_and_ordinary_accessible(self):
        port = SimpleNamespace(vid=0x303A, pid=0x1001, device='/dev/ttyACM0')
        with mock.patch.object(probe.os, 'access', return_value=True):
            self.assertEqual(probe.serial_selection([port]), '/dev/ttyACM0')
            for ports in ([], [port, port], [SimpleNamespace(vid=0x303A, pid=0x1001, device='/other')]):
                with self.subTest(), self.assertRaises(ValueError): probe.serial_selection(ports)
        with mock.patch.object(probe.os, 'access', return_value=False), self.assertRaises(PermissionError):
            probe.serial_selection([port])

    def test_entire_operation_lock_is_nonblocking_exclusive_and_closes_failed_descriptor(self):
        class RuntimePath:
            def __init__(self, _value): pass
            def __truediv__(self, _value): return self
            def resolve(self): return self
            def stat(self): return SimpleNamespace(st_uid=1000, st_mode=stat.S_IFDIR | 0o700)
        held = set()
        def flock(descriptor, flags):
            self.assertEqual(flags, 6)
            if held: raise BlockingIOError('synthetic operation already active')
            held.add(descriptor)
        fake = SimpleNamespace(LOCK_EX=2, LOCK_NB=4, flock=flock)
        with mock.patch.dict(sys.modules, {'fcntl': fake}), mock.patch.object(probe, 'Path', RuntimePath), \
                mock.patch.object(probe.os, 'geteuid', return_value=1000, create=True), \
                mock.patch.object(probe.os, 'O_NOFOLLOW', 0x20000, create=True), \
                mock.patch.object(probe.os, 'open', side_effect=[31, 32]) as opened, \
                mock.patch.object(probe.os, 'fstat', return_value=SimpleNamespace(st_uid=1000, st_mode=stat.S_IFREG | 0o600)), \
                mock.patch.object(probe.os, 'fchmod'), mock.patch.object(probe.os, 'close', side_effect=held.discard) as closed:
            with probe.operation_lock():
                with self.assertRaises(BlockingIOError):
                    with probe.operation_lock(): self.fail('Concurrent operation acquired lock')
                self.assertEqual(held, {31})
            self.assertFalse(held)
            self.assertEqual([call.args[0] for call in closed.call_args_list], [32, 31])
            self.assertTrue(opened.call_args.args[1] & 0x20000)


class RestorationTests(unittest.IsolatedAsyncioTestCase):
    def state(self, **changes):
        selected = probe.selected_identity(inventory(), lease())
        return {'Devices': [{'InstanceId': selected['instance_id'], 'BusId': 'synthetic-bus',
                 'PersistedGuid': None, 'ClientIPAddress': None, 'StubInstanceId': None, 'IsForced': False, **changes}]}

    async def test_only_job_attachment_and_new_binding_are_removed(self):
        selected = probe.selected_identity(inventory(), lease())
        original = self.state()['Devices'][0]
        guid = '11111111-1111-1111-1111-111111111111'
        states = [self.state(PersistedGuid=guid, ClientIPAddress='192.168.50.2', StubInstanceId='synthetic-stub'),
                  self.state(PersistedGuid=guid), self.state()]
        operations = []
        async def execute(arguments):
            operations.append(arguments)
            raw = json.dumps(states.pop(0)).encode() if arguments == ['state'] else b''
            return subprocess.CompletedProcess([], 0, stdout=raw, stderr=b'')
        result = probe.summary()
        await probe.restore_usb_state(SimpleNamespace(event=mock.AsyncMock()), selected,
            {'original': original, 'bind_attempted': True, 'attach_attempted': True,
             'bound_guid': guid, 'attached_ip': '192.168.50.2'}, result, execute)
        self.assertTrue(result['usb_state_restored'])
        self.assertFalse(result['usb_cleanup_required'])
        self.assertEqual([x[0] for x in operations], ['state', 'detach', 'state', 'unbind', 'state'])
        self.assertTrue(all('--all' not in x and '--busid' not in x and '--guid' not in x for x in operations))

    async def test_persisted_unplugged_second_registration_blocks_broad_hardware_selector(self):
        selected = probe.selected_identity(inventory(), lease())
        original = self.state()['Devices'][0]
        value = self.state()
        value['Devices'].append({**original, 'InstanceId': r'USB\VID_303A&PID_1001\OTHER', 'BusId': None,
                                 'PersistedGuid': '22222222-2222-2222-2222-222222222222'})
        execute = mock.AsyncMock(return_value=subprocess.CompletedProcess([], 0, stdout=json.dumps(value).encode(), stderr=b''))
        result = probe.summary()
        with self.assertRaises(ValueError):
            await probe.restore_usb_state(SimpleNamespace(event=mock.AsyncMock()), selected,
                {'original': original, 'bind_attempted': True}, result, execute)
        self.assertEqual(execute.await_args.args, (['state'],))
        self.assertTrue(result['usb_cleanup_required'])

    async def test_existing_user_binding_is_preserved(self):
        selected = probe.selected_identity(inventory(), lease())
        guid = '33333333-3333-3333-3333-333333333333'
        value = self.state(PersistedGuid=guid)
        original = value['Devices'][0]
        execute = mock.AsyncMock(return_value=subprocess.CompletedProcess([], 0, stdout=json.dumps(value).encode(), stderr=b''))
        result = probe.summary()
        await probe.restore_usb_state(SimpleNamespace(event=mock.AsyncMock()), selected,
            {'original': original, 'bind_attempted': True}, result, execute)
        self.assertEqual(execute.await_count, 1)
        self.assertTrue(result['usb_state_restored'])


class MetadataWhitelistTests(unittest.TestCase):
    def test_main_preserves_metadata_proof_but_returns_failure_when_usb_cleanup_is_required(self):
        for cleanup_required, expected_exit in ((False, 0), (True, 1)):
            with self.subTest(cleanup_required=cleanup_required):
                result = probe.summary('controller_metadata_saved', details_saved_on_nas=True,
                    lease_mac_matches=True, flash_size_known=True, normal_reset_requested=True,
                    usb_state_restored=not cleanup_required, usb_cleanup_required=cleanup_required)
                completed = subprocess.CompletedProcess([], 0, stdout=json.dumps(result).encode(), stderr=b'')
                output = io.StringIO()
                with mock.patch.object(probe.subprocess, 'run', return_value=completed) as launch, redirect_stdout(output):
                    self.assertEqual(probe.main(['--probe']), expected_exit)
                launch.assert_called_once()
                returned = json.loads(output.getvalue())
                self.assertEqual(returned['status'], 'controller_metadata_saved')
                self.assertTrue(returned['lease_mac_matches'])
                self.assertTrue(returned['flash_size_known'])
                self.assertEqual(returned['usb_cleanup_required'], cleanup_required)

    def test_matching_probe_only_reads_metadata_and_uses_documented_native_reset(self):
        esp, events = FakeEsp(), []
        commands = FakeCommands(esp)
        result = probe.probe_metadata('/dev/ttyACM0', 'aabbccddeeff', commands, lambda _label: 4194304,
                                      lambda kind, value: events.append((kind, value)))
        self.assertTrue(result['lease_mac_matches'])
        self.assertTrue(result['flash_size_known'])
        self.assertTrue(result['normal_reset_requested'])
        self.assertFalse(result['flash_read'])
        self.assertEqual(commands.calls[0], ('connect', {'port': '/dev/ttyACM0', 'baud': 115200,
                         'connect_mode': 'usb-reset', 'trace_enabled': False, 'connect_attempts': 1}))
        self.assertEqual(esp.calls, ['mac', 'security', ('reset', {'uses_usb': True}), 'close'])
        self.assertEqual(commands.calls[1:], ['attach_flash_metadata', 'size'])
        self.assertEqual(events[-1], ('normal-reset', {'requested': True, 'application_running_verified': False}))

    def test_mac_mismatch_stops_before_security_or_spi_metadata_and_requests_normal_reset(self):
        esp, state = FakeEsp(), {}
        commands = FakeCommands(esp)
        with self.assertRaises(ValueError):
            probe.probe_metadata('/dev/ttyACM0', '000000000001', commands, lambda _: 4194304,
                                 lambda *_args: None, state)
        self.assertTrue(state['normal_reset_requested'])
        self.assertFalse(state['lease_mac_matches'])
        self.assertNotIn('security', esp.calls)
        self.assertEqual(len(commands.calls), 1)

    def test_unknown_size_has_no_default_and_stub_or_restricted_mode_never_proceeds(self):
        esp, commands = FakeEsp(), FakeCommands(FakeEsp())
        commands.esp = esp
        commands.detect_flash_size = lambda _: 'unknown'
        with self.assertRaises(ValueError):
            probe.probe_metadata('/dev/ttyACM0', 'aabbccddeeff', commands, lambda _: 4194304, lambda *_: None)
        for field in ('IS_STUB', 'secure_download_mode'):
            esp = FakeEsp(); setattr(esp, field, True); commands = FakeCommands(esp)
            with self.subTest(field=field), self.assertRaises(ValueError):
                probe.probe_metadata('/dev/ttyACM0', 'aabbccddeeff', commands, lambda _: 4194304, lambda *_: None)
            self.assertNotIn('mac', esp.calls)
            self.assertEqual(len(commands.calls), 1)

    def test_lost_nas_ack_stops_normal_probe_progress_but_allows_reset_close_cleanup(self):
        esp, state = FakeEsp(), {}
        commands = FakeCommands(esp)
        def emit(kind, value):
            if kind == 'identity': raise OSError('synthetic NAS ACK lost')
        with self.assertRaises(OSError):
            probe.probe_metadata('/dev/ttyACM0', 'aabbccddeeff', commands,
                                 lambda _: 4194304, emit, state)
        self.assertNotIn('security', esp.calls)
        self.assertEqual(len(commands.calls), 1)
        self.assertTrue(state['normal_reset_requested'])
        self.assertEqual(esp.calls[-1], 'close')

    def test_failure_latch_is_checked_before_every_new_metadata_operation(self):
        esp, state = FakeEsp(), {}
        commands = FakeCommands(esp)
        failed = False
        def emit(kind, value):
            nonlocal failed
            if kind == 'identity': failed = True
        def check():
            if failed: raise RuntimeError('synthetic NAS failed')
        with self.assertRaises(RuntimeError):
            probe.probe_metadata('/dev/ttyACM0', 'aabbccddeeff', commands,
                                 lambda _: 4194304, emit, state, check)
        self.assertNotIn('security', esp.calls)
        self.assertEqual(len(commands.calls), 1)
        self.assertTrue(state['normal_reset_requested'])

    def test_unexpected_library_output_is_bounded_private_memory_and_summary_rejects_payloads(self):
        console = probe.PrivateConsole()
        console.write('synthetic private output')
        with self.assertRaises(ValueError): console.write('x' * probe.MAX_EVENT)
        value = probe.summary('controller_metadata_saved', details_saved_on_nas=True)
        self.assertEqual(probe.validate_summary(value), value)
        for changed in ({**value, 'device': 'synthetic secret'}, {**value, 'flash_read': True}, {**value, 'status': 'private text'}):
            with self.subTest(), self.assertRaises(ValueError): probe.validate_summary(changed)

    def test_remote_writer_protects_process_before_private_reads_and_has_no_flash_api(self):
        compile('from contextlib import suppress\nSTORAGE_SOURCE=""\n' + probe.NAS_SERVER, 'synthetic-server', 'exec')
        self.assertLess(probe.NAS_SERVER.index('prctl(4, 0'), probe.NAS_SERVER.index('inventory_raw=read'))
        self.assertLess(probe.NAS_SERVER.index('memory.swap.max'), probe.NAS_SERVER.index('inventory_raw=read'))
        source = __import__('inspect').getsource(probe.probe_metadata)
        for forbidden in ('read_flash(', 'write_flash(', 'erase_flash(', 'run_stub(', 'burn_'):
            self.assertNotIn(forbidden, source)


if __name__ == '__main__': unittest.main()
