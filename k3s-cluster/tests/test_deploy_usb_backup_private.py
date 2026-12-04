"""Synthetic controller privacy gates; no SSH, passwords or NAS access."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
if sys.platform.startswith("linux"):
    import deploy_usb_backup_private as deploy
else:
    deploy = None


@unittest.skipUnless(deploy is not None, "The private controller runs under Linux/WSL")
class ProtectedDeploymentTests(unittest.TestCase):
    def test_protection_failure_precedes_request_and_nas_read(self):
        with patch.object(deploy, "protect_controller", side_effect=RuntimeError("synthetic protection failure")), \
             patch.object(deploy, "read_request") as read, patch.object(deploy.transport, "ssh_python") as nas:
            with self.assertRaises(RuntimeError): deploy.main()
        read.assert_not_called(); nas.assert_not_called()

    def test_protected_installer_and_streaming_auth_wrapper_compile(self):
        compile(deploy.INSTALL, "synthetic installer", "exec")
        compile(deploy.AUTH_WRAPPER.replace("COMMAND_LITERAL", repr(["/bin/true"])), "synthetic authenticator", "exec")

    def test_private_values_only_enter_stdin_not_ssh_argv(self):
        payload = {"share_password": "synthetic-share-secret", "config": {"private_marker": "synthetic metadata"}}
        with patch.object(deploy.subprocess, "run", return_value=Mock(returncode=0, stdout='{"accepted":true}', stderr="")) as run:
            result = deploy.private_ssh("k3s-worker-01.home.arpa", payload, password="synthetic-os-secret")
        self.assertEqual(result["returncode"], 0)
        command = run.call_args.args[0]; incoming = run.call_args.kwargs["input"]
        self.assertTrue(incoming.startswith("synthetic-os-secret\n"))
        self.assertEqual(json.loads(incoming.split("\n", 1)[1]), payload)
        self.assertNotIn("synthetic-os-secret", repr(command))
        self.assertNotIn("synthetic-share-secret", repr(command))

    def test_inline_private_assignments_refuse_before_renderer_or_host(self):
        request = {"host": "k3s-cp-01.home.arpa", "share_password": "synthetic-share-secret"}
        config = {"drives": [{"source_paths": ["synthetic private filename"]}]}
        with patch.object(deploy, "protect_controller"), patch.object(deploy, "read_request", return_value=request), \
             patch.object(deploy.transport, "ssh_python", return_value=config), \
             patch.object(deploy.render_usb_backup, "render") as render, patch.object(deploy, "private_ssh") as host:
            with self.assertRaises(ValueError): deploy.main()
        render.assert_not_called(); host.assert_not_called()


if __name__ == "__main__": unittest.main()
