"""Workstation radar wrapper boundaries; no NAS, radio, serial or SSH access."""
import contextlib
import io
import json
import subprocess
import unittest
from unittest.mock import patch
from tools import check_radar_remote


class RadarRemoteTests(unittest.TestCase):
    def test_default_only_requests_preflight_and_filters_private_remote_failure(self):
        reply=subprocess.CompletedProcess([],1,stdout=b'private identifier in invalid response',stderr=b'private diagnostic')
        output=io.StringIO()
        with patch.object(check_radar_remote.subprocess,'run',return_value=reply) as run, contextlib.redirect_stdout(output):
            self.assertEqual(check_radar_remote.main([]),1)
        payload=json.loads(run.call_args.kwargs['input'])
        self.assertFalse(payload['capture'])
        self.assertIsNone(payload['seconds'])
        self.assertNotIn('private',output.getvalue())
        self.assertEqual(json.loads(output.getvalue())['status'],'radar_check_failed')

    def test_unexpected_response_fields_are_never_echoed(self):
        reply=subprocess.CompletedProcess([],0,stdout=json.dumps({'status':'preflight_ready','secret':'synthetic-private'}).encode(),stderr=b'')
        output=io.StringIO()
        with patch.object(check_radar_remote.subprocess,'run',return_value=reply),contextlib.redirect_stdout(output):
            self.assertEqual(check_radar_remote.main([]),1)
        self.assertNotIn('synthetic-private',output.getvalue())

    def test_invalid_duration_cannot_start_remote_execution(self):
        for args in [['--seconds','30'],['--capture','--seconds','nan'],['--capture','--seconds','0']]:
            with patch.object(check_radar_remote.subprocess,'run') as run,contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):check_radar_remote.main(args)
                run.assert_not_called()
