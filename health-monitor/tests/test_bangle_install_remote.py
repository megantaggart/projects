"""Synthetic workstation installer privacy and explicit-action checks only."""
import contextlib
import io
import json
import subprocess
import unittest
from unittest.mock import patch
from tools import install_bangle_remote


class InstallerWrapperTests(unittest.TestCase):
    def test_default_stages_only_plan_and_never_passes_personal_arguments(self):
        completed=subprocess.CompletedProcess([],0,stdout=b'{"status":"install_plan_prepared","details_saved_on_nas":true}',stderr=b'')
        for arguments in ([],['--plan']):
            with patch.object(install_bangle_remote.subprocess,'run',return_value=completed) as run,contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(install_bangle_remote.main(arguments),0)
            payload=json.loads(run.call_args.kwargs['input'])
            self.assertEqual(payload['mode'],'plan')
            self.assertEqual(set(payload),{'files','mode'})
            self.assertIn('devices/bangle2/healthmon.boot.js',payload['files'])

    def test_unknown_remote_response_or_raw_error_is_not_echoed(self):
        for raw in [b'raw-private-secret',b'{"status":"install_plan_prepared","details_saved_on_nas":true,"passkey":"synthetic-secret"}']:
            completed=subprocess.CompletedProcess([],1,stdout=raw,stderr=b'private remote stderr')
            output=io.StringIO()
            with patch.object(install_bangle_remote.subprocess,'run',return_value=completed),contextlib.redirect_stdout(output):
                self.assertEqual(install_bangle_remote.main([]),1)
            self.assertNotIn('secret',output.getvalue())

    def test_pairing_and_installation_cannot_be_requested_together(self):
        with patch.object(install_bangle_remote.subprocess,'run') as run,contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):install_bangle_remote.main(['--pair','--install'])
            run.assert_not_called()
