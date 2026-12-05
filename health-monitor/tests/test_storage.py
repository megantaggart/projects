"""NAS storage policy using synthetic directories and mocked network checks."""

import ctypes
import errno
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from healthdb import storage


class StorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="health-monitor-storage-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.root = self.directory / "synthetic-nas" / "Health"
        self.root.mkdir(parents=True)
        self.data = self.root / "health-monitor"
        environment = mock.patch.dict(os.environ, {"HEALTHDB_NAS_ROOT": str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)
        network = mock.patch.object(storage, "_is_network_filesystem", return_value=True)
        self.network = network.start()
        self.addCleanup(network.stop)

    def test_defaults_are_confined_and_do_not_create_directories(self):
        self.assertEqual(storage.nas_root(), self.root)
        self.assertEqual(storage.data_root(), self.data)
        self.assertEqual(storage.default_database(), self.data / "health.sqlite3")
        self.assertFalse(self.data.exists())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_explicit_network_root_is_resolved(self):
        with mock.patch.dict(os.environ, {"HEALTHDB_NAS_ROOT": str(self.root / ".")}):
            self.assertEqual(storage.nas_root(), self.root)
        self.network.assert_called_with(self.root)

    def test_writable_collector_mount_confines_inputs_and_outputs_to_device_subtree(self):
        device = self.root / 'synthetic-radar'
        device.mkdir()
        with mock.patch.dict(os.environ, {'HEALTHDB_WRITABLE_DATA_ROOT':str(device)}):
            self.assertEqual(storage.data_root(), device)
            self.assertEqual(storage.require_nas_path(device/'raw'/'sample.jsonl'), device/'raw'/'sample.jsonl')
            self.assertEqual(storage.require_nas_source(device/'raw'/'sample.jsonl'), device/'raw'/'sample.jsonl')
            for path in (self.root/'Archive'/'outside.json', self.data/'other.sqlite3'):
                with self.assertRaises(storage.StorageError):storage.require_nas_path(path)
                with self.assertRaises(storage.StorageError):storage.require_nas_source(path)
            with mock.patch.dict(os.environ, {'HEALTHDB_READONLY_DATA_ROOT':str(device)}):
                with self.assertRaises(storage.StorageError):storage.data_root()

    def test_writable_collector_mount_rejects_missing_local_or_redirected_roots(self):
        for root in ('', 'relative-device', str(self.root/'missing')):
            with self.subTest(root=root),mock.patch.dict(os.environ, {'HEALTHDB_WRITABLE_DATA_ROOT':root}):
                with self.assertRaises(storage.StorageError):storage.data_root()
        device=self.root/'synthetic-radar';device.mkdir()
        with mock.patch.dict(os.environ, {'HEALTHDB_WRITABLE_DATA_ROOT':str(device)}):
            self.network.return_value=False
            with self.assertRaises(storage.StorageError):storage.data_root()
            self.network.return_value=True
            nested=device/'local-mount'/'sample.jsonl'
            self.network.side_effect=lambda path:path!=nested
            with self.assertRaises(storage.StorageError):storage.require_nas_path(nested)
            self.network.side_effect=None
        redirect=self.root/'redirect';self._symlink(redirect,device,directory=True)
        with mock.patch.dict(os.environ, {'HEALTHDB_WRITABLE_DATA_ROOT':str(redirect)}):
            with self.assertRaises(storage.StorageError):storage.data_root()

    def test_offline_failure_never_creates_root_or_falls_back(self):
        missing = self.directory / "offline-nas" / "Health"
        with mock.patch.dict(os.environ, {"HEALTHDB_NAS_ROOT": str(missing)}):
            with self.assertRaises(storage.StorageError):
                storage.default_database()
        self.assertFalse(missing.parent.exists())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_existing_local_root_is_rejected_without_fallback(self):
        self.network.return_value = False
        with self.assertRaisesRegex(storage.StorageError, "network filesystem"):
            storage.default_database()
        self.assertFalse(self.data.exists())

    def test_network_is_rechecked_after_earlier_success(self):
        self.assertEqual(storage.nas_root(), self.root)
        self.network.return_value = False
        with self.assertRaises(storage.StorageError):
            storage.default_database()

    def test_root_must_be_existing_directory(self):
        regular_file = self.directory / "synthetic-file"
        regular_file.write_text("synthetic", encoding="utf-8")
        with mock.patch.dict(os.environ, {"HEALTHDB_NAS_ROOT": str(regular_file)}):
            with self.assertRaisesRegex(storage.StorageError, "directory"):
                storage.nas_root()

    def test_empty_and_relative_roots_are_rejected(self):
        for configured in ("", " ", "relative-nas"):
            with self.subTest(configured=configured):
                with mock.patch.dict(os.environ, {"HEALTHDB_NAS_ROOT": configured}):
                    with self.assertRaises(storage.StorageError):
                        storage.nas_root()

    def test_paths_must_stay_in_private_subtree(self):
        for candidate in (
            self.root / "health.sqlite3",
            self.root / "another-project" / "health.sqlite3",
            self.root / "health-monitor-other" / "health.sqlite3",
            self.directory / "local.sqlite3",
        ):
            with self.subTest(candidate=candidate):
                with self.assertRaisesRegex(storage.StorageError, "NAS data subtree"):
                    storage.require_nas_path(candidate)

    def test_missing_path_inside_private_subtree_is_allowed(self):
        candidate = self.data / "backups" / "synthetic.sqlite3"
        self.assertEqual(storage.require_nas_path(candidate), candidate)
        self.assertFalse(self.data.exists())

    def test_parent_traversal_is_rejected_even_when_result_would_be_inside(self):
        candidate = self.data / "backups" / ".." / "synthetic.sqlite3"
        with self.assertRaisesRegex(storage.StorageError, "traversal"):
            storage.require_nas_path(candidate)

    def test_local_nested_mount_is_rejected(self):
        self.network.side_effect = lambda path: path != self.data / "local-mount" / "db.sqlite3"
        with self.assertRaisesRegex(storage.StorageError, "network filesystem"):
            storage.require_nas_path(self.data / "local-mount" / "db.sqlite3")

    def test_data_path_cannot_be_a_regular_file(self):
        self.data.write_text("synthetic", encoding="utf-8")
        with self.assertRaisesRegex(storage.StorageError, "directory"):
            storage.data_root()

    def _symlink(self, link, target, *, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"Symlink creation unavailable: {error}")

    def test_symlink_to_outside_data_subtree_is_rejected(self):
        self.data.mkdir(parents=True)
        outside = self.root / "outside"
        outside.mkdir()
        self._symlink(self.data / "escape", outside, directory=True)
        with self.assertRaisesRegex(storage.StorageError, "NAS data subtree"):
            storage.require_nas_path(self.data / "escape" / "synthetic.sqlite3")

    def test_default_subtree_cannot_be_redirected_by_symlink(self):
        outside = self.root / "outside"
        outside.mkdir()
        self._symlink(self.data, outside, directory=True)
        with self.assertRaisesRegex(storage.StorageError, "NAS subtree"):
            storage.default_database()

    def test_archived_sources_are_allowed_under_health_root(self):
        source = self.root / "Archive" / "synthetic-original.csv"
        self.assertEqual(storage.require_nas_source(source), source)
        self.assertFalse(source.parent.exists())
        with self.assertRaises(storage.StorageError):
            storage.require_nas_path(source)

    def test_sources_cannot_escape_health_root(self):
        for source in (self.directory / "outside.csv", self.root / "Archive" / ".." / "input.csv"):
            with self.subTest(source=source):
                with self.assertRaises(storage.StorageError):
                    storage.require_nas_source(source)

    def test_source_symlinks_cannot_escape_health_root(self):
        outside = self.directory / "outside"
        outside.mkdir()
        self._symlink(self.root / "escape", outside, directory=True)
        with self.assertRaisesRegex(storage.StorageError, "NAS Health root"):
            storage.require_nas_source(self.root / "escape" / "input.csv")

    def test_source_on_nested_local_mount_is_rejected(self):
        source = self.root / "Archive" / "local-mount" / "input.csv"
        self.network.side_effect = lambda path: path != source
        with self.assertRaisesRegex(storage.StorageError, "network filesystem"):
            storage.require_nas_source(source)

    def test_default_roots_match_platform(self):
        cases = (("win32", "N:\\Health"), ("linux", "/mnt/nas/Health"))
        for platform, expected in cases:
            with self.subTest(platform=platform):
                with mock.patch.dict(os.environ, {}, clear=True):
                    with mock.patch.object(storage, "_platform", return_value=platform):
                        with mock.patch.object(storage, "_resolve", return_value=self.root) as resolve:
                            with mock.patch.object(Path, "is_absolute", return_value=True):
                                self.assertEqual(storage.nas_root(), self.root)
                self.assertEqual(str(resolve.call_args.args[0]), str(Path(expected)))
                self.assertTrue(resolve.call_args.kwargs["strict"])


class ScopedReadonlyStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="health-monitor-readonly-test-")
        self.addCleanup(temporary.cleanup)
        self.parent = Path(temporary.name).resolve() / "Health"
        self.data = self.parent / "health-monitor"
        self.data.mkdir(parents=True)
        environment = mock.patch.dict(os.environ, {
            "HEALTHDB_NAS_ROOT": str(self.parent),
            "HEALTHDB_READONLY_DATA_ROOT": str(self.data),
        })
        environment.start(); self.addCleanup(environment.stop)
        network = mock.patch.object(storage, "_is_network_filesystem", return_value=True)
        self.network = network.start(); self.addCleanup(network.stop)
        statvfs = mock.patch.object(storage.os, "statvfs", create=True,
                                  return_value=mock.Mock(f_flag=getattr(os, "ST_RDONLY", 1)))
        self.statvfs = statvfs.start(); self.addCleanup(statvfs.stop)

    def test_scope_works_without_parent_network_mount_and_stays_confined(self):
        self.network.side_effect = lambda path: path.is_relative_to(self.data)
        self.assertEqual(storage.data_root(), self.data)
        self.assertEqual(storage.default_database(), self.data / "health.sqlite3")
        with self.assertRaises(storage.StorageError):
            storage.require_nas_path(self.parent / "Archive" / "outside.csv")
        with self.assertRaises(storage.StorageError):
            storage.require_nas_source(self.data / "source.csv")

    def test_existing_local_or_writable_root_rejected_without_fallback(self):
        self.network.return_value = False
        with self.assertRaises(storage.StorageError): storage.data_root()
        self.network.return_value = True
        self.statvfs.return_value.f_flag = 0
        with self.assertRaisesRegex(storage.StorageError, "read-only"): storage.data_root()
        self.assertEqual(list(self.data.iterdir()), [])

    def test_missing_empty_relative_or_unnormalized_scope_never_created(self):
        for value in ("", " ", "relative", str(self.data / ".." / "health-monitor"), str(self.data / "missing")):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"HEALTHDB_READONLY_DATA_ROOT": value}):
                with self.assertRaises(storage.StorageError): storage.data_root()
        self.assertEqual(list(self.data.iterdir()), [])

    def test_nested_local_or_writable_network_mount_is_rejected(self):
        candidate = self.data / "nested" / "database.sqlite3"
        self.network.side_effect = lambda path: path != candidate
        with self.assertRaisesRegex(storage.StorageError, "network filesystem"):
            storage.require_nas_path(candidate)
        self.network.side_effect = None
        self.network.return_value = True
        self.statvfs.side_effect = lambda path: mock.Mock(f_flag=0 if path == candidate else getattr(os, "ST_RDONLY", 1))
        with self.assertRaisesRegex(storage.StorageError, "read-only"):
            storage.require_nas_path(candidate)

    def test_scope_network_and_readonly_status_rechecked(self):
        self.assertEqual(storage.data_root(), self.data)
        self.network.return_value = False
        with self.assertRaises(storage.StorageError): storage.default_database()
        self.network.return_value = True
        self.statvfs.return_value.f_flag = 0
        with self.assertRaises(storage.StorageError): storage.default_database()

    def test_symlink_scope_and_escape_rejected(self):
        alias = self.parent / "alias"
        outside = self.parent / "outside"
        outside.mkdir()
        try:
            alias.symlink_to(self.data, target_is_directory=True)
            (self.data / "escape").symlink_to(outside, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"Synthetic symlinks unavailable: {error}")
        with mock.patch.dict(os.environ, {"HEALTHDB_READONLY_DATA_ROOT": str(alias)}):
            with self.assertRaisesRegex(storage.StorageError, "nonsymlink"): storage.data_root()
        with self.assertRaisesRegex(storage.StorageError, "NAS data subtree"):
            storage.require_nas_path(self.data / "escape" / "database.sqlite3")


class NetworkDetectionTests(unittest.TestCase):
    def mountpoint(self, value):
        return str(value).replace("\\", r"\134").replace(" ", r"\040")

    def mount(self, number, path, filesystem):
        return f"{number} 1 0:1 / {self.mountpoint(path)} rw - {filesystem} synthetic rw"

    def test_linux_only_accepts_network_filesystem_types(self):
        root = Path.cwd().anchor
        path = Path(root) / "synthetic-nas" / "Health"
        for filesystem in ("cifs", "nfs", "nfs4", "smb3", "ext4", "tmpfs", "autofs", "overlay"):
            with self.subTest(filesystem=filesystem):
                text = self.mount(1, Path(root), filesystem)
                self.assertEqual(
                    storage._linux_mount_is_network(path, text),
                    filesystem in {"cifs", "nfs", "nfs4", "smb3"},
                )

    def test_linux_longest_mount_wins_and_respects_path_boundaries(self):
        root = Path(Path.cwd().anchor)
        nas = root / "synthetic-nas"
        text = "\n".join((
            self.mount(1, root, "ext4"),
            self.mount(2, nas, "nfs4"),
            self.mount(3, nas / "Health" / "nested-local", "tmpfs"),
        ))
        self.assertTrue(storage._linux_mount_is_network(nas / "Health", text))
        self.assertFalse(storage._linux_mount_is_network(nas / "Health" / "nested-local" / "db", text))
        self.assertFalse(storage._linux_mount_is_network(root / "synthetic-nas-other", text))

    def test_linux_decodes_mountinfo_escapes(self):
        nas = Path(Path.cwd().anchor) / "synthetic nas"
        text = self.mount(1, nas, "cifs")
        self.assertTrue(storage._linux_mount_is_network(nas / "Health", text))

    def test_linux_allows_network_mount_stacked_on_autofs(self):
        nas = Path(Path.cwd().anchor) / "synthetic-nas"
        for filesystem in ("cifs", "nfs", "nfs4", "smb3"):
            with self.subTest(filesystem=filesystem):
                text = self.mount(1, nas, "autofs") + "\n" + self.mount(2, nas, filesystem)
                self.assertTrue(storage._linux_mount_is_network(nas / "Health", text))

    def test_linux_autofs_without_network_mount_is_rejected(self):
        nas = Path(Path.cwd().anchor) / "synthetic-nas"
        for filesystem in ("autofs", "ext4", "tmpfs"):
            with self.subTest(filesystem=filesystem):
                text = self.mount(1, nas, "autofs") + "\n" + self.mount(2, nas, filesystem)
                self.assertFalse(storage._linux_mount_is_network(nas / "Health", text))

    def test_linux_missing_malformed_or_ambiguous_mounts_fail_closed(self):
        nas = Path(Path.cwd().anchor) / "synthetic-nas"
        for text in ("", "malformed", self.mount(1, nas, "nfs") + "\n" + self.mount(2, nas, "tmpfs")):
            with self.subTest(mountinfo=text):
                self.assertFalse(storage._linux_mount_is_network(nas / "Health", text))

    def test_linux_missing_mountinfo_fails_closed(self):
        with mock.patch.object(storage, "_platform", return_value="linux"):
            with mock.patch.object(Path, "read_text", side_effect=OSError("synthetic unavailable")):
                self.assertFalse(storage._is_network_filesystem(Path.cwd()))

    def test_linux_requires_actual_network_filesystem_magic(self):
        nas = Path(Path.cwd().anchor) / "synthetic-nas"
        mountinfo = self.mount(1, nas, "autofs") + "\n" + self.mount(2, nas, "cifs")
        for filesystem_type in (0xFF534D42, 0xFE534D42, 0x6969, 0xEF53, 0x01021994, 0x0187, None):
            with self.subTest(filesystem_type=filesystem_type):
                with mock.patch.object(storage, "_platform", return_value="linux"):
                    with mock.patch.object(Path, "read_text", return_value=mountinfo):
                        with mock.patch.object(storage, "_linux_filesystem_type", return_value=filesystem_type):
                            self.assertEqual(
                                storage._is_network_filesystem(nas / "Health"),
                                filesystem_type in {0xFF534D42, 0xFE534D42, 0x6969},
                            )

    def test_linux_network_magic_does_not_bypass_local_nested_mount(self):
        nas = Path(Path.cwd().anchor) / "synthetic-nas"
        mountinfo = self.mount(1, nas, "cifs") + "\n" + self.mount(2, nas / "local", "ext4")
        with mock.patch.object(storage, "_platform", return_value="linux"):
            with mock.patch.object(Path, "read_text", return_value=mountinfo):
                with mock.patch.object(storage, "_linux_filesystem_type", return_value=0xFF534D42):
                    self.assertFalse(storage._is_network_filesystem(nas / "local" / "db"))

    def statfs_library(self, filesystem_type, result=0):
        library = mock.Mock()

        def statfs(path, buffer):
            ctypes.cast(buffer, ctypes.POINTER(ctypes.c_long))[0] = ctypes.c_long(filesystem_type).value
            return result

        library.statfs.side_effect = statfs
        return library

    def test_linux_statfs_checks_nearest_existing_ancestor_for_new_output(self):
        with tempfile.TemporaryDirectory(prefix="health-monitor-statfs-test-") as temporary:
            directory = Path(temporary).resolve()
            library = self.statfs_library(0xFF534D42)
            with mock.patch.object(ctypes, "CDLL", return_value=library):
                self.assertEqual(
                    storage._linux_filesystem_type(directory / "new-output" / "database.sqlite3"),
                    0xFF534D42,
                )
            self.assertEqual(library.statfs.call_args.args[0], os.fsencode(directory))
            self.assertEqual(list(directory.iterdir()), [])

    def test_linux_statfs_failure_is_rejected(self):
        library = self.statfs_library(0xFF534D42, result=-1)
        with mock.patch.object(ctypes, "CDLL", return_value=library):
            self.assertIsNone(storage._linux_filesystem_type(Path.cwd()))

    def test_linux_statfs_missing_name_with_cached_positive_stat_checks_parent(self):
        candidate = Path.cwd() / 'synthetic-missing-status.json'
        library = mock.Mock()

        def statfs(path, buffer):
            if path == os.fsencode(candidate):
                ctypes.set_errno(errno.ENOENT)
                return -1
            self.assertEqual(path, os.fsencode(candidate.parent))
            ctypes.cast(buffer, ctypes.POINTER(ctypes.c_long))[0] = ctypes.c_long(0xFF534D42).value
            return 0

        library.statfs.side_effect = statfs
        with mock.patch.object(Path, 'stat', return_value=mock.Mock()), \
                mock.patch.object(ctypes, 'CDLL', return_value=library):
            self.assertEqual(storage._linux_filesystem_type(candidate), 0xFF534D42)
        self.assertEqual(library.statfs.call_count, 2)

    def test_linux_statfs_other_errors_never_fall_back_to_parent(self):
        for error in (errno.EACCES, errno.EIO, errno.ESTALE):
            with self.subTest(error=error):
                library = mock.Mock()

                def statfs(path, buffer):
                    ctypes.set_errno(error)
                    return -1

                library.statfs.side_effect = statfs
                with mock.patch.object(ctypes, 'CDLL', return_value=library):
                    self.assertIsNone(storage._linux_filesystem_type(Path.cwd()))
                self.assertEqual(library.statfs.call_count, 1)

    def test_linux_statfs_missing_filesystem_root_stops_without_fallback(self):
        library = mock.Mock()

        def statfs(path, buffer):
            ctypes.set_errno(errno.ENOENT)
            return -1

        library.statfs.side_effect = statfs
        with mock.patch.object(ctypes, 'CDLL', return_value=library):
            self.assertIsNone(storage._linux_filesystem_type(Path(Path.cwd().anchor)))
        self.assertEqual(library.statfs.call_count, 1)

    def test_linux_statfs_library_failure_is_rejected(self):
        with mock.patch.object(ctypes, "CDLL", side_effect=OSError("synthetic unavailable")):
            self.assertIsNone(storage._linux_filesystem_type(Path.cwd()))

    def test_linux_statfs_inaccessible_path_fails_closed(self):
        with mock.patch.object(Path, "stat", side_effect=PermissionError("synthetic denied")):
            with mock.patch.object(ctypes, "CDLL") as library:
                self.assertIsNone(storage._linux_filesystem_type(Path.cwd()))
        library.assert_not_called()

    def test_windows_requires_drive_remote(self):
        kernel32 = mock.Mock()
        root = Path(Path.cwd().anchor) / "synthetic-nas"
        for drive_type in (0, 1, 2, 3, 4, 5, 6):
            with self.subTest(drive_type=drive_type):
                kernel32.GetDriveTypeW.return_value = drive_type
                with mock.patch.object(ctypes, "WinDLL", return_value=kernel32, create=True):
                    self.assertEqual(storage._windows_network_filesystem(root), drive_type == 4)
                kernel32.GetDriveTypeW.assert_called_with(root.anchor)

    def test_windows_detection_failure_fails_closed(self):
        with mock.patch.object(ctypes, "WinDLL", side_effect=OSError("synthetic offline"), create=True):
            self.assertFalse(storage._windows_network_filesystem(Path.cwd()))

    def test_unsupported_platform_fails_closed(self):
        with mock.patch.object(storage, "_platform", return_value="unsupported"):
            self.assertFalse(storage._is_network_filesystem(Path.cwd()))


if __name__ == "__main__":
    unittest.main()
