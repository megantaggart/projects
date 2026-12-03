"""Synthetic online database and state-file migration backup checks."""

import importlib.util
from pathlib import Path
import sqlite3
import tarfile
import tempfile
import unittest

source = Path(__file__).resolve().parents[1] / "tools" / "service_migration_backup.py"
spec = importlib.util.spec_from_file_location("service_migration_backup", source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class MigrationBackup(unittest.TestCase):
    def test_online_snapshot_preserves_committed_wal_changes(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "example.sqlite"
            connection = sqlite3.connect(path)
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("CREATE TABLE example (value TEXT)")
            connection.execute("INSERT INTO example VALUES ('synthetic')")
            connection.commit()
            try:
                payload = module.sqlite_snapshot(path)
                self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone(), ("wal",))
                check = sqlite3.connect(":memory:")
                try:
                    check.deserialize(payload)
                    self.assertEqual(check.execute("SELECT value FROM example").fetchone(), ("synthetic",))
                finally:
                    check.close()
            finally:
                connection.close()

    def test_archive_guard_failure_has_no_local_fallback(self):
        with tempfile.TemporaryDirectory() as name:
            target = Path(name) / "test.tar.gz"
            def reject(path):
                raise ValueError("NAS unavailable")
            with self.assertRaises(ValueError):
                module.write_archive(target, [("example", b"synthetic", 0o600)], reject)
            self.assertEqual(list(Path(name).iterdir()), [])

    def test_archive_verifies_contents_and_rejects_overwrite(self):
        with tempfile.TemporaryDirectory() as name:
            target = Path(name) / "test.tar.gz"
            result = module.write_archive(target, [("config/example", b"synthetic", 0o600)], lambda path: path)
            self.assertEqual(len(result["files"]), 1)
            with tarfile.open(target) as archive:
                self.assertEqual(archive.extractfile("config/example").read(), b"synthetic")
            with self.assertRaises(ValueError):
                module.write_archive(target, [], lambda path: path)

    def test_archive_traversal_is_rejected_and_pending_removed(self):
        with tempfile.TemporaryDirectory() as name:
            target = Path(name) / "test.tar.gz"
            with self.assertRaises(ValueError):
                module.write_archive(target, [("../bad", b"synthetic", 0o600)], lambda path: path)
            self.assertEqual(list(Path(name).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
