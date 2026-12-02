"""Synthetic safety checks; never execute K3s, systemd-run, or host changes."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import restore_check_k3s as restore
sys.path.pop(0)


class IsolatedPlanTests(unittest.TestCase):
    def setUp(self):
        self.base = Path("/var/lib/rancher/k3s-restore-check-" + "a" * 32)

    def test_live_paths_and_snapshot_escape_are_rejected(self):
        for base in (Path("/var/lib/rancher/k3s"), Path("/var/lib/rancher/k3s-restore-check-invalid"),
                     Path("/tmp") / self.base.name):
            with self.subTest(base=base), self.assertRaises(ValueError):
                restore.configuration(base, "synthetic-snapshot.zip")
        for name in ("../snapshot", "/snapshot", "a\\b", ""):
            with self.subTest(name=name), self.assertRaises(ValueError):
                restore.configuration(self.base, name)

    def test_all_mutable_configuration_is_inside_clone_and_no_join_or_cloud(self):
        config = restore.configuration(self.base, "synthetic-snapshot.zip")
        for key in ("data-dir", "token-file", "write-kubeconfig", "cluster-reset-restore-path"):
            self.assertTrue(Path(config[key]).is_relative_to(self.base))
        self.assertTrue(config["disable-agent"])
        self.assertTrue(config["cluster-reset"])
        self.assertFalse(config["etcd-s3"])
        self.assertNotIn("server", config)
        self.assertNotIn("datastore-endpoint", config)

    def test_sandbox_command_has_private_network_and_only_clone_writable(self):
        command = restore.unit_command(self.base, "/synthetic/k3s")
        self.assertIn("--property=PrivateNetwork=yes", command)
        self.assertIn("--property=ProtectSystem=strict", command)
        self.assertEqual([value for value in command if value.startswith("--property=ReadWritePaths=")],
                         ["--property=ReadWritePaths=" + str(self.base) + " /etc/rancher/node"])
        self.assertIn("--property=BindPaths=" + str(self.base / "node") + ":/etc/rancher/node", command)
        inaccessible = next(v for v in command if v.startswith("--property=InaccessiblePaths="))
        for live in ("/etc/rancher/k3s", "/var/lib/rancher/k3s", "/run/k3s"):
            self.assertIn(live, inaccessible)
        self.assertIn("--pipe", command)
        compile(restore.WORKER, "synthetic-worker", "exec")

    def test_node_password_path_must_be_actual_clone_inode_not_another_directory(self):
        namespace = {"__name__": "synthetic_worker_test"}
        exec(compile(restore.WORKER, "synthetic-worker", "exec"), namespace)
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "synthetic-clone"
            node, wrong = base / "node", Path(folder) / "synthetic-live-node"
            node.mkdir(parents=True)
            wrong.mkdir()
            for directory in (node, wrong):
                (directory / ".restore-check-owned").write_text(base.name)
            namespace["verify_node_bind"](base, node)
            with self.assertRaises(RuntimeError):
                namespace["verify_node_bind"](base, wrong)
            (node / ".restore-check-owned").write_text("incorrect-marker")
            with self.assertRaises(RuntimeError):
                namespace["verify_node_bind"](base, node)

    def test_self_extracting_launcher_gets_clone_data_dir_before_yaml_is_read(self):
        namespace = {"__name__": "synthetic_worker_test"}
        exec(compile(restore.WORKER, "synthetic-worker", "exec"), namespace)
        with patch.dict(os.environ, {"K3S_DATA_DIR": "/synthetic-live", "K3S_URL": "synthetic-live"}):
            argv, environment = namespace["invocation"](self.base, "/synthetic/k3s")
        self.assertEqual(argv[argv.index("--data-dir") + 1], str(self.base / "data"))
        self.assertEqual(environment["K3S_DATA_DIR"], str(self.base / "data"))
        self.assertEqual(argv[argv.index("--config") + 1], str(self.base / "test-config.json"))
        self.assertNotIn("K3S_URL", environment)

    def test_success_requires_clean_exit_reset_message_and_restored_artifacts(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            for relative in ("data/server/db/reset-flag", "data/server/db/etcd/member/snap/db",
                             "data/server/tls/server-ca.crt", "data/server/tls/server-ca.key"):
                path = base / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"synthetic artifact")
            completed = subprocess.CompletedProcess([], 0, restore.RESET_MESSAGE, b"")
            self.assertTrue(restore.restore_evidence(base, completed))
            self.assertFalse(restore.restore_evidence(base, subprocess.CompletedProcess([], 1, restore.RESET_MESSAGE, b"")))
            self.assertFalse(restore.restore_evidence(base, subprocess.CompletedProcess([], 0, b"", b"")))
            (base / "data/server/tls/server-ca.key").unlink()
            self.assertFalse(restore.restore_evidence(base, completed))


@unittest.skipUnless(os.name == "posix", "Linux NAS descriptor checks")
class BackupInputTests(unittest.TestCase):
    def test_same_verified_token_is_staged_for_configured_and_early_bootstrap_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, clone = root / "nas", root / "clone"
            source.mkdir()
            clone.mkdir(mode=0o700)
            token = b"synthetic-restore-token\n"
            (source / "server-token").write_bytes(token)
            expected = {"bytes": len(token), "sha256": hashlib.sha256(token).hexdigest()}
            fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with patch.object(restore, "require_network_fd", lambda fd: None):
                    restore.stage_server_tokens(fd, expected, clone)
                for target in (clone / "server-token", clone / "data/server/token"):
                    self.assertEqual(target.read_bytes(), token)
                    self.assertEqual(target.stat().st_mode & 0o777, 0o600)
                for directory in (clone / "data", clone / "data/server"):
                    self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            finally:
                os.close(fd)

    def test_local_backup_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(RuntimeError):
                restore.open_backup(folder, "synthetic")

    def test_corrupted_artifact_checksum_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "snapshot").write_bytes(b"synthetic changed bytes")
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with patch.object(restore, "require_network_fd", lambda fd: None):
                    with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                        restore.verified_copy(fd, "snapshot", {
                            "bytes": len(b"synthetic changed bytes"),
                            "sha256": hashlib.sha256(b"synthetic original bytes").hexdigest()}, root / "copy")
            finally:
                os.close(fd)


if __name__ == "__main__":
    unittest.main()
