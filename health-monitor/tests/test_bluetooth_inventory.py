"""Synthetic sysfs/command diagnostics only; no actual radio, NAS or USB access."""

from contextlib import ExitStack, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from healthdb import bluetooth_inventory as inventory
from healthdb.storage import StorageError


ADAPTER = {"name": "hci2", "address": "00:00:00:00:00:01", "powered": True,
           "usb_vendor": "2357", "usb_product": "0604"}
MGMT = "hci2: Primary controller\n addr 00:00:00:00:00:01\n supported settings: powered br/edr le secure-conn\n current settings: powered le\n"
VERSION = "HCI Version: Bluetooth 5.3 (0xc) Revision: 0x1234\nLMP Version: Bluetooth 5.3 (0xc) Subversion: 0x5678\nManufacturer: SYNTHETIC PRIVATE\n"


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="synthetic-bt-inventory-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.usb = self.root / "usb"
        self.usb.mkdir()
        self.device = self.usb / "1-2"
        self.device.mkdir()
        fields = {"idVendor": "2357", "idProduct": "0604", "bcdDevice": "0201", "bcdUSB": "0200",
                  "bDeviceClass": "e0", "manufacturer": "SYNTHETIC VENDOR", "product": "SYNTHETIC RADIO",
                  "serial": "DO_NOT_READ_THIS_FILE"}
        for name, value in fields.items():
            (self.device / name).write_text(value, encoding="utf-8")
        self.interface = self.device / "synthetic-interface"
        self.interface.mkdir()
        for name, value in {"bInterfaceClass": "e0", "bInterfaceSubClass": "01", "bInterfaceProtocol": "01"}.items():
            (self.interface / name).write_text(value)
        hci = MagicMock()
        hci.__truediv__.return_value.__truediv__.return_value.resolve.return_value = self.interface
        backing = self.interface
        class Interface:
            name = "1-2:1.0"
            def __truediv__(self, value):
                return backing / value
        interface = Interface()
        usb_view = MagicMock()
        usb_view.iterdir.return_value = [self.device, interface]
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name, replacement in (("data_root", lambda: self.root), ("require_nas_path", lambda path: Path(path)),
                                  ("USB_SYSFS", usb_view), ("BLUETOOTH_SYSFS", hci),
                                  ("_driver", lambda path: "btusb" if path == self.interface or path is interface else None)):
            stack.enter_context(patch.object(inventory, name, replacement))
        for name in ("release", "version", "machine"):
            stack.enter_context(patch.object(inventory.platform, name, return_value="synthetic-kernel"))

    def runner(self, command, **kwargs):
        self.assertFalse(kwargs.get("shell", False))
        self.assertEqual(kwargs["timeout"], 8)
        if command[-1] == "info":
            self.assertEqual(command[1:], ["--index", "2", "info"])
            output = MGMT
        elif command[-1] == "version":
            self.assertEqual(command[1:], ["hci2", "version"])
            output = VERSION
        else:
            self.assertEqual(command[1:], ["--help"])
            output = "hcitool - HCI Tool ver 5.synthetic\n"
        return subprocess.CompletedProcess(command, 0, output, "")

    def test_usb_driver_kernel_le_and_revision_retained_only_in_nas_report(self):
        with patch.object(inventory.shutil, "which", side_effect=lambda name: "/synthetic/bin/" + name), \
             patch.object(inventory.subprocess, "run", side_effect=self.runner) as run, \
             patch.object(inventory, "_read", wraps=inventory._read) as read, redirect_stdout(io.StringIO()) as output:
            report = inventory.inspect_bluetooth([ADAPTER])
        self.assertEqual(output.getvalue(), "")
        controller = report["adapters"][0]
        self.assertEqual(controller["usb_bcd_device"], "0201")
        self.assertEqual(controller["driver"], "btusb")
        self.assertTrue(controller["le_supported"])
        self.assertTrue(controller["le_enabled"])
        self.assertIn("0x1234", controller["hci_version_reported"])
        self.assertFalse(controller["firmware_version_verified"])
        self.assertIsNone(report["usb_devices"][0]["printed_hardware_revision"])
        self.assertTrue(report["kernel"]["release"])
        self.assertNotIn("serial", [call.args[1] for call in read.call_args_list])
        saved = self.root / "devices" / "bluetooth-adapter-arrival-inventory.json"
        self.assertEqual(json.loads(saved.read_text()), report)
        safe = inventory.safe_summary(report)
        self.assertTrue(safe["diagnostics_complete"])
        encoded = json.dumps(safe)
        self.assertNotIn(ADAPTER["address"], encoded)
        self.assertNotIn("SYNTHETIC PRIVATE", encoded)
        self.assertNotIn("kernel", encoded)
        self.assertEqual(run.call_count, 3)

    def test_usb_device_without_hci_driver_is_visible_but_not_selected_or_confirmed(self):
        with patch.object(inventory.shutil, "which", return_value=None), patch.object(inventory.subprocess, "run") as run:
            report = inventory.inspect_bluetooth([])
        self.assertEqual(len(report["usb_devices"]), 1)
        self.assertEqual(report["usb_devices"][0]["bcd_device"], "0201")
        self.assertEqual(report["adapters"], [])
        self.assertFalse(report["model_confirmed"])
        self.assertFalse(inventory.safe_summary(report)["diagnostics_complete"])
        run.assert_not_called()

    def test_missing_tools_leave_le_and_versions_unknown(self):
        with patch.object(inventory.shutil, "which", return_value=None), patch.object(inventory.subprocess, "run") as run:
            report = inventory.inspect_bluetooth([ADAPTER])
        controller = report["adapters"][0]
        self.assertIsNone(controller["le_supported"])
        self.assertIsNone(controller["le_enabled"])
        self.assertIsNone(controller["hci_version_reported"])
        self.assertEqual(controller["btmgmt_info"]["status"], "tool_missing")
        self.assertFalse(inventory.safe_summary(report)["diagnostics_complete"])
        run.assert_not_called()

    def test_failed_commands_do_not_turn_output_fragments_into_capability_claims(self):
        failed = subprocess.CompletedProcess([], 1, MGMT, "synthetic command failure")
        with patch.object(inventory.shutil, "which", side_effect=lambda name: "/synthetic/" + name), \
             patch.object(inventory.subprocess, "run", return_value=failed) as run:
            report = inventory.inspect_bluetooth([ADAPTER])
        controller = report["adapters"][0]
        self.assertIsNone(controller["le_supported"])
        self.assertEqual(controller["btmgmt_info"]["status"], "command_unavailable")
        self.assertEqual(run.call_count, 3)
        self.assertTrue(all(call.args[0][0] != "/synthetic/sudo" for call in run.call_args_list))

    def test_permission_failures_with_and_without_read_only_sudo_retry(self):
        denied = subprocess.CompletedProcess([], 1, "", "Operation not permitted")
        with patch.object(inventory.shutil, "which", side_effect=lambda name: None if name == "sudo" else "/synthetic/" + name), \
             patch.object(inventory.subprocess, "run", return_value=denied):
            result = inventory._diagnostic("btmgmt", ["--index", "2", "info"])
        self.assertEqual(result["status"], "permission_unavailable")
        self.assertFalse(result["available"])
        with patch.object(inventory.shutil, "which", side_effect=lambda name: "/synthetic/" + name), \
             patch.object(inventory.subprocess, "run", side_effect=[denied, subprocess.CompletedProcess([], 0, MGMT, "")]) as run:
            result = inventory._diagnostic("btmgmt", ["--index", "2", "info"])
        self.assertTrue(result["available"])
        self.assertEqual(run.call_args.args[0], ["/synthetic/sudo", "-n", "/synthetic/btmgmt", "--index", "2", "info"])

    def test_reused_hci_index_does_not_attach_another_radios_capabilities(self):
        def another_radio(command, **kwargs):
            response = self.runner(command, **kwargs)
            if command[-1] == "info":
                response.stdout = response.stdout.replace(ADAPTER["address"], "00:00:00:00:00:99")
            return response
        with patch.object(inventory.shutil, "which", side_effect=lambda name: "/synthetic/" + name), \
             patch.object(inventory.subprocess, "run", side_effect=another_radio):
            report = inventory.inspect_bluetooth([ADAPTER])
        self.assertFalse(report["adapters"][0]["controller_identity_match"])
        self.assertIsNone(report["adapters"][0]["le_supported"])
        self.assertIsNone(report["adapters"][0]["hci_version_reported"])
        self.assertFalse(inventory.safe_summary(report)["diagnostics_complete"])

    def test_timeout_and_truncation_never_claim_successful_capability_parsing(self):
        with patch.object(inventory.shutil, "which", return_value="/synthetic/btmgmt"), \
             patch.object(inventory.subprocess, "run", side_effect=subprocess.TimeoutExpired("synthetic", 8)):
            result = inventory._diagnostic("btmgmt", ["--index", "2", "info"])
        self.assertFalse(result["available"])
        self.assertEqual(result["attempts"][0]["status"], "timeout")
        with patch.object(inventory.shutil, "which", return_value="/synthetic/btmgmt"), \
             patch.object(inventory.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, MGMT + "x" * 40000, "")):
            result = inventory._diagnostic("btmgmt", ["--index", "2", "info"])
        self.assertTrue(result["attempts"][0]["truncated"])
        self.assertIsNone(inventory._successful_output(result))

    def test_nas_unavailable_stops_before_sysfs_or_any_command(self):
        with patch.object(inventory, "data_root", side_effect=StorageError("synthetic NAS unavailable")), \
             patch.object(inventory, "_usb_inventory") as usb, patch.object(inventory.subprocess, "run") as run:
            with self.assertRaises(StorageError):
                inventory.inspect_bluetooth([ADAPTER])
        usb.assert_not_called()
        run.assert_not_called()

    def test_adapter_name_cannot_inject_a_command_or_path(self):
        with patch.object(inventory.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                inventory._controller_inventory({**ADAPTER, "name": "hci2;power off"}, [])
        run.assert_not_called()


class InventoryWrapperTests(unittest.TestCase):
    def test_code_bundle_includes_inventory_and_targets_radio_host(self):
        path = Path(__file__).resolve().parents[1] / "tools" / "prepare_bluetooth_adapter.py"
        spec = importlib.util.spec_from_file_location("synthetic_adapter_preparation", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with patch.object(sys, "argv", [str(path)]), patch.object(module.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            with self.assertRaises(SystemExit) as ended:
                module.main()
        self.assertEqual(ended.exception.code, 0)
        command = run.call_args.args[0]
        self.assertIn("megan@shackubu.home.arpa", command)
        sent = json.loads(run.call_args.kwargs["input"])
        self.assertIn("bluetooth_inventory.py", sent["files"])
        self.assertFalse(sent["stage"])
        self.assertFalse(sent["confirmed_label"])
        self.assertIn("print(json.dumps(safe_summary(report)))", module.REMOTE)
        self.assertNotIn("print(json.dumps(report))", module.REMOTE)


if __name__ == "__main__":
    unittest.main()
