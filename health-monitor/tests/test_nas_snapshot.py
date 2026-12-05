"""Synthetic persistence checks for the in-memory SQLite/NAS snapshot store."""

from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from healthdb import store


class NASStorageSnapshotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="health-monitor-snapshot-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.database = self.root / "health.sqlite3"
        # Production has no local-storage bypass. These paths contain synthetic
        # bytes only and are permitted solely through test mocks.
        for name in ("require_nas_path", "require_nas_source"):
            guard = mock.patch.object(store, name, side_effect=lambda path: Path(path).resolve())
            guard.start()
            self.addCleanup(guard.stop)
        self.connection = store.connect(self.database)
        self.addCleanup(self.connection.close)

    def insert_source(self, label):
        raw = f"synthetic snapshot source: {label}".encode("ascii")
        self.connection.execute(
            "INSERT INTO sources (sha256, original_bytes, first_imported_at) VALUES (?, ?, ?)",
            (hashlib.sha256(raw).hexdigest(), raw, "2026-12-01T09:00:00+00:00"),
        )
        return raw

    def source_bytes(self, connection):
        return [
            row[0] for row in connection.execute("SELECT original_bytes FROM sources ORDER BY id")
        ]

    def saved_source_bytes(self, database=None):
        with closing(store.read_only(database or self.database)) as reader:
            self.assertEqual(reader.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            return self.source_bytes(reader)

    def test_committed_state_persists_after_writer_closes_and_reopens(self):
        raw = self.insert_source("committed")
        self.connection.commit()
        self.connection.close()

        with closing(store.connect(self.database)) as reopened:
            self.assertEqual(self.source_bytes(reopened), [raw])
        self.assertEqual(self.saved_source_bytes(), [raw])

    def test_uncommitted_rows_are_absent_from_independent_reader(self):
        committed = self.insert_source("committed")
        self.connection.commit()
        self.insert_source("uncommitted")

        self.assertEqual(self.saved_source_bytes(), [committed])
        self.assertEqual(len(self.source_bytes(self.connection)), 2)

    def test_existing_reader_keeps_immutable_snapshot_after_writer_commits(self):
        first = self.insert_source("first")
        self.connection.commit()
        with closing(store.read_only(self.database)) as earlier_reader:
            second = self.insert_source("second")
            self.connection.commit()

            self.assertEqual(self.source_bytes(earlier_reader), [first])
            self.assertEqual(self.saved_source_bytes(), [first, second])

    def test_rollback_keeps_snapshot_bytes_unchanged(self):
        committed = self.insert_source("committed")
        self.connection.commit()
        before = self.database.read_bytes()
        self.insert_source("rolled-back")
        self.connection.rollback()

        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual(self.source_bytes(self.connection), [committed])
        self.assertEqual(self.saved_source_bytes(), [committed])

    def test_second_writer_is_refused_without_disturbing_first_writer(self):
        with self.assertRaises(ValueError):
            store.connect(self.database)

        committed = self.insert_source("first-writer-still-owns-lease")
        self.connection.commit()
        self.assertEqual(self.saved_source_bytes(), [committed])
        with self.assertRaises(ValueError):
            store.connect(self.database)

    def test_close_releases_writer_lease_and_discards_pending_changes(self):
        committed = self.insert_source("committed")
        self.connection.commit()
        self.insert_source("discard-on-close")
        self.connection.close()

        with closing(store.connect(self.database)) as next_writer:
            self.assertEqual(self.source_bytes(next_writer), [committed])
        self.assertEqual(self.saved_source_bytes(), [committed])

    def test_failed_atomic_replace_preserves_previous_committed_snapshot(self):
        committed = self.insert_source("committed")
        self.connection.commit()
        before = self.database.read_bytes()
        self.insert_source("failed-replacement")

        with mock.patch.object(store.os, "replace", side_effect=OSError("synthetic replace failure")):
            with self.assertRaisesRegex(OSError, "synthetic replace failure"):
                self.connection.commit()

        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual(self.saved_source_bytes(), [committed])
        self.connection.rollback()

    def test_failed_commit_cannot_leak_rows_into_a_later_successful_commit(self):
        committed = self.insert_source("committed")
        self.connection.commit()
        with mock.patch.object(store.os, "replace", side_effect=OSError("synthetic replace failure")):
            with self.assertRaises(OSError):
                with self.connection:
                    self.insert_source("failed-transaction")

        later = self.insert_source("later-successful-transaction")
        self.connection.commit()

        self.assertEqual(self.saved_source_bytes(), [committed, later])

    def test_failed_initial_snapshot_releases_writer_lease(self):
        fresh_database = self.root / "initial-failure.sqlite3"
        with mock.patch.object(store.os, "replace", side_effect=OSError("synthetic replace failure")):
            with self.assertRaises(OSError):
                store.connect(fresh_database)

        with closing(store.connect(fresh_database)) as writer:
            self.assertEqual(self.source_bytes(writer), [])

    def test_ownership_loss_after_fsync_cannot_publish_or_leak_pending_rows(self):
        committed=self.insert_source('committed');self.connection.commit()
        before=self.database.read_bytes()
        self.insert_source('fenced-before-publish')
        def fence():
            self.assertTrue(list(self.root.glob('health.sqlite3.pending-*')))
            self.assertEqual(self.database.read_bytes(),before)
            raise RuntimeError('synthetic ownership lost')
        self.connection.before_publish=fence
        with self.assertRaisesRegex(RuntimeError,'ownership lost'):self.connection.commit()
        self.assertEqual(self.database.read_bytes(),before)
        self.assertEqual(self.source_bytes(self.connection),[committed])
        self.assertFalse(list(self.root.glob('health.sqlite3.pending-*')))
        self.connection.before_publish=None
        later=self.insert_source('new-owner-verified');self.connection.commit()
        self.assertEqual(self.saved_source_bytes(),[committed,later])

    def test_initial_schema_publication_is_also_fenced(self):
        target=self.root/'new-day.sqlite3'
        with self.assertRaises(RuntimeError):
            store.connect(target,before_publish=mock.Mock(side_effect=RuntimeError('synthetic ownership lost')))
        self.assertFalse(target.exists())
        self.assertFalse(target.with_name(target.name+'.writer-lock').exists())

    def test_backup_copies_only_the_exact_committed_snapshot(self):
        committed = self.insert_source("committed")
        self.connection.commit()
        before = self.database.read_bytes()
        self.insert_source("uncommitted")
        destination = self.root / "backup.sqlite3"

        store.backup(self.database, destination)

        self.assertEqual(destination.read_bytes(), before)
        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual(self.saved_source_bytes(destination), [committed])

    def test_sqlite_connections_use_memory_and_reader_rejects_writes(self):
        self.assertEqual(self.connection.execute("PRAGMA database_list").fetchone()[2], "")
        with closing(store.read_only(self.database)) as reader:
            self.assertEqual(reader.execute("PRAGMA database_list").fetchone()[2], "")
            self.assertEqual(reader.execute("PRAGMA query_only").fetchone()[0], 1)
            with self.assertRaises(sqlite3.OperationalError):
                reader.execute("DELETE FROM sources")
        for suffix in ("-journal", "-wal", "-shm"):
            self.assertFalse(Path(str(self.database) + suffix).exists())


if __name__ == "__main__":
    unittest.main()
