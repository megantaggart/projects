"""Synthetic process/privacy supervision checks; never reads a live queue."""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import qbittorrent_state as module
import upgrade_qbittorrent_backup_privacy as upgrade


class BackupPrivacy(unittest.TestCase):
    def test_actual_child_is_nondumpable_with_zero_core_limit(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("Linux prctl")
        code = "import sys,json;sys.path.insert(0," + repr(str(TOOLS)) + ");from qbittorrent_state import protect_process;print(json.dumps(protect_process()))"
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), {"dumpable": 0, "core_soft": 0, "core_hard": 0})

    def test_failed_prctl_is_not_accepted(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("Linux resource")
        with patch("resource.setrlimit"), patch("ctypes.CDLL", return_value=SimpleNamespace(prctl=Mock(return_value=1))):
            with self.assertRaises(RuntimeError): module.protect_process()

    def test_both_swap_allowance_and_current_usage_must_be_zero(self):
        proof = {"dumpable": 0, "core_soft": 0, "core_hard": 0}
        for maximum, current in [("max", "0"), ("1", "0"), ("0", "1")]:
            with patch.object(module, "protect_process", return_value=proof), patch.object(module, "own_swap_limits", return_value={"memory_swap_max": maximum, "memory_swap_current": current}):
                with self.assertRaises(RuntimeError): module.protect_backup_process()
        with patch.object(module, "protect_process", return_value=proof), patch.object(module, "own_swap_limits", return_value={"memory_swap_max": "0", "memory_swap_current": "0"}):
            self.assertEqual(module.protect_backup_process()["memory_swap_current"], "0")

    def test_failed_protection_precedes_settings_or_snapshot_access(self):
        with patch.object(module, "protect_backup_process", side_effect=RuntimeError("synthetic")), \
             patch.object(module, "operational_receipt") as receipt, patch.object(module, "snapshot") as snapshot, \
             patch.object(module.Path, "read_text") as read, patch.object(sys, "argv", ["backup", "/synthetic/settings.json"]), patch("builtins.print"):
            with self.assertRaises(SystemExit): module.main()
        read.assert_not_called(); snapshot.assert_not_called()
        self.assertFalse(receipt.call_args.args[0]["healthy"])

    def test_finish_reports_supervisor_failure_without_reading_settings(self):
        for status in ["oom-kill", "timeout"]:
            with patch.dict(os.environ, {"SERVICE_RESULT": status}), patch.object(module.os, "geteuid", return_value=0), \
                 patch.object(sys, "argv", ["backup", "--finish"]), patch.object(module, "operational_receipt") as receipt, \
                 patch.object(module.Path, "read_text") as read, patch.object(module, "snapshot") as snapshot:
                module.main()
            self.assertFalse(receipt.call_args.args[0]["healthy"])
            self.assertEqual(receipt.call_args.args[0]["service_result"], status)
            read.assert_not_called(); snapshot.assert_not_called()
        with patch.dict(os.environ, {"SERVICE_RESULT": "success"}), patch.object(module.os, "geteuid", return_value=0), \
             patch.object(sys, "argv", ["backup", "--finish"]), patch.object(module, "operational_receipt") as receipt:
            module.main()
        receipt.assert_not_called()

    def test_unit_upgrade_preserves_scope_and_has_one_verified_hook(self):
        source = "[Unit]\nDescription=Synthetic\n[Service]\nExecStart=/usr/bin/python3 /synthetic/backup.py /private/settings.json\nReadWritePaths=/mnt/example/state /run/homelab-services\nMemorySwapMax=123\n"
        result = upgrade.upgraded_unit(source)
        for field in ["MemorySwapMax=0", "MemoryMax=2G", "LimitCORE=0", "StandardOutput=null", "StandardError=null", "--finish"]:
            self.assertIn(field, result)
        self.assertEqual(result.count("MemorySwapMax="), 1)
        self.assertIn("ReadWritePaths=/mnt/example/state /run/homelab-services", result)
        self.assertEqual(upgrade.upgraded_unit(result), result)
        with self.assertRaises(ValueError): upgrade.upgraded_unit(source + "ExecStopPost=/unrelated/hook\n")


if __name__ == "__main__": unittest.main()
