"""Synthetic USB identity and destructive-operation fences; no device access."""
import copy
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import usb_backup_prepare as prepare


def disk():
    return {"name": "synthetic-usb", "kname": "synthetic-usb", "path": "/dev/synthetic-usb",
            "size": 8_000_000_000_000, "type": "disk", "tran": "usb", "model": "Synthetic drive",
            "serial": "SYNTHETIC-USB-A", "ro": False, "mountpoints": [None],
            "children": [{"name": "synthetic-usb1", "kname": "synthetic-usb1", "path": "/dev/synthetic-usb1",
                          "size": 7_999_998_951_424, "type": "part", "fstype": "ntfs",
                          "uuid": "SYNTHETIC-OLD-UUID", "mountpoints": [None]}]}


def expected(value):
    return {key: value[key] for key in ("serial", "size", "model")}


def archived(value):
    return {"authorised_host": "k3s-cp-01", "fingerprint": prepare.fingerprint(value),
            "partition_table": "label: gpt\n# synthetic prior table\n"}


class USBPreparationFences(unittest.TestCase):
    def test_selects_exact_usb_identity_and_ignores_os_disk(self):
        candidate = disk()
        system = {**disk(), "tran": "sata", "serial": "SYNTHETIC-SYSTEM",
                  "mountpoints": ["/"], "children": []}
        self.assertIs(prepare.identify([system, candidate], expected(candidate)), candidate)
        for change in ({"serial": "other"}, {"size": candidate["size"] - 1}, {"tran": "sata"},
                       {"model": "different"}, {"ro": True}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                prepare.identify([{**candidate, **change}], expected(candidate))

    def test_missing_or_duplicate_identity_is_refused(self):
        candidate = disk()
        for rows, identity in (([], expected(candidate)), ([candidate, copy.deepcopy(candidate)], expected(candidate)),
                               ([candidate], {**expected(candidate), "serial": ""}),
                               ([candidate], {**expected(candidate), "size": True})):
            with self.subTest(identity=identity), self.assertRaises(ValueError):
                prepare.identify(rows, identity)

    def test_mounted_children_layers_and_storage_signatures_are_refused(self):
        original = disk()
        for level in ("disk", "partition"):
            value = copy.deepcopy(original)
            (value if level == "disk" else value["children"][0])["mountpoints"] = ["/synthetic-mounted"]
            with self.subTest(level=level), self.assertRaises(ValueError):
                prepare.identify([value], expected(original))
        for kind in ("crypt", "lvm", "raid1"):
            value = copy.deepcopy(original); value["children"][0]["type"] = kind
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                prepare.identify([value], expected(original))
        for signature in ("swap", "LVM2_member", "linux_raid_member", "crypto_LUKS"):
            value = copy.deepcopy(original); value["children"][0]["fstype"] = signature
            with self.subTest(signature=signature), self.assertRaises(ValueError):
                prepare.identify([value], expected(original))

    def test_probe_fingerprint_binds_identity_and_partition_state_not_device_name(self):
        original = disk(); digest = prepare.fingerprint(original)
        renamed = copy.deepcopy(original); renamed["path"] = "/dev/synthetic-renamed"
        renamed["children"][0]["path"] = "/dev/synthetic-renamed1"
        self.assertEqual(prepare.fingerprint(renamed), digest)
        for key, value in (("uuid", "SYNTHETIC-CHANGED"), ("fstype", "ext4"), ("size", 1)):
            changed = copy.deepcopy(original); changed["children"][0][key] = value
            self.assertNotEqual(prepare.fingerprint(changed), digest)
        changed = copy.deepcopy(original); changed["serial"] = "SYNTHETIC-OTHER"
        self.assertNotEqual(prepare.fingerprint(changed), digest)

    def test_probe_only_reads_table_and_signatures(self):
        value = disk()
        with patch.object(prepare, "live_disk", return_value=value), \
             patch.object(prepare.socket, "gethostname", return_value="k3s-cp-01"), \
             patch.object(prepare, "run", side_effect=["synthetic table", '{"signatures": []}']) as run:
            result = prepare.probe(expected(value))
        self.assertEqual(result["fingerprint"], prepare.fingerprint(value))
        self.assertEqual(run.call_args_list, [call(["sfdisk", "--dump", value["path"]]),
                                              call(["wipefs", "--json", "--no-act", value["path"]])])

    def test_missing_or_stale_nas_probe_never_reaches_destructive_commands(self):
        value = disk(); good = archived(value)
        invalid = ({}, {**good, "authorised_host": "synthetic-other-host"},
                   {**good, "fingerprint": "stale"}, {**good, "partition_table": ""})
        for receipt in invalid:
            with self.subTest(receipt=receipt), patch.object(prepare, "live_disk", return_value=value), \
                 patch.object(prepare.socket, "gethostname", return_value="k3s-cp-01"), \
                 patch.object(prepare, "run") as run, patch.object(prepare.subprocess, "run") as process:
                with self.assertRaises(ValueError): prepare.format_disk(expected(value), receipt, "synthetic-backup")
                run.assert_not_called(); process.assert_not_called()

    def test_missing_live_identity_never_reaches_destructive_commands(self):
        value = disk()
        with patch.object(prepare, "live_disk", side_effect=ValueError("synthetic absent identity")), \
             patch.object(prepare, "run") as run, patch.object(prepare.subprocess, "run") as process:
            with self.assertRaises(ValueError): prepare.format_disk(expected(value), archived(value), "synthetic-backup")
            run.assert_not_called(); process.assert_not_called()

    def test_main_requires_explicit_nas_archive_confirmation_before_format(self):
        value = disk()
        request = {"action": "format", "expected": expected(value), "archived_probe": archived(value),
                   "disk_id": "synthetic-backup", "nas_probe_archived": False}
        with patch.object(prepare.sys, "stdin", io.StringIO(json.dumps(request))), \
             patch.object(prepare.os, "geteuid", return_value=0), \
             patch.object(prepare.socket, "gethostname", return_value="k3s-cp-01"), \
             patch.object(prepare.shutil, "which", return_value="/synthetic/tool"), \
             patch.object(prepare, "format_disk") as format_disk, patch.object(prepare, "run") as run:
            with self.assertRaises(ValueError): prepare.main()
            format_disk.assert_not_called(); run.assert_not_called()

    def test_reenumeration_or_device_number_change_refuses_before_first_wipe(self):
        value = disk(); moved = {**value, "path": "/dev/synthetic-other"}
        for current, numbers in ((moved, [10]), (value, [10, 11])):
            with patch.object(prepare, "live_disk", side_effect=[value, current]), \
                 patch.object(prepare.socket, "gethostname", return_value="k3s-cp-01"), \
                 patch.object(prepare.os, "stat", side_effect=[SimpleNamespace(st_rdev=n) for n in numbers]), \
                 patch.object(prepare, "run") as run, patch.object(prepare.subprocess, "run") as process:
                with self.assertRaises(ValueError): prepare.format_disk(expected(value), archived(value), "synthetic-backup")
                run.assert_not_called(); process.assert_not_called()

    def test_identity_loss_after_whole_disk_wipe_prevents_gpt_command(self):
        value = disk()
        with patch.object(prepare, "live_disk", side_effect=[value, value, ValueError("synthetic disconnected")]), \
             patch.object(prepare.socket, "gethostname", return_value="k3s-cp-01"), \
             patch.object(prepare.os, "stat", return_value=SimpleNamespace(st_rdev=10)), \
             patch.object(prepare, "run") as run, patch.object(prepare.subprocess, "run") as process:
            with self.assertRaises(ValueError): prepare.format_disk(expected(value), archived(value), "synthetic-backup")
            self.assertEqual(run.call_args_list, [call(["wipefs", "--all", value["path"]])])
            process.assert_not_called()

    def test_wrong_new_partition_parent_prevents_partition_wipe_and_mkfs(self):
        value = disk()
        with patch.object(prepare, "live_disk", return_value=value), \
             patch.object(prepare.socket, "gethostname", return_value="k3s-cp-01"), \
             patch.object(prepare.os, "stat", return_value=SimpleNamespace(st_rdev=10)), \
             patch.object(prepare.subprocess, "run", return_value=SimpleNamespace(returncode=0)), \
             patch.object(prepare, "run", side_effect=lambda args, **kw: "synthetic-wrong-parent" if args[0] == "lsblk" else "") as run:
            with self.assertRaises(ValueError): prepare.format_disk(expected(value), archived(value), "synthetic-backup")
        commands = [item.args[0] for item in run.call_args_list]
        self.assertEqual([args for args in commands if args[0] == "wipefs"], [["wipefs", "--all", value["path"]]])
        self.assertFalse(any(args[0] == "mkfs.ext4" for args in commands))


if __name__ == "__main__": unittest.main()
