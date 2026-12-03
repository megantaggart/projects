"""Synthetic wall-state and HTTP safety tests, no live monitoring or medical data."""
import copy
import importlib.util
import json
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

spec = importlib.util.spec_from_file_location('alarm_wall', Path(__file__).parents[1] / 'alarm-wall/server.py')
wall = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wall)


def synthetic():
    series = {'metric': {'node': 'synthetic-worker', 'source': 'vpn'}, 'value': [1000, '1']}
    return {'fresh': {'result': [copy.deepcopy(series)]}, 'healthy': {'result': [copy.deepcopy(series)]},
            'targets': {'activeTargets': [{'health': 'up', 'lastScrape': '1970-01-01T00:16:40Z'}]},
            'alerts': {'alerts': []}}


class AlarmWallTests(unittest.TestCase):
    def test_green_requires_fresh_sources_and_scrapes(self):
        self.assertEqual(wall.summary(synthetic(), 1001)['state'], 'healthy')
        stale = synthetic(); stale['fresh']['result'][0]['value'][1] = '0'
        self.assertEqual(wall.summary(stale, 1001)['state'], 'unknown')
        self.assertEqual(wall.summary(synthetic(), 1100)['state'], 'unknown')
        missing = synthetic(); missing['fresh']['result'] = []
        self.assertEqual(wall.summary(missing, 1001)['state'], 'unknown')

    def test_fresh_failure_is_warning_before_rule_has_evaluated(self):
        data = synthetic(); data['healthy']['result'][0]['value'][1] = '0'
        result = wall.summary(data, 1001)
        self.assertEqual(result['state'], 'warning')
        self.assertEqual(result['counts']['warning'], 1)

    def test_critical_rule_is_red_and_annotations_never_exported(self):
        data = synthetic(); data['alerts']['alerts'] = [{'labels': {'alertname': 'HomelabVPNGuardMissing', 'severity': 'critical', 'node': 'synthetic-worker'}, 'state': 'firing', 'annotations': {'summary': 'SYNTHETIC-PRIVATE-PAYLOAD'}, 'activeAt': '1970-01-01T00:16:00Z'}]
        result = wall.summary(data, 1001)
        self.assertEqual(result['state'], 'critical')
        self.assertEqual(result['counts']['critical'], 1)
        self.assertNotIn('SYNTHETIC-PRIVATE-PAYLOAD', json.dumps(result))

    def test_pending_alert_is_visible_without_claiming_critical_firing(self):
        data = synthetic(); data['alerts']['alerts'] = [{'labels': {'alertname': 'HomelabVPNGuardMissing', 'severity': 'critical'}, 'state': 'pending'}]
        result = wall.summary(data, 1001)
        self.assertEqual(result['state'], 'warning')
        self.assertEqual(result['pending'], 1)

    def test_external_upstreams_and_credentials_are_rejected(self):
        for value in ['http://example.com', 'https://prometheus:9090', 'http://user:secret@prometheus:9090', 'http://prometheus:9090/other', 'http://prometheus:9090/?query=anything']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                wall.checked_base(value)

    def test_arbitrary_proxy_routes_and_writes_are_rejected(self):
        server = wall.ThreadingHTTPServer(('127.0.0.1', 0), wall.handler(SimpleNamespace(get=lambda: wall.summary(synthetic(), 1001))))
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        base = 'http://127.0.0.1:' + str(server.server_address[1])
        try:
            with self.assertRaises(HTTPError) as error:
                urlopen(base + '/api/status?url=http://example.com')
            self.assertEqual(error.exception.code, 404)
            with self.assertRaises(HTTPError) as error:
                urlopen(Request(base + '/api/status', data=b'{}', method='POST'))
            self.assertEqual(error.exception.code, 405)
            with urlopen(base + '/api/status') as response:
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                self.assertEqual(json.load(response)['state'], 'healthy')
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)


if __name__ == '__main__':
    unittest.main()
