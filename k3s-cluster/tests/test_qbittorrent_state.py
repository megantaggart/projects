"""Synthetic downloader snapshots; no app credentials, queues or NAS access."""
import importlib.util
from pathlib import Path
import sqlite3
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import qbittorrent_state as module


class DownloaderState(unittest.TestCase):
    def roots(self, directory):
        roots = {name: Path(directory) / name for name in ("config", "state")}
        for path in roots.values():
            path.mkdir()
        return roots

    def test_preserves_torrent_and_resume_pair_but_skips_logs_and_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            roots = self.roots(directory)
            (roots["config"] / "synthetic.torrent").write_bytes(b"metadata")
            (roots["config"] / "synthetic.fastresume").write_bytes(b"resume")
            (roots["state"] / "history.json").write_text("[]")
            for excluded in ("logs", "__pycache__"):
                (roots["config"] / excluded).mkdir()
                (roots["config"] / excluded / "skip").write_text("omit")
            entries = module.snapshot_entries(roots)
            self.assertEqual({item[0] for item in entries},
                             {"config/synthetic.torrent", "config/synthetic.fastresume", "state/history.json"})

    def test_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            roots = self.roots(directory)
            target = Path(directory) / "outside"
            target.write_text("private")
            try:
                (roots["config"] / "escape").symlink_to(target)
            except OSError:
                self.skipTest("Host cannot create test symlinks")
            with self.assertRaises(ValueError):
                module.snapshot_entries(roots)

    def test_process_ipc_socket_is_omitted_from_restore_state(self):
        with tempfile.TemporaryDirectory() as directory:
            roots = self.roots(directory)
            server = socket.socket(socket.AF_UNIX)
            try:
                server.bind(str(roots["config"] / "ipc-socket"))
                (roots["config"] / "settings.conf").write_text("synthetic")
                entries = module.snapshot_entries(roots)
                self.assertEqual([item[0] for item in entries], ["config/settings.conf"])
            finally:
                server.close()

    def test_sqlite_resume_snapshot_includes_committed_wal_without_sidecars(self):
        with tempfile.TemporaryDirectory() as directory:
            roots = self.roots(directory)
            connection = sqlite3.connect(roots["config"] / "torrents.db")
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("CREATE TABLE example (value TEXT)")
            connection.execute("INSERT INTO example VALUES ('synthetic')")
            connection.commit()
            try:
                entries = module.snapshot_entries(roots)
                self.assertEqual([item[0] for item in entries], ["config/torrents.db"])
                check = sqlite3.connect(":memory:")
                check.deserialize(entries[0][1])
                self.assertEqual(check.execute("SELECT value FROM example").fetchone(), ("synthetic",))
                check.close()
            finally:
                connection.close()

    def test_concurrent_state_file_addition_is_retried(self):
        with tempfile.TemporaryDirectory() as directory:
            roots = self.roots(directory)
            (roots["config"] / "initial").write_text("initial")
            original = module.stable_bytes
            def copy(path):
                if not (roots["state"] / "new").exists():
                    (roots["state"] / "new").write_text("new")
                return original(path)
            with patch.object(module, "stable_bytes", side_effect=copy), patch.object(module.time, "sleep"):
                entries = module.snapshot_entries(roots)
            self.assertEqual(len(entries), 2)

    def test_repeated_changes_fail_instead_of_publishing_partial_set(self):
        with tempfile.TemporaryDirectory() as directory:
            roots = self.roots(directory)
            path = roots["config"] / "changing"
            path.write_text("initial")
            original = module.stable_bytes
            def copy(source):
                data = original(source)
                path.write_bytes(data + b"x")
                return data
            with patch.object(module, "stable_bytes", side_effect=copy), patch.object(module.time, "sleep"):
                with self.assertRaises(RuntimeError):
                    module.snapshot_entries(roots)

    def test_snapshot_refuses_stopped_former_owner_before_nas_write(self):
        settings = {"state_roots": {"config": "/synthetic/config", "state": "/synthetic/state"},
                    "owner_generation": "source-1", "source_containers": ["qbit", "maintenance"]}
        with patch.object(module, "require_local_directory", side_effect=lambda value: Path(value)), \
             patch.object(module, "owner_running", return_value=False), \
             patch.object(module, "NASStore") as store:
            with self.assertRaises(RuntimeError):
                module.snapshot(settings)
            store.assert_not_called()

    def test_owner_generation_prevents_untrusted_latest_pointer_names(self):
        settings = {"state_roots": {"config": "/a", "state": "/b"},
                    "owner_generation": "../../replace", "source_containers": ["qbit", "maintenance"]}
        with self.assertRaises(ValueError):
            module.validate(settings)

    def test_cri_requires_exact_core_roles_in_one_running_sandbox(self):
        settings = {"backend": "cri", "namespace": "homelab-downloads"}
        rows = [{"metadata": {"name": role}, "labels": {"io.kubernetes.pod.namespace": "homelab-downloads"},
                 "state": "CONTAINER_RUNNING", "podSandboxId": "one"} for role in ("qbittorrent", "maintenance")]
        import json
        with patch.object(module.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps({"containers": rows}))):
            self.assertTrue(module.owner_running(settings))
        rows[1]["podSandboxId"] = "other"
        with patch.object(module.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps({"containers": rows}))):
            self.assertFalse(module.owner_running(settings))
        rows[1]["podSandboxId"] = "one"
        rows.append(dict(rows[0]))
        with patch.object(module.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps({"containers": rows}))):
            self.assertFalse(module.owner_running(settings))

    def test_final_snapshot_requires_pid_zero_and_restart_off_for_all_five(self):
        ids = [str(index) * 64 for index in range(1, 6)]
        output = "\n".join(value + " false 0 no" for value in ids)
        with patch.object(module.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=output)):
            self.assertTrue(module.source_stopped(ids))
        with patch.object(module.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=output.replace("false 0 no", "false 0 always", 1))):
            self.assertFalse(module.source_stopped(ids))
        with patch.object(module.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=output.replace("false 0 no", "true 17 no", 1))):
            self.assertFalse(module.source_stopped(ids))


if __name__ == "__main__":
    unittest.main()
