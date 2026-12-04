"""Synthetic exact-target reconnect authentication and cleanup regressions."""
import asyncio
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from healthdb import bangle_agent as agent, bangle_capture


PROFILE = {"model": "Bangle.js 2", "model_confirmed": True,
           "address": "00:00:00:00:00:01", "adapter_controller_address": "00:00:00:00:00:02",
           "confirmed_firmware": "synthetic-firmware"}
CONTROLLER = {"name": "hci7", "address": PROFILE["adapter_controller_address"]}
SECURITY = {"physical_passkey_configured": True, "programmable_enabled_confirmed": True,
            "passkey": "000123"}
TARGET = "/org/bluez/hci7/dev_00_00_00_00_00_01"


class Rejected(Exception):
    pass


class Service:
    def __init__(self, name):
        self.name = name


def fake_modules(bus=None):
    class MessageBus:
        def __init__(self, **kwargs):
            pass
        async def connect(self):
            return bus
    return {"dbus_fast": SimpleNamespace(BusType=SimpleNamespace(SYSTEM=1), DBusError=Rejected),
            "dbus_fast.aio": SimpleNamespace(MessageBus=MessageBus),
            "dbus_fast.service": SimpleNamespace(ServiceInterface=Service, method=lambda:lambda f:f)}


class PasskeyDispatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = []
        self.verify = mock.AsyncMock()
        patcher = mock.patch.dict(sys.modules, fake_modules())
        patcher.start();self.addCleanup(patcher.stop)
        self.handler = agent.passkey_agent(TARGET, SECURITY, self.events.append, self.verify)

    async def test_exact_selected_path_rechecks_identity_and_returns_known_code(self):
        self.assertEqual(await self.handler.RequestPasskey(TARGET), 123)
        self.verify.assert_awaited_once()
        self.assertEqual(self.events, ["passkey_requested"])

    async def test_other_watch_or_same_watch_on_another_controller_never_receives_code(self):
        for target in (TARGET.replace("hci7", "hci0"), TARGET.replace("00_00_00_00_00_01", "00_00_00_00_00_03")):
            with self.subTest(target=target), self.assertRaises(Rejected):
                await self.handler.RequestPasskey(target)
        self.verify.assert_not_awaited()
        self.assertEqual(self.events, ["foreign_target_rejected"] * 2)

    async def test_changed_controller_or_missing_bond_prevents_passkey_return(self):
        self.verify.side_effect = RuntimeError("Synthetic identity changed")
        with self.assertRaises(RuntimeError):
            await self.handler.RequestPasskey(TARGET)
        self.assertNotIn("passkey_requested", self.events)

    async def test_justworks_legacy_and_unsolicited_services_are_always_rejected(self):
        for name, args in (("RequestConfirmation", (TARGET, 1)), ("RequestAuthorization", (TARGET,)),
                           ("RequestPinCode", (TARGET,)), ("AuthorizeService", (TARGET, "synthetic-service")),
                           ("AuthorizeService", ("/synthetic/foreign", "synthetic-service"))):
            with self.subTest(method=name), self.assertRaises(Rejected):
                getattr(self.handler, name)(*args)
        self.verify.assert_not_awaited()


class ContextCleanupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="synthetic-bangle-agent-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.actions = []
        self.state = {}
        self.managed = {TARGET:{"org.bluez.Device1":{"Connected":SimpleNamespace(value=False)}}}
        self.manager = SimpleNamespace(
            call_register_agent=mock.AsyncMock(side_effect=lambda *args:self.actions.append("register")),
            call_request_default_agent=mock.AsyncMock(side_effect=lambda *args:self.actions.append("default")),
            call_unregister_agent=mock.AsyncMock(side_effect=lambda *args:self.actions.append("unregister")))
        objects = SimpleNamespace(call_get_managed_objects=mock.AsyncMock(side_effect=lambda:self.managed))
        class Proxy:
            def get_interface(inner, name):
                return {"org.bluez.AgentManager1":self.manager, "org.freedesktop.DBus.ObjectManager":objects}[name]
        self.bus = SimpleNamespace(introspect=mock.AsyncMock(), get_proxy_object=mock.Mock(return_value=Proxy()),
            export=lambda path, handler:self.state.update(path=path, handler=handler),
            unexport=mock.Mock(), disconnect=lambda:self.actions.append("disconnect"))
        patches = [mock.patch.dict(sys.modules, fake_modules(self.bus)),
                   mock.patch.object(agent, "protect_runtime"),
                   mock.patch.object(agent, "agent_lock", side_effect=lambda:nullcontext()),
                   mock.patch.object(agent, "checked_security", return_value=SECURITY),
                   mock.patch.object(agent, "preserve_bond"),
                   mock.patch.object(agent, "require_identity", new=mock.AsyncMock()),
                   mock.patch.object(agent, "require_nas_path", side_effect=Path),
                   mock.patch.object(bangle_capture, "save_json")]
        self.mocks = [patch.start() for patch in patches]
        for patch in patches:self.addCleanup(patch.stop)

    def context(self):
        return agent.reconnect_agent(self.root, PROFILE, CONTROLLER, self.root / "run")

    async def test_default_covers_notify_and_initial_proof_then_releases_before_later_work(self):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            async with self.context():
                self.actions.append("connect")
                self.actions.append("notify")
                self.assertEqual(await self.state["handler"].RequestPasskey(TARGET), 123)
                self.actions.append("live_proof")
            self.actions.append("later_uart")
        self.assertEqual(self.actions, ["register", "default", "connect", "notify", "live_proof", "unregister", "disconnect", "later_uart"])
        self.assertEqual(output.getvalue() + errors.getvalue(), "")
        self.manager.call_register_agent.assert_awaited_once_with(self.state["path"], "KeyboardOnly")
        self.manager.call_request_default_agent.assert_awaited_once_with(self.state["path"])
        saved = self.mocks[-1].call_args.args[1]
        self.assertNotIn(SECURITY["passkey"], json.dumps(saved))
        self.assertEqual(saved["events"][-1]["event"], "agent_bus_disconnected")

    async def test_late_passkey_and_mask7_wait_keep_default_agent_until_actual_bonded_proof(self):
        states=[{'board':'BANGLEJS2','firmware':PROFILE['confirmed_firmware'],
                 'connected':True,'encrypted':True,'mitm_protected':True,'bonded':bonded}
                for bonded in (False,True)]
        async def probe():
            self.assertNotIn('unregister',self.actions)
            if len(states)==1:
                self.assertEqual(await self.state['handler'].RequestPasskey(TARGET),123)
            return states.pop(0)
        async with self.context():
            actual=await agent.wait_authenticated(probe,PROFILE,self.root/'proof',interval=0)
            self.assertTrue(actual['bonded'])
            self.assertNotIn('unregister',self.actions)
        self.assertEqual(self.actions[-2:],['unregister','disconnect'])

    async def test_persistent_mask7_times_out_without_treating_host_bond_as_live_proof(self):
        state={'board':'BANGLEJS2','firmware':PROFILE['confirmed_firmware'],
               'connected':True,'encrypted':True,'mitm_protected':True,'bonded':False}
        async with self.context():
            with self.assertRaises(ValueError):
                await agent.wait_authenticated(mock.AsyncMock(return_value=state),PROFILE,
                                               self.root/'proof',timeout=.02,interval=.001)
        saved=[call.args[1] for call in self.mocks[-1].call_args_list if 'verified' in call.args[1]][-1]
        self.assertFalse(saved['verified']);self.assertTrue(saved['timed_out'])
        self.assertEqual(self.actions[-2:],['unregister','disconnect'])

    async def test_body_failure_still_unregisters_and_disconnects(self):
        with self.assertRaises(ValueError):
            async with self.context():
                raise ValueError("Synthetic connect failed")
        self.assertEqual(self.actions[-2:], ["unregister", "disconnect"])

    async def test_cancellation_still_unregisters_and_disconnects(self):
        with self.assertRaises(asyncio.CancelledError):
            async with self.context():
                raise asyncio.CancelledError()
        self.assertEqual(self.actions[-2:], ["unregister", "disconnect"])

    async def test_default_request_failure_cannot_leave_registered_agent(self):
        self.manager.call_request_default_agent.side_effect = RuntimeError("Synthetic denial")
        with self.assertRaises(RuntimeError):
            async with self.context():
                self.fail("Must not connect without default dispatch")
        self.manager.call_unregister_agent.assert_awaited_once()
        self.assertEqual(self.actions[-1], "disconnect")

    async def test_unregister_failure_still_closes_bus_for_bluez_owner_cleanup(self):
        self.manager.call_unregister_agent.side_effect = RuntimeError("Synthetic transport failure")
        async with self.context():
            pass
        self.assertEqual(self.actions[-1], "disconnect")
        self.bus.unexport.assert_called_once()

    async def test_cancellation_during_unregister_still_closes_the_owning_bus(self):
        self.manager.call_unregister_agent.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            async with self.context():
                pass
        self.assertEqual(self.actions[-1], "disconnect")
        self.bus.unexport.assert_called_once()

    async def test_foreign_peer_prevents_default_change(self):
        for path in ("/org/bluez/hci0/dev_00_00_00_00_00_09",):
            with self.subTest(path=path):
                self.managed[path] = {"org.bluez.Device1":{"Connected":SimpleNamespace(value=True)}}
                with self.assertRaises(RuntimeError):
                    async with self.context():
                        self.fail("Active peers must not be interrupted")
                self.managed[path]["org.bluez.Device1"]["Connected"].value = False
        self.manager.call_register_agent.assert_not_awaited()
        self.manager.call_request_default_agent.assert_not_awaited()

    async def test_selected_existing_link_can_be_attached_without_stranding_a_crashed_reader(self):
        self.managed[TARGET]["org.bluez.Device1"]["Connected"].value = True
        async with self.context():
            self.actions.append("attach_selected_link")
        self.assertIn("attach_selected_link", self.actions)
        self.assertEqual(self.actions[-2:], ["unregister", "disconnect"])


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux flock runtime")
class OperationLockTests(unittest.TestCase):
    def test_complete_operations_exclude_each_other_without_deadlocking_agent_lock(self):
        with tempfile.TemporaryDirectory(prefix="synthetic-bangle-flock-") as temporary, \
                mock.patch.object(agent, "private_runtime_directory", return_value=Path(temporary)), \
                mock.patch.object(agent, "gateway_name", return_value="synthetic-gateway"):
            with agent.watch_operation_lock():
                with self.assertRaises(BlockingIOError):
                    with agent.watch_operation_lock():
                        self.fail("A concurrent watch operation must not enter")
                with agent.agent_lock():
                    pass
            with agent.watch_operation_lock():
                pass


class NasGateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="synthetic-agent-nas-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.security_file = self.root / "devices" / "bangle2" / "install-security.json"
        self.security_file.parent.mkdir(parents=True)
        self.security_file.write_text(json.dumps(SECURITY))
        for patch in (mock.patch.object(agent, "require_nas_path", side_effect=Path),
                      mock.patch.object(bangle_capture, "require_bluetooth_nas_storage"),
                      mock.patch.object(bangle_capture, "bond_saved_on_nas", return_value=True)):
            patch.start();self.addCleanup(patch.stop)

    def test_physical_passkey_and_authenticated_controller_scoped_bond_are_required(self):
        self.assertEqual(agent.checked_security(self.root, PROFILE, CONTROLLER), SECURITY)
        for changes in ({"physical_passkey_configured":False}, {"programmable_enabled_confirmed":False},
                        {"passkey":None}, {"passkey":"123"}, {"passkey":123456}):
            self.security_file.write_text(json.dumps(dict(SECURITY, **changes)))
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                agent.checked_security(self.root, PROFILE, CONTROLLER)
        self.security_file.write_text(json.dumps(SECURITY))
        with mock.patch.object(bangle_capture, "bond_saved_on_nas", return_value=False), self.assertRaises(ValueError):
            agent.checked_security(self.root, PROFILE, CONTROLLER)

    def test_different_controller_or_unconfirmed_model_is_rejected(self):
        for changes in ({"model_confirmed":False}, {"confirmed_firmware":None},
                        {"adapter_controller_address":"00:00:00:00:00:03"}, {"address":"invalid"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                agent.checked_security(self.root, dict(PROFILE, **changes), CONTROLLER)

    def test_nas_unavailable_stops_before_reading_credentials(self):
        with mock.patch.object(bangle_capture, "require_bluetooth_nas_storage", side_effect=RuntimeError("Synthetic NAS absent")), \
                mock.patch.object(agent.Path, "read_text") as read, self.assertRaises(RuntimeError):
            agent.checked_security(self.root, PROFILE, CONTROLLER)
        read.assert_not_called()


class BondSnapshotTests(unittest.TestCase):
    def test_exact_selected_bond_and_cache_survive_without_touching_other_devices(self):
        with tempfile.TemporaryDirectory(prefix="synthetic-agent-bond-") as temporary:
            root = Path(temporary).resolve()
            def guard(value):
                path = Path(value)
                return Path(path.anchor).joinpath(*(part.replace(":", "_") for part in path.parts[1:]))
            base = root / "bluetooth"
            source = guard(base / CONTROLLER["address"] / PROFILE["address"])
            source.mkdir(parents=True)
            raw = b"[LongTermKey]\nKey=00000000000000000000000000000000\nAuthenticated=1\n"
            (source / "info").write_bytes(raw)
            cache = guard(source.parent / "cache" / PROFILE["address"])
            cache.parent.mkdir();cache.write_bytes(b"synthetic cache")
            other = source.parent / "other-device"
            other.mkdir();(other / "info").write_bytes(b"synthetic other bond")
            with mock.patch.object(agent, "require_nas_path", side_effect=guard), \
                    mock.patch.object(agent, "bluetooth_directory", return_value=base):
                agent.preserve_bond(root, PROFILE, CONTROLLER)
                agent.preserve_bond(root, PROFILE, CONTROLLER)
                snapshots = list((root / "devices" / "bangle2" / "bond-snapshots").iterdir())
                self.assertEqual(len(snapshots), 1)
                snapshot = snapshots[0]
                self.assertEqual((snapshot / "info").read_bytes(), raw)
                self.assertEqual((snapshot / "cache" / PROFILE["address"].replace(":", "_")).read_bytes(), b"synthetic cache")
                self.assertEqual((other / "info").read_bytes(), b"synthetic other bond")
                (snapshot / "info").write_bytes(b"synthetic corrupt backup")
                with self.assertRaises(OSError):
                    agent.preserve_bond(root, PROFILE, CONTROLLER)


if __name__ == "__main__":
    unittest.main()
