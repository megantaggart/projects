"""Process-local dumpability checks; never generate an actual core dump."""

import json
import subprocess
import sys
import unittest
from unittest import mock

from healthdb import dashboard, runtime_guard


class RuntimeGuardTests(unittest.TestCase):
    def mocked_guard(self, outcomes):
        library = mock.Mock()
        library.prctl.side_effect = outcomes
        limits = mock.Mock()
        limits.RLIMIT_CORE = 4
        return library, limits

    def test_linux_sets_limit_and_verifies_kernel_dumpability(self):
        library, limits = self.mocked_guard([0, 0])
        with mock.patch.object(sys, "platform", "linux"), mock.patch.dict(sys.modules, {"resource": limits}), mock.patch.object(runtime_guard.ctypes, "CDLL", return_value=library):
            self.assertTrue(runtime_guard.protect_process())
        limits.setrlimit.assert_called_once_with(4, (0, 0))
        self.assertEqual(library.prctl.call_args_list, [mock.call(4, 0, 0, 0, 0), mock.call(3, 0, 0, 0, 0)])

    def test_prctl_set_or_verification_failure_is_fatal(self):
        for outcomes in ([-1], [0, 1], [0, -1]):
            with self.subTest(outcomes=outcomes):
                library, limits = self.mocked_guard(outcomes)
                with mock.patch.object(sys, "platform", "linux"), mock.patch.dict(sys.modules, {"resource": limits}), mock.patch.object(runtime_guard.ctypes, "CDLL", return_value=library):
                    with self.assertRaises(RuntimeError):
                        runtime_guard.protect_process()

    def test_unavailable_prctl_fails_closed(self):
        _, limits = self.mocked_guard([])
        with mock.patch.object(sys, "platform", "linux"), mock.patch.dict(sys.modules, {"resource": limits}), mock.patch.object(runtime_guard.ctypes, "CDLL", side_effect=OSError("synthetic unavailable")):
            with self.assertRaises(RuntimeError):
                runtime_guard.protect_process()

    def test_windows_does_not_call_linux_prctl(self):
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(runtime_guard.ctypes, "CDLL") as library:
            self.assertFalse(runtime_guard.protect_process())
        library.assert_not_called()

    def test_direct_dashboard_does_not_listen_when_guard_fails(self):
        with mock.patch.object(runtime_guard, "protect_process", side_effect=RuntimeError("synthetic denied")), mock.patch.object(dashboard, "ThreadingHTTPServer") as server:
            with self.assertRaises(RuntimeError):
                dashboard.main()
        server.assert_not_called()

    @unittest.skipUnless(sys.platform.startswith("linux"), "Actual Linux kernel check")
    def test_actual_kernel_subprocess_reports_non_dumpable(self):
        script = "from healthdb.runtime_guard import protect_process; import ctypes,json,resource; assert protect_process(); libc=ctypes.CDLL(None); print(json.dumps({'dumpable':libc.prctl(3,0,0,0,0),'core_limit':resource.getrlimit(resource.RLIMIT_CORE)}))"
        result = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), {"dumpable": 0, "core_limit": [0, 0]})


if __name__ == "__main__":
    unittest.main()
