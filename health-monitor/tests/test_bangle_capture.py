"""Synthetic NAS and UART checks. Never scans or connects to a real radio."""

import asyncio
import base64
from contextlib import asynccontextmanager, nullcontext
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from healthdb import bangle_capture as capture
from healthdb import bangle_agent as agent
from healthdb import gateway_paths
from healthdb.bangle_transport import FrameDecoder, UART_NOTIFY, UART_WRITE
from healthdb.storage import StorageError


SESSION = "0123456789abcdef"
NAME = "hmon-" + SESSION + ".log"


def profile():
    return {"model": "Bangle.js 2", "model_confirmed": True, "device_id": "synthetic-device",
            "address": "00:00:00:00:00:01", "adapter_controller_address": "00:00:00:00:00:02",
            "confirmed_firmware": "2v29", "confirmed_logger_version": "healthmon-1",
            "temporary_backlog_allowed": False, "clock_evidence": {}}


def event():
    return {"kind": "event", "record": {"schema": "bangle-health-v1", "logger_version": "healthmon-1",
            "hardware": "BANGLEJS2", "firmware": "2v29", "session_id": SESSION, "seq": 1,
            "type": "health", "device_time_ms": 1735689600000,
            "payload": {"bpm": 72, "bpmConfidence": 95, "steps": 3}}}


def frame(document):
    return b"HMON1 " + json.dumps(document, separators=(",", ":")).encode() + b"\r\n"


class FakeClient:
    def __init__(self, *, wrong_id=False, insecure=False, overflow=False, export=False, link_security=None):
        self.wrong_id, self.insecure, self.overflow = wrong_id, insecure, overflow
        self.export = export
        self.link_security = ({"connected": True, "encrypted": True,
                               "mitm_protected": not insecure, "bonded": True}
                              if link_security is None else link_security)
        self.commands, self.outgoing = [], bytearray()
        self.source = frame(event())

    async def start_notify(self, characteristic, handler):
        assert characteristic == UART_NOTIFY
        self.handler = handler
        if self.overflow:
            for _ in range(4):
                handler(None, b"synthetic fragment")

    async def stop_notify(self, characteristic):
        pass

    def emit(self, raw):
        for offset in range(0, len(raw), 31):
            self.handler(None, raw[offset:offset + 31])

    async def write_gatt_char(self, characteristic, raw, response):
        assert characteristic == UART_WRITE and response is True
        assert len(raw) <= 20
        self.outgoing.extend(raw)
        if not self.outgoing.endswith(b"\n"):
            return
        command = self.outgoing.decode()
        self.outgoing.clear()
        if 'kind:"security"' in command:
            self.commands.append('security')
            request_id = re.search(r'request_id:"([a-zA-Z0-9_-]+)"',command)[1]
            self.emit(frame({'kind':'security','request_id':'wrong' if self.wrong_id else request_id,
                             'board':'BANGLEJS2','firmware':'2v29',**self.link_security}))
            return
        match = re.search(r"HMON\.(\w+)\((.*)\);", command)
        action, args = match[1], json.loads("[" + match[2] + "]")
        self.commands.append(action)
        request_id = "wrong" if self.wrong_id else args[0]
        if action == "info":
            self.emit(frame({"kind": "info", "request_id": request_id, "schema": "bangle-health-v1",
                "hardware": "BANGLEJS2", "firmware": "2v29", "logger_version": "healthmon-1",
                "session_id": SESSION, "watch_epoch_ms": 1735689600000,
                "mode": "bounded_backlog_and_live" if self.export else "live_only",
                "link_security": self.link_security}))
            self.emit(self.source)
        elif action == "list":
            self.emit(frame({"kind": "manifest", "request_id": request_id,
                             "files": [{"name": NAME, "length": len(self.source), "active": False}]}))
        elif action == "read":
            _, name, offset, length = args
            self.emit(frame({"kind": "chunk", "request_id": request_id, "name": name, "offset": offset,
                             "data_b64": base64.b64encode(self.source[offset:offset + length]).decode()}))
        else:
            raise AssertionError("Non-read-only command")


class BangleStorageBoundaryTests(unittest.TestCase):
    def receipt(self, root, **changes):
        path = gateway_paths.bluetooth_receipt(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        value = {"status": "nas_bluetooth_storage_active", "service_pid": 42,
                 "gateway": gateway_paths.gateway_name(),
                 "bluez_directory": str(gateway_paths.bluetooth_directory(root)), **changes}
        path.write_text(json.dumps(value))
        return path

    def test_current_gateway_receipt_and_live_pid_authorize_only_its_nas_directory(self):
        with tempfile.TemporaryDirectory() as temporary, \
             patch.dict(os.environ, {"HEALTHDB_GATEWAY": "synthetic-gateway"}, clear=True):
            root = Path(temporary); receipt = self.receipt(root)
            with patch.object(capture, "require_nas_path", side_effect=Path) as guard, \
                 patch.object(capture.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="42\n")) as command:
                capture.require_bluetooth_nas_storage(root)
            self.assertEqual([item.args[0] for item in guard.call_args_list],
                             [receipt, root / "bluetooth-gateways" / "synthetic-gateway"])
            self.assertEqual(command.call_args.args[0],
                             ["systemctl", "show", "bluetooth", "--property=MainPID", "--value"])

    def test_same_pid_from_other_gateway_or_bluez_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary, \
             patch.dict(os.environ, {"HEALTHDB_GATEWAY": "synthetic-gateway"}, clear=True):
            root = Path(temporary)
            for changes in ({"gateway": "other-gateway"},
                            {"bluez_directory": str(root / "bluetooth")},
                            {"bluez_directory": str(root / "bluetooth-gateways" / "other-gateway")}):
                with self.subTest(changes=changes):
                    self.receipt(root, **changes)
                    with patch.object(capture, "require_nas_path", side_effect=Path), \
                         patch.object(capture.subprocess, "run") as command:
                        with self.assertRaises(RuntimeError): capture.require_bluetooth_nas_storage(root)
                        command.assert_not_called()

    def test_gateway_never_falls_back_to_a_valid_legacy_receipt(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.dict(os.environ, {}, clear=True): self.receipt(root)
            with patch.dict(os.environ, {"HEALTHDB_GATEWAY": "synthetic-gateway"}, clear=True), \
                 patch.object(capture, "require_nas_path", side_effect=Path), \
                 patch.object(capture.subprocess, "run") as command:
                with self.assertRaises(FileNotFoundError): capture.require_bluetooth_nas_storage(root)
                command.assert_not_called()

    def test_stale_zero_invalid_pid_or_failed_service_query_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary, \
             patch.dict(os.environ, {"HEALTHDB_GATEWAY": "synthetic-gateway"}, clear=True):
            root = Path(temporary)
            for saved, actual, code in ((41, "42", 0), (0, "0", 0), (42, "0", 0),
                                       (42, "not-a-pid", 0), (42, "42", 1),
                                       (True, "1", 0), ("42", "42", 0)):
                with self.subTest(saved=saved, actual=actual, code=code):
                    self.receipt(root, service_pid=saved)
                    with patch.object(capture, "require_nas_path", side_effect=Path), \
                         patch.object(capture.subprocess, "run", return_value=SimpleNamespace(returncode=code, stdout=actual)):
                        with self.assertRaises(RuntimeError): capture.require_bluetooth_nas_storage(root)

    def test_unset_gateway_preserves_legacy_receipt_and_bluetooth_paths(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
            root = Path(temporary); receipt = self.receipt(root)
            self.assertEqual(receipt, root / "devices" / "bluetooth-storage-setup.json")
            with patch.object(capture, "require_nas_path", side_effect=Path) as guard, \
                 patch.object(capture.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="42")):
                capture.require_bluetooth_nas_storage(root)
            self.assertEqual(guard.call_args.args[0], root / "bluetooth")

    def test_authenticated_bond_cannot_be_borrowed_from_legacy_or_another_gateway(self):
        address, controller = "00:00:00:00:00:01", "00:00:00:00:00:02"
        value = "[LongTermKey]\nKey=" + "A" * 32 + "\nAuthenticated=1\n"
        with tempfile.TemporaryDirectory() as temporary, \
             patch.dict(os.environ, {"HEALTHDB_GATEWAY": "synthetic-gateway"}, clear=True):
            root = Path(temporary)
            selected = gateway_paths.bluetooth_directory(root)
            views = {directory: Mock() for directory in (
                selected, root / "bluetooth", root / "bluetooth-gateways" / "other-gateway")}
            # Colon-delimited MACs are glob patterns only, never Windows filenames.
            for index, (directory, view) in enumerate(views.items()):
                bond = root / f"synthetic-bond-{index}.ini"
                bond.write_text(value)
                view.glob.return_value = [] if directory == selected else [bond]
            def guard(path):
                candidate = Path(path)
                return views[candidate] if candidate in views else candidate
            with patch.object(capture, "require_nas_path", side_effect=guard):
                self.assertFalse(capture.bond_saved_on_nas(root, address, controller))
                views[selected].glob.assert_called_once_with(controller + "/" + address + "/info")
                views[selected].glob.return_value = [root / "synthetic-bond-0.ini"]
                self.assertTrue(capture.bond_saved_on_nas(root, address, controller))
            for directory, view in views.items():
                if directory != selected: view.glob.assert_not_called()

    def test_unauthenticated_ltk_linkkey_and_malformed_key_never_authorize_bangle(self):
        address, controller = "00:00:00:00:00:01", "00:00:00:00:00:02"
        with tempfile.TemporaryDirectory() as temporary, \
             patch.dict(os.environ, {"HEALTHDB_GATEWAY": "synthetic-gateway"}, clear=True):
            root = Path(temporary); selected = gateway_paths.bluetooth_directory(root)
            bond = root / "synthetic-bond.ini"
            view = Mock(); view.glob.return_value = [bond]
            def guard(path):
                candidate = Path(path)
                return view if candidate == selected else candidate
            with patch.object(capture, "require_nas_path", side_effect=guard):
                for section, key, authenticated in (("LongTermKey", "A" * 32, "0"),
                                                   ("LinkKey", "A" * 32, "1"),
                                                   ("LongTermKey", "Z" * 32, "1")):
                    with self.subTest(section=section, authenticated=authenticated):
                        bond.write_text(f"[{section}]\nKey={key}\nAuthenticated={authenticated}\n")
                        self.assertFalse(capture.bond_saved_on_nas(root, address, controller))
                self.assertTrue(all(item.args == (controller + "/" + address + "/info",)
                                    for item in view.glob.call_args_list))


class BangleCaptureTests(unittest.TestCase):
    def setUp(self):
        guard=patch.object(agent,'require_nas_path',side_effect=Path)
        guard.start();self.addCleanup(guard.stop)

    def test_nas_unavailable_prevents_radio_and_capture(self):
        with patch.object(capture, "data_root", side_effect=StorageError("synthetic NAS offline")):
            for operation in (capture.preflight(), capture.discover(1), capture.capture(1, 1)):
                with self.assertRaises(StorageError):
                    asyncio.run(operation)

    def test_raw_bytes_and_receive_clock_are_durable_before_decode(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "synthetic"
            class CheckingDecoder(FrameDecoder):
                def feed(self, raw):
                    count = len(list(directory.glob("notification-*.bin")))
                    assert count
                    assert (directory / f"notification-{count:05d}.json").is_file()
                    assert (directory / f"notification-{count:05d}.bin").read_bytes() == raw
                    return super().feed(raw)
            client = FakeClient()
            with patch.object(capture, "require_nas_path", side_effect=Path), \
                 patch.object(capture, "FrameDecoder", CheckingDecoder), patch.object(capture.os, "fsync") as sync:
                # Exercise durable fragment handling with a realistic bounded
                # window, including the additional security handshake writes.
                result = asyncio.run(capture.capture_connection(client, directory, profile(), 1))
            self.assertEqual(result["status"], "capture_saved")
            self.assertGreater(sync.call_count, len(result["notifications"]) * 2)
            self.assertEqual(result["parsed_observations"], 2)
            self.assertFalse(result["import_eligible"])
            self.assertFalse(result["database_written"])
            self.assertEqual(client.commands, ["security", "info"])
            self.assertIn(client.source, (directory / "uart-source.log").read_bytes())
            parsed = json.loads((directory / "parsed-review.json").read_text())
            self.assertIsNone(parsed["observations"][0]["measured_at"])

    def test_raw_persistence_failure_withholds_decode_and_marks_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "synthetic"
            decoder = Mock()
            with patch.object(capture, "require_nas_path", side_effect=Path), \
                 patch.object(capture, "preserve_bytes", side_effect=StorageError("synthetic disk failure")), \
                 patch.object(capture, "FrameDecoder", return_value=decoder):
                result = asyncio.run(capture.capture_connection(FakeClient(), directory, profile(), .2))
            decoder.feed.assert_not_called()
            self.assertEqual(result["status"], "capture_failed")
            self.assertFalse(result["import_eligible"])
            self.assertFalse((directory / "uart-source.log").exists())

    def test_idle_watch_identification_does_not_fabricate_measurements(self):
        with tempfile.TemporaryDirectory() as temporary:
            client = FakeClient()
            client.source = b""
            with patch.object(capture, "require_nas_path", side_effect=Path), patch.object(capture.os, "fsync"):
                result = asyncio.run(capture.capture_connection(client, Path(temporary) / "synthetic", profile(), .1))
            self.assertEqual(result["status"], "idle_identified")
            self.assertEqual(result["parsed_observations"], 0)
            self.assertFalse(result["import_eligible"])

    def test_queue_overflow_is_visible_and_never_eligible(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(capture, "require_nas_path", side_effect=Path):
                result = asyncio.run(capture.capture_connection(FakeClient(overflow=True), Path(temporary) / "synthetic",
                                                                 profile(), .2, queue_size=1))
            self.assertEqual(result["status"], "capture_failed")
            self.assertEqual(result["capture_error"], "notification_queue_overflow")
            self.assertGreater(result["overflow_count"], 0)
            self.assertFalse(result["import_eligible"])

    def test_wrong_request_or_insecure_actual_link_fails_closed(self):
        for options in ({"wrong_id": True}, {"insecure": True}):
            with tempfile.TemporaryDirectory() as temporary:
                with patch.object(capture, "require_nas_path", side_effect=Path):
                    result = asyncio.run(capture.capture_connection(FakeClient(**options), Path(temporary) / "synthetic",
                                                                     profile(), .2))
                self.assertEqual(result["status"], "capture_failed")
                self.assertFalse(result["import_eligible"])

    def test_any_unverified_live_security_flag_stops_before_backlog_requests(self):
        verified = {key: True for key in ("connected", "encrypted", "mitm_protected", "bonded")}
        for flag in verified:
            for value in (False, None, 1, "missing"):
                with self.subTest(flag=flag, value=value), tempfile.TemporaryDirectory() as temporary:
                    security = dict(verified)
                    if value == "missing":
                        del security[flag]
                    else:
                        security[flag] = value
                    client = FakeClient(export=True, link_security=security)
                    selected = dict(profile(), temporary_backlog_allowed=True)
                    with patch.object(capture, "require_nas_path", side_effect=Path):
                        result = asyncio.run(capture.capture_connection(
                            client, Path(temporary) / "synthetic", selected, .2, export_backlog=True))
                    self.assertEqual(result["status"], "capture_failed")
                    self.assertFalse(result["import_eligible"])
                    self.assertNotIn("info", result)
                    self.assertEqual(client.commands[0], "security")
                    self.assertNotIn("info",client.commands)

    def test_backlog_export_is_explicit_read_only_and_byte_exact(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "synthetic"
            selected = profile()
            selected["temporary_backlog_allowed"] = True
            client = FakeClient(export=True)
            with patch.object(capture, "require_nas_path", side_effect=Path), patch.object(capture.os, "fsync"):
                result = asyncio.run(capture.capture_connection(client, directory, selected, .8, export_backlog=True))
            self.assertEqual(result["status"], "capture_saved", result.get("error"))
            self.assertTrue(result["exports"][0]["complete"])
            self.assertEqual((directory / (NAME + ".uart")).read_bytes(), client.source)
            self.assertEqual(set(client.commands), {"security", "info", "list", "read"})
            self.assertFalse(result["database_written"])

    def test_normal_capture_scopes_bond_to_resolved_controller_and_never_pairs(self):
        selected = profile()
        controller = {"name": "hci7", "address": selected["adapter_controller_address"]}
        calls = []
        class Scanner:
            def __init__(self, detection_callback, **kwargs):
                self.callback = detection_callback
                calls.append(("scanner", kwargs))
            async def __aenter__(self):
                self.callback(SimpleNamespace(address=selected["address"]), None)
            async def __aexit__(self, *args):
                pass
        class Client:
            def __init__(self, device, **kwargs):
                calls.append(("client", kwargs))
                self.services = SimpleNamespace(get_characteristic=lambda value:
                    SimpleNamespace(properties=["notify"] if value == UART_NOTIFY else ["write"]))
            async def connect(self):
                pass
            async def disconnect(self):
                pass
        @asynccontextmanager
        async def agent_context(*args):
            yield
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(capture, "data_root", return_value=Path(temporary)), \
                 patch.object(capture, "require_nas_path", side_effect=Path), \
                 patch.object(capture, "require_bluetooth_nas_storage"), patch.object(capture, "load_profile", return_value=selected), \
                 patch.object(capture, "resolve_identity", new=AsyncMock(return_value=controller)), \
                 patch.object(capture, "require_identity", new=AsyncMock()) as identity, \
                 patch.object(capture, "bond_saved_on_nas", return_value=True) as bond, \
                 patch.object(capture, "capture_connection", new=AsyncMock(return_value={"status":"capture_saved"})), \
                 patch.object(capture, "reconnect_agent", side_effect=agent_context) as reconnect, \
                 patch.object(capture, "watch_operation_lock", side_effect=nullcontext), \
                 patch.dict(sys.modules, {"bleak": SimpleNamespace(BleakScanner=Scanner, BleakClient=Client)}):
                result = asyncio.run(capture.capture(1, 1))
            self.assertEqual(result["status"], "capture_saved")
            self.assertEqual(bond.call_args.args[2], controller["address"])
            self.assertEqual(identity.call_args.args, ("hci7", controller["address"]))
            self.assertEqual(calls[0][1], {"bluez": {"adapter": "hci7"}})
            self.assertFalse(calls[1][1]["pair"])
            self.assertEqual(calls[1][1]["bluez"], {"adapter": "hci7"})
            reconnect.assert_called_once()

    def test_existing_directory_is_not_reused_or_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(capture, "require_nas_path", side_effect=Path):
                with self.assertRaises(FileExistsError):
                    asyncio.run(capture.capture_connection(FakeClient(), Path(temporary), profile(), .1))


if __name__ == "__main__":
    unittest.main()
