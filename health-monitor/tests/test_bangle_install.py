"""Synthetic installer safety, exact file preservation and application pairing."""

import asyncio
import base64
from contextlib import asynccontextmanager, nullcontext
import importlib.util
import json
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock


spec = importlib.util.spec_from_file_location("prepared_bangle_installer", Path(__file__).resolve().parents[1] / "tools" / "install_bangle.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class StorageRPC:
    def __init__(self, prior=b"synthetic old logger", *, fail_write=False, corrupt_stage=False):
        self.files = {} if prior is None else {installer.TARGET: prior}
        self.writes = []
        self.fail_write = fail_write
        self.corrupt_stage = corrupt_stage
        self.before_write = lambda: None

    async def ask(self, expression, **kwargs):
        if expression.startswith("var s=require('Storage').read("):
            name = json.loads(re.search(r"read\((\"[^\"]+\")\)", expression)[1])
            raw = self.files.get(name)
            return {"exists": raw is not None, "length": len(raw) if raw is not None else 0}
        if expression.startswith("return btoa("):
            match = re.search(r"read\((\"[^\"]+\"),(\d+),(\d+)\)", expression)
            name, offset, length = json.loads(match[1]), int(match[2]), int(match[3])
            raw = bytes(self.files[name][offset:offset + length])
            if self.corrupt_stage and name != installer.TARGET:
                raw = b"X" + raw[1:]
            return base64.b64encode(raw).decode("ascii")
        self.before_write()
        if self.fail_write:
            raise OSError("synthetic rejected write")
        chunk = re.search(r"s.write\((\"[^\"]+\"),atob\((\"[^\"]+\")\),(\d+),(\d+)\)", expression)
        if chunk:
            name, data, offset, total = json.loads(chunk[1]), base64.b64decode(json.loads(chunk[2])), int(chunk[3]), int(chunk[4])
            if offset == 0:
                self.files[name] = bytearray(b"\xff" * total)
            self.files[name][offset:offset + len(data)] = data
            self.writes.append(name)
            return True
        promoted = re.search(r"s.write\((\"[^\"]+\"),s.read\((\"[^\"]+\")\)\)", expression)
        if promoted:
            target, stage = json.loads(promoted[1]), json.loads(promoted[2])
            self.files[target] = bytes(self.files[stage])
            self.writes.append(target)
            return True
        raise AssertionError("Unexpected synthetic RPC expression")


class BangleInstallTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="synthetic-bangle-install-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.directory = self.root / "synthetic-run"
        self.directory.mkdir()
        for module in (installer, sys.modules["healthdb.bangle_capture"], sys.modules["healthdb.bangle_agent"]):
            guard = mock.patch.object(module, "require_nas_path", side_effect=Path)
            guard.start()
            self.addCleanup(guard.stop)

    async def test_prior_exact_bytes_are_durable_before_any_watch_write(self):
        prior = b"synthetic prior\x00\xff"
        requested = b"/* synthetic new logger */\n" * 20
        rpc = StorageRPC(prior)

        def check_preserved():
            self.assertEqual((self.directory / "prior-healthmon.boot.js").read_bytes(), prior)
            self.assertEqual((self.directory / "requested-healthmon.boot.js").read_bytes(), requested)

        rpc.before_write = check_preserved
        result = await installer.install_file(rpc, requested, self.directory)
        self.assertEqual(result, "installed_verified_not_started")
        self.assertEqual(rpc.files[installer.TARGET], requested)
        self.assertTrue(all(name == installer.TARGET or re.fullmatch(r"hmi-[0-9a-f]{12}\.tmp", name) for name in rpc.writes))
        receipt = json.loads((self.directory / "receipt.json").read_text())
        self.assertEqual(receipt["status"], result)
        self.assertEqual(receipt["prior_sha256"], installer.hashlib.sha256(prior).hexdigest())

    async def test_identical_install_performs_no_watch_write(self):
        raw = b"synthetic identical code"
        rpc = StorageRPC(raw)
        self.assertEqual(await installer.install_file(rpc, raw, self.directory), "already_installed_verified")
        self.assertEqual(rpc.writes, [])

    async def test_bad_stage_readback_never_promotes_target_and_receipt_is_failed(self):
        rpc = StorageRPC(corrupt_stage=True)
        prior = rpc.files[installer.TARGET]
        with self.assertRaises(ValueError):
            await installer.install_file(rpc, b"synthetic new", self.directory)
        self.assertEqual(rpc.files[installer.TARGET], prior)
        self.assertNotIn(installer.TARGET, rpc.writes)
        self.assertEqual(json.loads((self.directory / "receipt.json").read_text())["status"], "install_failed")

    async def test_rejected_write_preserves_prior_and_explicit_failure_receipt(self):
        rpc = StorageRPC(fail_write=True)
        prior = rpc.files[installer.TARGET]
        with self.assertRaises(OSError):
            await installer.install_file(rpc, b"synthetic new", self.directory)
        self.assertEqual(rpc.files[installer.TARGET], prior)
        self.assertEqual((self.directory / "prior-healthmon.boot.js").read_bytes(), prior)
        self.assertEqual(json.loads((self.directory / "receipt.json").read_text())["status"], "install_failed")

    async def test_no_prior_file_is_distinguished_from_empty_prior_file(self):
        rpc = StorageRPC(None)
        await installer.install_file(rpc, b"synthetic code", self.directory)
        self.assertFalse((self.directory / "prior-healthmon.boot.js").exists())
        self.assertFalse(json.loads((self.directory / "receipt.json").read_text())["prior_exists"])

    async def test_other_filename_and_oversized_source_are_rejected(self):
        rpc = mock.Mock()
        with self.assertRaises(ValueError):
            await installer.read_file(rpc, "setting.json", 1000)
        rpc.ask.assert_not_called()
        with self.assertRaises(ValueError):
            await installer.install_file(rpc, b"x" * (installer.MAX_APP_BYTES + 1), self.directory)
        rpc.ask.assert_not_called()

    async def test_default_plan_has_no_radio_resolution_or_file_upload(self):
        source = self.root / installer.TARGET
        source.write_bytes(b"/* synthetic source */")
        with mock.patch.object(installer, "data_root", return_value=self.root), \
             mock.patch.object(installer, "require_bluetooth_nas_storage"), \
             mock.patch.object(installer, "load_profile", return_value={}), \
             mock.patch.object(installer, "resolve_identity", new=mock.AsyncMock()) as resolve:
            result = await installer.run("plan", source)
        self.assertEqual(result, {"status": "install_plan_prepared", "details_saved_on_nas": True})
        resolve.assert_not_called()
        security = json.loads((self.root / "devices" / "bangle2" / "install-security.json").read_text())
        self.assertIsNone(security["passkey"])
        self.assertFalse(security["installer_changes_allowed"])

    async def test_active_insecure_link_prevents_all_storage_access(self):
        @asynccontextmanager
        async def agent_context(*args):
            yield
        client = SimpleNamespace(connect=mock.AsyncMock(), disconnect=mock.AsyncMock())
        rpc = SimpleNamespace(start=mock.AsyncMock(), close=mock.AsyncMock(),
                              ask=mock.AsyncMock(return_value={"board": "BANGLEJS2", "firmware": "synthetic", "connected": True,
                                                              "encrypted": False, "mitm_protected": False, "bonded": True}))
        with mock.patch.dict(sys.modules, {"bleak": SimpleNamespace(BleakClient=mock.Mock(return_value=client))}), \
             mock.patch.object(installer, "bond_saved_on_nas", return_value=True), \
             mock.patch.object(installer, "find_watch", new=mock.AsyncMock()), \
             mock.patch.object(installer, "reconnect_agent", side_effect=agent_context), \
             mock.patch.object(installer, "watch_operation_lock", side_effect=nullcontext), \
             mock.patch.object(installer, "require_identity", new=mock.AsyncMock()), \
             mock.patch.object(installer, "UART", return_value=rpc), \
             mock.patch.object(installer, "install_file", new=mock.AsyncMock()) as install:
            with self.assertRaises(ValueError):
                await installer.install_watch(self.root, {"address": "00:00:00:00:00:03", "confirmed_firmware": "synthetic"},
                                              {"name": "hci1", "address": "00:00:00:00:00:02"}, b"synthetic", self.directory)
        install.assert_not_called()
        self.assertEqual(rpc.ask.await_count, 1)
        self.assertNotIn("Storage", rpc.ask.call_args.args[0])
        client.disconnect.assert_awaited_once()

    async def test_agent_remains_active_for_notify_and_delayed_bonded_proof_only(self):
        active=False;events=[]
        @asynccontextmanager
        async def agent_context(*args):
            nonlocal active
            active=True;events.append('agent_enter')
            try:yield
            finally:active=False;events.append('agent_exit')
        async def connect():self.assertTrue(active);events.append('connect')
        async def notify():self.assertTrue(active);events.append('notify')
        count=0
        async def proof(*args,**kwargs):
            nonlocal count
            self.assertTrue(active);count+=1;events.append('proof')
            return {'board':'BANGLEJS2','firmware':'synthetic','connected':True,'encrypted':True,
                    'mitm_protected':True,'bonded':count>1}
        async def install(*args):self.assertFalse(active);events.append('storage');return 'installed_verified_not_started'
        client=SimpleNamespace(connect=connect,disconnect=mock.AsyncMock())
        rpc=SimpleNamespace(start=notify,ask=proof,close=mock.AsyncMock())
        with mock.patch.dict(sys.modules,{'bleak':SimpleNamespace(BleakClient=mock.Mock(return_value=client))}), \
             mock.patch.object(installer,'bond_saved_on_nas',return_value=True), \
             mock.patch.object(installer,'find_watch',new=mock.AsyncMock()), \
             mock.patch.object(installer,'reconnect_agent',side_effect=agent_context), \
             mock.patch.object(installer,'watch_operation_lock',side_effect=nullcontext), \
             mock.patch.object(installer,'require_identity',new=mock.AsyncMock()), \
             mock.patch.object(installer,'UART',return_value=rpc), \
             mock.patch.object(installer,'install_file',side_effect=install):
            await installer.install_watch(self.root,{'address':'00:00:00:00:00:03','confirmed_firmware':'synthetic'},
                                          {'name':'hci1','address':'00:00:00:00:00:02'},b'synthetic',self.directory)
        self.assertEqual(events,['agent_enter','connect','notify','proof','proof','agent_exit','storage'])

    async def test_notification_is_flushed_before_rpc_result_is_dispatched(self):
        class Client:
            def __init__(self):
                self.command = bytearray()
            async def start_notify(self, _uuid, callback):
                self.callback = callback
            async def stop_notify(self, _uuid):
                pass
            async def write_gatt_char(self, _uuid, part, response):
                self.command.extend(part)
                if part.endswith(b"\n"):
                    request = re.search(rb'id:"([a-f0-9]{16})"', self.command)[1].decode()
                    self.callback(None, b"HMIN1 " + json.dumps({"id": request, "ok": True, "value": "synthetic"}).encode() + b"\n")
        client = Client()
        rpc = installer.UART(client, self.directory)
        await rpc.start()
        try:
            result = await rpc.ask("return 'synthetic';")
            self.assertEqual(result, "synthetic")
            events = [json.loads(line) for line in (self.directory / "uart.jsonl").read_text().splitlines()]
            self.assertIn(b"HMIN1", bytes.fromhex(events[-1]["raw_hex"]))
            self.assertTrue(client.command.startswith(b"\x10"))
            self.assertIn(b"mitm_protected", client.command)
        finally:
            await rpc.close()

    async def test_pairing_agent_uses_only_selected_passkey_and_never_default_agent(self):
        target = "/org/bluez/hci1/dev_00_00_00_00_00_03"
        state = {}
        class DBusError(Exception):
            pass
        class Service:
            def __init__(self, name):
                self.name = name
        manager = SimpleNamespace(call_register_agent=mock.AsyncMock(),
                                  call_unregister_agent=mock.AsyncMock(),
                                  call_request_default_agent=mock.AsyncMock())
        properties = SimpleNamespace(call_get=mock.AsyncMock(return_value=SimpleNamespace(value=False)))
        async def pair():
            agent = state["agent"]
            self.assertEqual(agent.RequestPasskey(target), 1)
            with self.assertRaises(DBusError):
                agent.RequestPasskey("/org/bluez/hci0/dev_00_00_00_00_00_03")
            with self.assertRaises(DBusError):
                agent.RequestAuthorization(target)
            with self.assertRaises(DBusError):
                agent.RequestConfirmation(target, 1)
        device = SimpleNamespace(call_pair=mock.AsyncMock(side_effect=pair),
                                 call_cancel_pairing=mock.AsyncMock(), call_disconnect=mock.AsyncMock())
        class Proxy:
            def get_interface(self, name):
                return {"org.bluez.AgentManager1": manager, "org.bluez.Device1": device,
                        "org.freedesktop.DBus.Properties": properties}[name]
        bus = SimpleNamespace(introspect=mock.AsyncMock(), get_proxy_object=mock.Mock(return_value=Proxy()),
                              export=lambda path, agent: state.update(agent=agent),
                              unexport=mock.Mock(), disconnect=mock.Mock())
        class MessageBus:
            def __init__(self, **kwargs):
                pass
            async def connect(self):
                return bus
        modules = {
            "dbus_fast": SimpleNamespace(BusType=SimpleNamespace(SYSTEM=1), DBusError=DBusError),
            "dbus_fast.aio": SimpleNamespace(MessageBus=MessageBus),
            "dbus_fast.service": SimpleNamespace(ServiceInterface=Service, method=lambda: lambda function: function),
        }
        with mock.patch.dict(sys.modules, modules), \
             mock.patch.object(installer, "bond_saved_on_nas", side_effect=[False, True]), \
             mock.patch.object(installer, "find_watch", new=mock.AsyncMock()), \
             mock.patch.object(installer, "require_identity", new=mock.AsyncMock()):
            result = await installer.pair_watch(self.root, {"address": "00:00:00:00:00:03"},
                                                {"passkey": "000001"},
                                                {"name": "hci1", "address": "00:00:00:00:00:02"})
        self.assertEqual(result, "authenticated_pairing_saved_on_nas")
        manager.call_register_agent.assert_awaited_once_with("/health_monitor/bangle_install_agent", "KeyboardOnly")
        manager.call_request_default_agent.assert_not_awaited()
        manager.call_unregister_agent.assert_awaited_once()
        device.call_disconnect.assert_awaited_once()
        bus.disconnect.assert_called_once()


class BangleInstallPolicyTests(unittest.TestCase):
    def test_approved_source_is_a_single_file_with_a_literal_private_configuration(self):
        raw = b'prefix\n  var config = S.readJSON("hmon.config.json", 1) || {};\nsuffix'
        profile = {"temporary_backlog_allowed": True, "automatic_sync_allowed": True,
                   "clock_sync_allowed": True, "adapter_controller_address": "00:00:00:00:00:ab"}
        actual = installer.approved_logger_source(raw, profile)
        self.assertTrue(actual.startswith(b'prefix\n  var config = '))
        self.assertTrue(actual.endswith(b'\nsuffix'))
        config = json.loads(actual.split(b'var config = ', 1)[1].rsplit(b';\nsuffix', 1)[0])
        self.assertEqual(config, {"backlog": True, "maxBytes": 262144,
                                 "trustedHost": "00:00:00:00:00:AB", "allowTimeSync": True})
        self.assertIn(b'S.readJSON', raw)
        self.assertNotIn(b'S.readJSON', actual)

    def test_approved_source_requires_each_explicit_permission_and_exact_controller(self):
        raw = b'var config = S.readJSON("hmon.config.json", 1) || {};'
        profile = {"temporary_backlog_allowed": True, "automatic_sync_allowed": True,
                   "clock_sync_allowed": True, "adapter_controller_address": "00:00:00:00:00:02"}
        for key in ("temporary_backlog_allowed", "automatic_sync_allowed", "clock_sync_allowed"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                installer.approved_logger_source(raw, dict(profile, **{key: False}))
        with self.assertRaises(ValueError):
            installer.approved_logger_source(raw, dict(profile, adapter_controller_address='untrusted'))
        for source in (b'unknown app', raw + raw, raw + b'x' * installer.MAX_APP_BYTES):
            with self.subTest(length=len(source)), self.assertRaises(ValueError):
                installer.approved_logger_source(source, profile)

    def test_new_security_gate_defaults_do_not_overwrite_existing_private_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'devices' / 'bangle2' / 'install-security.json'
            path.parent.mkdir(parents=True)
            previous = {'physical_passkey_configured': True, 'passkey': '000123', 'private_note': 'synthetic'}
            path.write_text(json.dumps(previous))
            with mock.patch.object(installer, 'require_nas_path', side_effect=Path), \
                 mock.patch('healthdb.bangle_capture.require_nas_path', side_effect=Path):
                actual = installer.load_security(root)
            self.assertEqual(actual['passkey'], previous['passkey'])
            self.assertTrue(actual['physical_passkey_configured'])
            self.assertFalse(actual['official_bootloader_reviewed'])
            self.assertFalse(actual['installer_changes_allowed'])
            self.assertEqual(actual['private_note'], 'synthetic')
            self.assertEqual(json.loads(path.read_text()), actual)

    def test_secret_and_physical_gates_fail_closed(self):
        profile = {"model": "Bangle.js 2", "model_confirmed": True, "address": "00:00:00:00:00:01",
                   "adapter_controller_address": "00:00:00:00:00:02", "confirmed_firmware": "synthetic"}
        security = installer.security_template()
        with self.assertRaises(ValueError):
            installer.validate_profile(profile, security, pairing=True)
        security.update(physical_passkey_configured=True, programmable_enabled_confirmed=True,
                        factory_logging_reviewed=True, passkey="000001")
        installer.validate_profile(profile, security, pairing=True)
        with self.assertRaises(ValueError):
            installer.validate_profile(profile, security)
        security.update(installer_changes_allowed=True, official_bootloader_reviewed=True)
        installer.validate_profile(profile, security)

    def test_rpc_has_no_reset_erase_load_or_clock_mutation(self):
        raw = installer.rpc_command("return true;", "a" * 16)
        for forbidden in (b"eraseAll", b"reset(", b"setTime(", b"load(", b"save("):
            self.assertNotIn(forbidden, raw)
        self.assertIn(b"encrypted", raw)
        self.assertIn(b"bonded", raw)

    def test_pairing_without_file_access_precedes_logging_and_install_review(self):
        profile = {"model": "Bangle.js 2", "model_confirmed": True,
                   "address": "00:00:00:00:00:01",
                   "adapter_controller_address": "00:00:00:00:00:02",
                   "confirmed_firmware": "synthetic"}
        security = installer.security_template()
        security.update(physical_passkey_configured=True,
                        programmable_enabled_confirmed=True, passkey="000001")
        installer.validate_profile(profile, security, pairing=True)
        security.update(installer_changes_allowed=True, official_bootloader_reviewed=True)
        with self.assertRaises(ValueError):
            installer.validate_profile(profile, security)
        security["factory_logging_reviewed"] = True
        installer.validate_profile(profile, security)


if __name__ == "__main__":
    unittest.main()
