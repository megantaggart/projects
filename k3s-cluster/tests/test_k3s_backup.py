"""Synthetic checks for guarded cluster backup; no real cluster or credentials."""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch


BACKUP = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/backup_k3s.py"))
MODULE = BACKUP["main"].__globals__


class DestinationTests(unittest.TestCase):
    def test_rejects_escape_and_invalid_node(self):
        for relative in ("", "/absolute", "../outside", "safe/../outside", "a//b", "a\\b"):
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                BACKUP["destination_parts"](relative, "synthetic-node")
        for node in ("../node", "node/child", "UPPER", ""):
            with self.subTest(node=node), self.assertRaises(ValueError):
                BACKUP["destination_parts"]("synthetic", node)


@unittest.skipUnless(os.name == "posix", "Linux descriptor semantics")
class NasBackupTests(unittest.TestCase):
    def test_actual_local_filesystem_rejected_before_creating_directories(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(RuntimeError):
                BACKUP["open_destination"](folder, ("must-not-exist",))
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_directory_descriptor_cannot_fall_back_to_replacement_path(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "synthetic-nas"
            root.mkdir()
            with patch.dict(MODULE, require_network_fd=lambda fd: None):
                fd = BACKUP["open_destination"](str(root), ())
                try:
                    original = root.with_name("detached-synthetic-nas")
                    root.rename(original)
                    root.mkdir()
                    BACKUP["atomic_write"](fd, "synthetic", [b"synthetic bytes"])
                    self.assertEqual(list(root.iterdir()), [])
                    self.assertEqual((original / "synthetic").read_bytes(), b"synthetic bytes")
                finally:
                    os.close(fd)

    def test_incomplete_copy_is_not_published(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(MODULE, require_network_fd=lambda fd: None):
                fd = BACKUP["open_destination"](folder, ())
                try:
                    def failed_stream():
                        yield b"synthetic first chunk"
                        raise RuntimeError("synthetic interrupted copy")
                    with self.assertRaises(RuntimeError):
                        BACKUP["atomic_write"](fd, "snapshot", failed_stream())
                    self.assertEqual(list(Path(folder).iterdir()), [])
                finally:
                    os.close(fd)

    def exercise_main(self, rotate_token=False):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            nas, snapshots = base / "nas", base / "local-snapshots"
            nas.mkdir()
            snapshots.mkdir()
            token = base / "server-token"
            token.write_bytes(b"synthetic-token-before\n")
            settings = {"nas_root": str(nas), "relative_destination": "backups",
                        "node": "synthetic-node", "snapshot_directory": str(snapshots),
                        "token_file": str(token), "k3s_binary": "/synthetic/k3s"}
            calls = []
            def run(command, **kwargs):
                calls.append(command)
                self.assertIn("--etcd-s3=false", command)
                if command[2] == "save":
                    prefix = command[command.index("--name") + 1]
                    (snapshots / (prefix + "-synthetic-node-123.zip")).write_bytes(b"synthetic snapshot")
                    if rotate_token:
                        token.write_bytes(b"synthetic-token-after\n")
                else:
                    self.assertEqual(command[2], "delete")
                    self.assertEqual(command[4], "--etcd-snapshot-dir")
                    (snapshots / command[-1]).unlink()
                return subprocess.CompletedProcess(command, 0, b"synthetic operation", b"")
            output = io.StringIO()
            with patch.dict(MODULE, require_network_fd=lambda fd: None), \
                 patch("os.geteuid", return_value=0), \
                 patch("subprocess.run", side_effect=run), \
                 patch("sys.stdin", io.StringIO(json.dumps(settings))), \
                 contextlib.redirect_stdout(output):
                code = BACKUP["main"]()
            self.assertNotIn("synthetic-token", output.getvalue())
            completed = list(nas.rglob("manifest.json"))
            if rotate_token:
                self.assertEqual(code, 1)
                self.assertEqual(completed, [])
                self.assertEqual(list(nas.rglob("server-token")), [])
                self.assertEqual(len(calls), 1)
            else:
                self.assertEqual(code, 0)
                self.assertEqual(len(completed), 1)
                manifest = json.loads(completed[0].read_text())
                copied = completed[0].parent / manifest["snapshot"]["name"]
                self.assertEqual(copied.read_bytes(), b"synthetic snapshot")
                self.assertEqual(manifest["snapshot"]["sha256"], hashlib.sha256(copied.read_bytes()).hexdigest())
                self.assertEqual((copied.parent / "server-token").read_bytes(), b"synthetic-token-before\n")
                self.assertEqual(list(snapshots.iterdir()), [])
                self.assertEqual(len(calls), 2)

    def test_completed_backup_preserves_bytes_hashes_token_and_cleans_only_fresh_snapshot(self):
        self.exercise_main()

    def test_token_rotation_during_snapshot_prevents_completion_and_token_publication(self):
        self.exercise_main(rotate_token=True)


if __name__ == "__main__":
    unittest.main()
