"""Synthetic renderer and mount-identity guards, with no real hosts or records."""
import copy
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import render_usb_backup as render


def settings():
    return {"share_user": "backupreader", "client_cidrs": ["192.168.50.0/24"],
            "listen_addresses": ["192.168.50.8"], "nfs_clients": ["192.168.50.9"],
            "drives": [{"disk_id": "disk-a", "destination_root": "/mnt/usb-backup/disk-a",
                "expected_uuid": "11111111-1111-1111-1111-111111111111",
                "source_root": "/mnt/nas-backup-source", "evidence_root": "/mnt/nas-backup-evidence",
                "source_paths": ["example-share/example-folder"], "sentinel_token": "synthetic-identity"}],
            "gateway": {"mountpoint": "/srv/nas-backup", "local_drive_ids": ["disk-a"],
                "remote_branches": [{"disk_id": "disk-b", "path": "/mnt/usb-backup-remote/disk-b",
                    "source": "backup-worker.home.arpa:/mnt/usb-backup/disk-b/Current"}]}}


class RendererTests(unittest.TestCase):
    def test_authentication_and_network_scope_are_explicit(self):
        output = render.render(settings()); samba = output["files"][output["samba_config"]]
        self.assertIn("valid users = backupreader", samba)
        self.assertIn("guest ok = no", samba); self.assertIn("read only = yes", samba)
        self.assertIn("smb ports = 445", samba); self.assertIn("bind interfaces only = yes", samba)
        self.assertIn("hosts deny = ALL", samba); self.assertIn("root preexec close = yes", samba)
        self.assertNotIn("force user = root", samba); self.assertNotIn("force group = root", samba)
        self.assertNotIn("password", samba)

    def test_nfs_export_is_ro_squashed_and_refuses_underlying_mountpoint(self):
        output = render.render(settings())
        export = output["files"]["/etc/exports.d/homelab-usb-backup.exports"]
        for required in ("192.168.50.9(ro,", "all_squash", "anonuid=1000", "anongid=1000",
                         "mountpoint=/mnt/usb-backup/disk-a", "fsid=100"):
            self.assertIn(required, export)
        self.assertNotIn("no_root_squash", export); self.assertNotIn("*(", export)

    def test_timer_and_service_keep_private_state_out_of_logs_and_normal_root(self):
        output = render.render(settings()); files = output["files"]
        service = files["/etc/systemd/system/homelab-usb-backup-disk-a.service"]
        timer = files["/etc/systemd/system/homelab-usb-backup-disk-a.timer"]
        self.assertIn("00,06,12,18:05:00 Europe/London", timer); self.assertIn("Persistent=true", timer)
        self.assertIn(" --check", service); self.assertIn("MemorySwapMax=0", service)
        self.assertIn("LimitCORE=0", service); self.assertIn("StandardOutput=null", service)
        self.assertIn("RuntimeDirectory=homelab-usb-backup", service)
        self.assertIn("RuntimeDirectoryPreserve=yes", service)
        self.assertIn("/run/homelab-usb-backup", service)
        self.assertIn("RequiresMountsFor=/mnt/nas-backup-source /mnt/usb-backup/disk-a", service)
        self.assertIn("TimeoutStartSec=7d", service)
        self.assertIn("Restart=on-failure", service); self.assertIn("RestartSec=15min", service)
        self.assertIn("StartLimitIntervalSec=0", service)
        status = files["/etc/systemd/system/homelab-usb-backup-status-disk-a.service"]
        self.assertNotIn("RequiresMountsFor=", status)
        self.assertIn(" --status", status)

    def test_union_is_readonly_and_status_does_not_require_source_nas(self):
        output = render.render(settings()); files = output["files"]
        mount = files["/etc/systemd/system/srv-nas\\x2dbackup.mount"]
        self.assertIn("Current=RO:/mnt/usb-backup-remote/disk-b=RO", mount)
        self.assertIn("Options=_netdev,ro,allow_other,default_permissions,cache.files=off", mount)
        config = json.loads(files["/etc/homelab-usb-backup/view.json"])
        self.assertNotIn("source_root", json.dumps(config))
        self.assertEqual(len(config["branches"]), 2)
        status = files["/etc/systemd/system/homelab-usb-backup-view-status-check.service"]
        self.assertIn("--check-view /etc/homelab-usb-backup/view.json --recover-view", status)

    def test_injected_paths_users_networks_and_plain_credentials_are_rejected(self):
        cases = [("share_user", "root"), ("share_user", "reader\n[public]"),
                 ("listen_addresses", ["8.8.8.8"]), ("client_cidrs", ["0.0.0.0/0"]),
                 ("password", "synthetic-never-render")]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                config = settings(); config[key] = value
                with self.assertRaises(ValueError): render.render(config)
        for value in ("/", "/mnt/usb-backup/a/../root", "/mnt/usb-backup/a%H", "/mnt/usb-backup/a\nExecStart=evil"):
            config = settings(); config["drives"][0]["destination_root"] = value
            with self.assertRaises(ValueError): render.render(config)

    def test_duplicate_disk_or_remote_export_cannot_look_like_extra_capacity(self):
        config = settings(); other = copy.deepcopy(config["drives"][0]); other["disk_id"] = "disk-c"
        config["drives"].append(other)
        with self.assertRaises(ValueError): render.render(config)
        config = settings(); config["gateway"]["remote_branches"] *= 2
        with self.assertRaises(ValueError): render.render(config)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("systemd-analyze"), "systemd unit verification")
    def test_generated_mounts_and_guard_services_have_no_boot_ordering_cycle(self):
        with tempfile.TemporaryDirectory(prefix="synthetic-usb-units-") as directory:
            units = []
            for name, body in render.render(settings())["files"].items():
                if name.startswith("/etc/systemd/system/"):
                    target = Path(directory) / Path(name).name
                    target.write_text(body); units.append(str(target))
            result = subprocess.run(["systemd-analyze", "verify", *units], capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("ordering cycle", result.stderr)


class BranchGuardTests(unittest.TestCase):
    def local(self):
        return {"kind": "local", "path": "/mnt/usb-backup/disk-a/Current", "root": "/mnt/usb-backup/disk-a",
                "expected_uuid": "11111111-1111-1111-1111-111111111111"}

    def metadata(self, **overrides):
        return {"id": "73", "root": "/", "target": "/mnt/usb-backup/disk-a", "options": {"rw", "nosuid", "nodev", "noexec"},
                "fstype": "ext4", "source": "/dev/example", **overrides}

    def test_local_uuid_and_actual_mount_id_are_both_required(self):
        with patch.object(render, "_open_directory", side_effect=[51, 52]), \
             patch.object(render, "_mount", side_effect=[self.metadata(), self.metadata()]), \
             patch.object(render.os, "stat", return_value=Mock(st_mode=stat.S_IFBLK, st_rdev=8)), \
             patch.object(render.os, "fstat", return_value=Mock(st_dev=8)), patch.object(render.os, "close"):
            self.assertTrue(render.verify_branch(self.local()))
        for actual, root, dev in ((self.metadata(id="99"), self.metadata(), 8),
                                  (self.metadata(), self.metadata(target="/"), 8),
                                  (self.metadata(fstype="ext4"), self.metadata(), 9),
                                  (self.metadata(fstype="tmpfs"), self.metadata(), 8)):
            with patch.object(render, "_open_directory", side_effect=[51, 52]), \
                 patch.object(render, "_mount", side_effect=[actual, root]), \
                 patch.object(render.os, "stat", return_value=Mock(st_mode=stat.S_IFBLK, st_rdev=dev)), \
                 patch.object(render.os, "fstat", return_value=Mock(st_dev=8)), patch.object(render.os, "close"):
                with self.assertRaises(ValueError): render.verify_branch(self.local())

    def test_remote_requires_exact_readonly_nfs_export(self):
        branch = {"kind": "remote", "path": "/mnt/usb-backup-remote/disk-b",
                  "source": "backup-worker.home.arpa:/mnt/usb-backup/disk-b/Current"}
        valid = self.metadata(target=branch["path"], fstype="nfs4", options={"ro"}, source=branch["source"])
        for changes, accepted in (({}, True), ({"fstype": "ext4"}, False), ({"options": {"rw"}}, False),
                                  ({"target": "/mnt"}, False), ({"source": "wrong.home.arpa:/mnt/usb-backup/x/Current"}, False)):
            with patch.object(render, "_open_directory", return_value=51), \
                 patch.object(render, "_mount", return_value={**valid, **changes}), patch.object(render.os, "close"):
                if accepted: self.assertTrue(render.verify_branch(branch))
                else:
                    with self.assertRaises(ValueError): render.verify_branch(branch)

    def test_partial_view_is_never_reported_complete(self):
        with patch.object(render, "verify_branch", side_effect=[True, FileNotFoundError()]):
            result = render.check_view({"branches": [self.local(), self.local()]})
        self.assertFalse(result["healthy"]); self.assertFalse(result["view_complete"])
        self.assertEqual((result["available_branches"], result["expected_branches"]), (1, 2))
        with self.assertRaises(ValueError): render.check_view({"branches": []})

    def test_healthy_branches_do_not_publish_or_export_an_absent_union(self):
        config = {"branches": [self.local()], "mountpoint": "/srv/nas-backup"}
        config["expected_view_source"] = render.view_identity(config["branches"])
        with patch.object(render, "verify_branch", return_value=True), \
             patch.object(render, "verify_view_mount", side_effect=ValueError("synthetic absent pool")):
            result = render.check_view(config)
            startup = render.check_view(config, branch_only=True)
        self.assertTrue(result["branches_complete"])
        self.assertFalse(result["view_complete"]); self.assertFalse(result["healthy"])
        self.assertTrue(startup["healthy"])

    def test_union_requires_readonly_fuse_and_configured_branch_binding(self):
        config = {"branches": [self.local()], "mountpoint": "/srv/nas-backup"}
        config["expected_view_source"] = render.view_identity(config["branches"])
        valid = self.metadata(target=config["mountpoint"], fstype="fuse.mergerfs", options={"ro"}, source=config["expected_view_source"])
        for changes, accepted in (({}, True), ({"fstype": "ext4"}, False), ({"options": {"rw"}}, False),
                                  ({"source": "nas-backup-0000000000000000"}, False), ({"target": "/srv"}, False)):
            with patch.object(render, "_open_directory", return_value=51), \
                 patch.object(render, "_mount", return_value={**valid, **changes}), \
                 patch.object(render.os, "fstatvfs", create=True, return_value=Mock(f_flag=1)), patch.object(render.os, "close"):
                if accepted: self.assertTrue(render.verify_view_mount(config))
                else:
                    with self.assertRaises(ValueError): render.verify_view_mount(config)
        config["branches"][0]["expected_uuid"] = "22222222-2222-2222-2222-222222222222"
        with self.assertRaises(ValueError): render.verify_view_mount(config)


if __name__ == "__main__": unittest.main()
