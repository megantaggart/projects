"""Synthetic workstation installer privacy and explicit-action checks only."""
import contextlib
import io
import json
import subprocess
import unittest
from unittest.mock import patch
from tools import install_bangle_remote
from tools import bangle_remote, install_bangle


class InstallerWrapperTests(unittest.TestCase):
    def test_install_deadlines_preserve_inner_byte_verification_budget(self):
        namespace={}
        exec(bangle_remote.FUNCTIONS,namespace)
        for mode in ('plan','pair','audit','install'):
            with patch.object(install_bangle_remote,'run_remote',return_value=0) as run:
                self.assertEqual(install_bangle_remote.main(['--'+mode]),0)
            payload,_,_,transport=run.call_args.args
            arguments,process=namespace['installer_arguments'](payload)
            self.assertEqual(arguments,[] if mode=='plan' else ['--'+mode])
            if mode=='install':
                self.assertEqual(install_bangle.INSTALL_TIMEOUT_SECONDS,600)
                self.assertLess(install_bangle.INSTALL_TIMEOUT_SECONDS,process)
                self.assertLess(process,payload['timeout'])
                self.assertLess(payload['timeout']+45,transport)
            else:
                self.assertEqual(process,210)
                self.assertNotIn('timeout',payload)
                self.assertEqual(transport,270)

    def test_profile_configuration_is_explicit_and_never_applies_to_pair_or_audit(self):
        for arguments in (['--plan', '--profile-variant'], ['--install', '--profile-variant']):
            with patch.object(install_bangle_remote, 'run_remote', return_value=0) as run:
                self.assertEqual(install_bangle_remote.main(arguments), 0)
            self.assertIs(run.call_args.args[0]['profile_variant'], True)
        for mode in ('--pair', '--audit'):
            with patch.object(install_bangle_remote, 'run_remote') as run, contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    install_bangle_remote.main([mode, '--profile-variant'])
                run.assert_not_called()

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
