"""Prevent accidental reactivation of the superseded Docker endpoint."""

import contextlib
import importlib.util
import io
from pathlib import Path
import unittest
from unittest import mock

source = Path(__file__).resolve().parents[1] / "tools" / "deploy_dashboard.py"
spec = importlib.util.spec_from_file_location("legacy_dashboard_deploy", source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class LegacyRollbackGuardTests(unittest.TestCase):
    def test_default_invocation_cannot_start_ssh_or_docker(self):
        with mock.patch.object(module.subprocess, "Popen") as transport, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                module.main([])
        self.assertEqual(error.exception.code, 2)
        transport.assert_not_called()


if __name__ == "__main__":
    unittest.main()
