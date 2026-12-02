"""A first watch acceptance capture must be able to span its ten-minute period."""
import contextlib
import io
import json
import subprocess
import unittest
from unittest.mock import AsyncMock, patch
from healthdb import bangle_capture
from tools import check_bangle


class WatchDurationTests(unittest.TestCase):
    def test_twelve_minute_capture_is_accepted_by_host_cli(self):
        with patch.object(bangle_capture,'capture',new=AsyncMock(return_value={'status':'idle_identified'})) as capture, contextlib.redirect_stdout(io.StringIO()):
            bangle_capture.main(['--capture','--capture-seconds','720'])
        self.assertEqual(capture.call_args.args,(15,720))

    def test_twelve_minute_workstation_capture_has_sufficient_remote_deadline(self):
        result=subprocess.CompletedProcess([],0,stdout=b'{"status":"idle_identified","details_saved_on_nas":true}',stderr=b'')
        with patch.object(check_bangle.subprocess,'run',return_value=result) as run, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(check_bangle.main(['--capture','--capture-seconds','720','--reconnects','1']),0)
        payload=json.loads(run.call_args.kwargs['input'])
        self.assertIn('720',payload['arguments'])
        self.assertGreater(payload['timeout'],2*(720+15+20))
        self.assertGreater(run.call_args.kwargs['timeout'],payload['timeout'])

    def test_out_of_bounds_capture_cannot_start_ssh_or_host_capture(self):
        for entry in (check_bangle,bangle_capture):
            for value in ('0','1201','nan'):
                with patch.object(check_bangle.subprocess,'run') as remote, patch.object(bangle_capture,'capture',new=AsyncMock()) as capture, contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit):entry.main(['--capture','--capture-seconds',value])
                    remote.assert_not_called();capture.assert_not_called()
