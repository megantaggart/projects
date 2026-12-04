"""Synthetic NAS/USB identity refusals and real local rsync file semantics."""
from contextlib import contextmanager
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import usb_backup as backup


def config(**changes):
    value = {"disk_id": "synthetic-a", "source_root": "/mnt/synthetic-nas",
             "source_paths": ["Books", "Documents/Archive"], "destination_root": "/mnt/synthetic-usb",
             "evidence_root": "/mnt/synthetic-evidence", "expected_uuid": "01234567-1234-5678-abcd-0123456789ab",
             "sentinel_token": "a" * 64}
    return value | changes


class ConfigurationTests(unittest.TestCase):
    def test_assignments_reject_traversal_empty_and_overlapping_paths(self):
        for paths in (["../outside"], ["/absolute"], ["a//b"], ["a/./b"], ["a\\b"],
                      ["Books", "Books/fiction"], ["Books", "Books"], []):
            with self.subTest(paths=paths), self.assertRaises(backup.Refused):
                backup.validate_config(config(source_paths=paths))
        backup.validate_config(config(source_paths=["folder with spaces", "--not-a-command"]))

    def test_no_assigned_subtree_can_be_silently_excluded(self):
        for excluded in (["Books"], ["Documents"]):
            with self.assertRaises(backup.Refused):
                backup.validate_config(config(exclude_paths=excluded))
        backup.validate_config(config(exclude_paths=["Books/runtime-log"]))

    def test_only_plain_absolute_configured_paths_and_explicit_limits(self):
        for key, value in (("source_root", "/mnt/a/../b"), ("destination_root", "/"),
                           ("expected_uuid", "disk-label"), ("minimum_free_bytes", True),
                           ("disk_id", "../other"), ("sentinel_token", "short")):
            with self.subTest(key=key), self.assertRaises(backup.Refused):
                backup.validate_config(config(**{key: value}))

    def test_private_assignment_pointer_stays_under_nas_and_cannot_mix_inline_names(self):
        c = config(); c.pop("source_paths"); c["assignment_manifest"] = c["evidence_root"] + "/assignments/synthetic-a.json"
        backup.validate_config(c)
        for changes in ({"source_paths": ["private-name"]}, {"assignment_manifest": "/tmp/assignments.json"},
                        {"exclude_paths": ["private-name"]}, {"assignment_sha256": "not-a-hash"}):
            with self.subTest(changes=changes), self.assertRaises(backup.Refused): backup.validate_config(c | changes)


class NasAssignmentManifestTests(unittest.TestCase):
    def test_private_manifest_is_hash_bound_and_does_not_override_disk_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root / "assignments").mkdir()
            raw = json.dumps({"disk_id": "synthetic-a", "source_paths": ["private-folder"], "exclude_paths": []}).encode()
            manifest = root / "assignments" / "synthetic-a.json"; manifest.write_bytes(raw)
            c = config(evidence_root=str(root)); c.pop("source_paths")
            c.update(assignment_manifest=str(manifest), assignment_sha256=hashlib.sha256(raw).hexdigest())
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with patch.object(backup, "verify_network"):
                    resolved = backup.resolve_assignments(c, fd)
                    self.assertEqual(resolved["source_paths"], ["private-folder"])
                    self.assertNotIn("source_paths", c)
                    self.assertNotIn("assignment_manifest", resolved)
                    with self.assertRaises(backup.Refused): backup.resolve_assignments(c | {"assignment_sha256": "b" * 64}, fd)
                    manifest.write_text(json.dumps({"disk_id": "foreign", "source_paths": ["private-folder"]}))
                    no_hash = {k: v for k, v in c.items() if k != "assignment_sha256"}
                    with self.assertRaises(backup.Refused): backup.resolve_assignments(no_hash, fd)
                    manifest.write_text(json.dumps({"disk_id": "synthetic-a", "source_paths": ["private-folder"],
                                                   "destination_root": "/untrusted"}))
                    with self.assertRaises(backup.Refused): backup.resolve_assignments(no_hash, fd)
            finally: os.close(fd)

    def test_manifest_components_and_final_file_never_follow_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root / "actual").mkdir(); (root / "actual" / "manifest.json").write_text('{}')
            (root / "redirect").symlink_to(root / "actual", target_is_directory=True)
            (root / "alias.json").symlink_to(root / "actual" / "manifest.json")
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                for name in ("redirect/manifest.json", "alias.json"):
                    c = config(evidence_root=str(root)); c.pop("source_paths"); c["assignment_manifest"] = str(root / name)
                    with self.subTest(name=name), patch.object(backup, "verify_network"), self.assertRaises(OSError):
                        backup.resolve_assignments(c, fd)
            finally: os.close(fd)


class FilesystemIdentityTests(unittest.TestCase):
    def test_network_source_requires_actual_network_fs_and_kernel_readonly(self):
        for kind, flag, expected in (("cifs", os.ST_RDONLY, True), ("ext4", os.ST_RDONLY, False),
                                     ("cifs", 0, False), ("autofs", os.ST_RDONLY, False)):
            with self.subTest(kind=kind, flag=flag), patch.object(backup, "mount_entry", return_value={"fstype": kind}), \
                    patch.object(backup.os, "fstatvfs", return_value=Mock(f_flag=flag)):
                if expected:
                    backup.verify_network(7, readonly=True)
                else:
                    with self.assertRaises(backup.Refused): backup.verify_network(7, readonly=True)

    def test_network_guard_binds_the_intended_share_and_filesystem_root(self):
        expected = {"fstype": "cifs", "source": "//example.invalid/share", "root": "/scope"}
        for actual, allowed in ((expected, True), (expected | {"source": "//example.invalid/foreign"}, False),
                                (expected | {"root": "/different"}, False), (expected | {"fstype": "nfs4"}, False)):
            with self.subTest(actual=actual), patch.object(backup, "mount_entry", return_value=actual), \
                    patch.object(backup.os, "fstatvfs", return_value=Mock(f_flag=os.ST_RDONLY)):
                if allowed: backup.verify_network(7, readonly=True, identity=expected)
                else:
                    with self.assertRaises(backup.Refused): backup.verify_network(7, readonly=True, identity=expected)

    def test_nas_identity_config_accepts_prefix_roots_and_refuses_inline_credentials(self):
        expected = {"fstype": "cifs", "source": "//example.invalid/share[/scope]", "root": "/scope"}
        backup.validate_config(config(source_identity=expected))
        for identity in (expected | {"source": "//user:password@example.invalid/share"},
                         expected | {"root": "/../scope"}, expected | {"extra": "unreviewed"}):
            with self.assertRaises(backup.Refused): backup.validate_config(config(source_identity=identity))

    def test_local_fallback_or_wrong_mount_never_reaches_marker_or_device_read(self):
        entry = {"fstype": "ext4", "target": "/", "root": "/", "options": {"rw", "nosuid", "nodev", "noexec"}}
        with patch.object(backup, "mount_entry", return_value=entry), \
                patch.object(backup.os, "fstat", return_value=Mock(st_dev=os.makedev(8, 17))), \
                patch.object(backup.os, "fstatvfs", return_value=Mock(f_flag=0)), \
                patch.object(backup, "read_json_at") as read, patch.object(backup.subprocess, "run") as run:
            with self.assertRaises(backup.Refused): backup.verify_destination(7, config())
        read.assert_not_called(); run.assert_not_called()

    def test_exact_sentinel_binds_current_usb_uuid_and_disk_identity(self):
        c = config()
        entry = {"fstype": "ext4", "target": c["destination_root"], "root": "/", "device": "8:17",
                 "options": {"rw", "nosuid", "nodev", "noexec"}}
        correct = {"schema": 1, "disk_id": c["disk_id"], "uuid": c["expected_uuid"], "token": c["sentinel_token"]}
        for marker, accepted in ((correct, True), (correct | {"token": "b" * 64}, False),
                                  (correct | {"disk_id": "foreign"}, False), (correct | {"extra": 1}, False)):
            with self.subTest(accepted=accepted), patch.object(backup, "mount_entry", return_value=entry), \
                    patch.object(backup.os, "fstat", return_value=Mock(st_dev=os.makedev(8, 17))), \
                    patch.object(backup.os, "fstatvfs", return_value=Mock(f_flag=0)), \
                    patch.object(backup, "read_json_at", return_value=marker):
                if accepted: backup.verify_destination(7, c, check_uuid=False)
                else:
                    with self.assertRaises(backup.Refused): backup.verify_destination(7, c, check_uuid=False)

    def test_open_absolute_refuses_symlink_component(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root / "actual").mkdir(); (root / "link").symlink_to(root / "actual", target_is_directory=True)
            with self.assertRaises(OSError): backup.open_absolute(str(root / "link"))

    def test_invalid_or_symlinked_metadata_cannot_be_a_success_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                (root / "outside").write_text('{}')
                (root / backup.STATE).symlink_to(root / "outside")
                with self.assertRaises(OSError): backup.state_document(fd)
                (root / backup.STATE).unlink(); (root / backup.STATE).write_text('{')
                with self.assertRaises(ValueError): backup.state_document(fd)
            finally: os.close(fd)

    def test_nested_local_mount_is_not_silently_skipped(self):
        mounts = "30 1 0:1 / /mnt/nas ro - cifs //example.invalid/share ro\n31 1 8:1 / /mnt/nas/private rw - ext4 /dev/example rw\n"
        with patch.object(backup.Path, "read_text", return_value=mounts):
            with self.assertRaises(backup.Refused): backup.reject_nested_mounts("/mnt/nas")

    def test_minimum_reserve_holds_ten_percent_even_with_zero_configured_reserve(self):
        usage = Mock(f_blocks=1000, f_frsize=4096, f_bavail=99)
        with patch.object(backup.os, "fstatvfs", return_value=usage):
            self.assertFalse(backup.free_space_ok(7, config()))
            usage.f_bavail = 101
            self.assertTrue(backup.free_space_ok(7, config()))
            self.assertFalse(backup.free_space_ok(7, config(minimum_free_bytes=1024 * 1024)))


class CheckpointTests(unittest.TestCase):
    def test_initial_active_copy_is_fresh_but_not_a_successful_backup(self):
        state = {"running": True, "heartbeat_at": 990, "completed_once": False, "last_success_at": 0}
        result = backup.operational_receipt(state, config(), now=1000, runner_is_alive=True)
        self.assertTrue(result["running"]); self.assertTrue(result["initializing"])
        self.assertFalse(result["healthy"]); self.assertEqual(result["last_success_at"], 0)

    def test_old_success_cannot_hide_later_failure_missing_mount_or_overdue_age(self):
        state = {"completed_once": True, "last_success_at": 900}
        self.assertTrue(backup.operational_receipt(state, config(), now=1000)["healthy"])
        for changes, mounted, now in (({"last_attempt_failed": True}, True, 1000), ({}, False, 1000), ({}, True, 99999)):
            self.assertFalse(backup.operational_receipt(state | changes, config(), mounted=mounted, now=now)["healthy"])

    def test_zero_future_or_nonfinite_success_never_becomes_healthy(self):
        for value in (0, float("nan"), float("inf"), 2000):
            with self.subTest(value=value):
                self.assertFalse(backup.operational_receipt({"completed_once": True, "last_success_at": value}, config(), now=1000)["healthy"])

    def test_dead_or_stalled_runner_cannot_hide_behind_a_recent_good_backup(self):
        state = {"completed_once": True, "last_success_at": 900, "running": True, "heartbeat_at": 990}
        self.assertTrue(backup.operational_receipt(state, config(), now=1000, runner_is_alive=True)["healthy"])
        self.assertFalse(backup.operational_receipt(state, config(), now=1000, runner_is_alive=False)["healthy"])
        self.assertFalse(backup.operational_receipt(state | {"heartbeat_at": 800}, config(), now=1000,
                                                   runner_is_alive=True)["healthy"])
        identity = backup.runner_identity()
        self.assertTrue(backup.runner_alive({"runner": identity}))
        self.assertFalse(backup.runner_alive({"runner": identity | {"start_ticks": "foreign"}}))


class RsyncSemantics(unittest.TestCase):
    def test_commands_never_delete_source_or_destination_and_use_pinned_descriptors(self):
        args = backup.rsync_arguments(10, 11, 12, source_name="--keep me", filter_fd=13, filter_name="synthetic.rules", bwlimit=40000)
        self.assertNotIn("--delete", args); self.assertNotIn("--inplace", args); self.assertNotIn("--remove-source-files", args)
        self.assertEqual(args[-2:], ["/proc/self/fd/10/", "/proc/self/fd/11/"])
        self.assertIn("--", args); self.assertIn("--exclude-from=/proc/self/fd/13/synthetic.rules", args)
        self.assertIn("--files-from=-", args); self.assertNotIn("--keep me", " ".join(args))
        self.assertEqual(backup.exclusion_bytes(["a[b].log"]), b"/a\\[b].log\0/a\\[b].log/***\0")

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("rsync"), "Linux rsync integration")
    def test_real_rsync_reads_inherited_fds_keeps_whole_files_history_and_removed_source_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("source", "current", "history", "synthetic-nas-evidence"): (root / name).mkdir()
            source = root / "source"; current = root / "current"; history = root / "history"
            (source / "kept.txt").write_text("initial ordinary file\n")
            (source / "later-deleted.txt").write_text("retained when source disappears\n")
            (source / "unsafe-link").symlink_to("/etc/passwd")
            fds = []
            for name in ("source", "current", "history"):
                original = os.open(root / name, os.O_RDONLY | os.O_DIRECTORY)
                fds.append(fcntl.fcntl(original, fcntl.F_DUPFD, 40))
                os.close(original)
            try:
                args = backup.rsync_arguments(*fds)
                first = subprocess.run(args, capture_output=True, text=True, pass_fds=fds, timeout=15)
                self.assertEqual(first.returncode, 0, first.stderr)
                self.assertEqual((current / "kept.txt").read_text(), "initial ordinary file\n")
                self.assertFalse((current / "unsafe-link").exists())
                (source / "kept.txt").write_text("updated longer ordinary file contents\n")
                (source / "later-deleted.txt").unlink()
                second = subprocess.run(args, capture_output=True, text=True, pass_fds=fds, timeout=15)
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertEqual((current / "kept.txt").read_text(), "updated longer ordinary file contents\n")
                self.assertEqual((history / "kept.txt").read_text(), "initial ordinary file\n")
                self.assertTrue((current / "later-deleted.txt").is_file())
            finally:
                for fd in fds: os.close(fd)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("rsync"), "Linux rsync integration")
    def test_real_rsync_single_file_keeps_its_original_option_like_name(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("source", "current", "history"): (root / name).mkdir()
            (root / "source" / "--ordinary file").write_text("synthetic payload\n")
            fds = [os.open(root / name, os.O_RDONLY | os.O_DIRECTORY) for name in ("source", "current", "history")]
            try:
                result = subprocess.run(backup.rsync_arguments(*fds, source_name="--ordinary file"),
                                        input=b"--ordinary file\0", capture_output=True, pass_fds=fds, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((root / "current" / "--ordinary file").read_text(), "synthetic payload\n")
                self.assertEqual(len(list((root / "current").iterdir())), 1)
            finally:
                for fd in fds: os.close(fd)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("rsync"), "Linux rsync integration")
    def test_real_rsync_exclusions_use_pinned_evidence_file_and_match_literal_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("source", "current", "history"): (root / name).mkdir()
            (root / "source" / "a[b].log").write_text("excluded synthetic log\n")
            (root / "source" / "ab.log").write_text("ordinary synthetic file\n")
            fds = [os.open(root / name, os.O_RDONLY | os.O_DIRECTORY) for name in ("source", "current", "history")]
            evidence = root / "synthetic-nas-evidence"
            evidence.mkdir(exist_ok=True)
            filters = os.open(evidence, os.O_RDONLY | os.O_DIRECTORY)
            try:
                (evidence / "synthetic.rules").write_bytes(backup.exclusion_bytes(["a[b].log"]))
                args = backup.rsync_arguments(*fds, filter_fd=filters, filter_name="synthetic.rules")
                self.assertNotIn("a[b].log", " ".join(args))
                result = subprocess.run(args, capture_output=True, pass_fds=(*fds, filters), timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse((root / "current" / "a[b].log").exists())
                self.assertTrue((root / "current" / "ab.log").is_file())
            finally:
                for fd in (*fds, filters): os.close(fd)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("rsync"), "Linux rsync integration")
    def test_rsync_keeps_drive_lock_if_supervisor_descriptor_is_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "source").write_bytes(b"synthetic" * 8192)
            lock = os.open(root / "lock", os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX)
            process = subprocess.Popen(["rsync", "--bwlimit=1", str(root / "source"), str(root / "copy")],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       pass_fds=(lock,), start_new_session=True)
            try:
                time.sleep(.2)
                os.close(lock); lock = None
                self.assertIsNone(process.poll())
                other = os.open(root / "lock", os.O_RDWR)
                try:
                    with self.assertRaises(BlockingIOError): fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally: os.close(other)
            finally:
                if lock is not None: os.close(lock)
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=5)


if __name__ == "__main__": unittest.main()
