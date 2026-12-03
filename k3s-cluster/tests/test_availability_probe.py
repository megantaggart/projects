"""Synthetic Kubernetes and operational frontend metadata, never real records."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, MagicMock, patch
from urllib.error import HTTPError
import io

spec = importlib.util.spec_from_file_location('availability_probe', Path(__file__).parents[1] / 'tools/availability_probe.py')
probe = importlib.util.module_from_spec(spec); spec.loader.exec_module(probe)


def nodes():
    return {'items': [{'metadata': {'name': name}, 'status': {'conditions': [
        {'type': 'Ready', 'status': 'True'}, {'type': 'EtcdIsVoter', 'status': 'True'}]}}
        for name in ['synthetic-a', 'synthetic-b', 'synthetic-c']]}


def settings():
    return {'kubeconfig': '/etc/rancher/k3s/k3s.yaml', 'expected_nodes': ['synthetic-a', 'synthetic-b', 'synthetic-c'],
            'expected_voters': ['synthetic-a', 'synthetic-b', 'synthetic-c'],
            'frontends': {'frontend_health': {'kind': 'health', 'url': 'http://synthetic.home.arpa:8074/healthz'},
                          'frontend_alarms': {'kind': 'alarms', 'url': 'http://synthetic.home.arpa:19091/api/status'}}}


class AvailabilityProbeTests(unittest.TestCase):
    def test_missing_node_or_voter_is_not_healthy(self):
        self.assertEqual(probe.classify_nodes(nodes(), settings()['expected_nodes'], settings()['expected_voters']), (True, True))
        data = nodes(); data['items'][1]['status']['conditions'][0]['status'] = 'Unknown'
        self.assertEqual(probe.classify_nodes(data, settings()['expected_nodes'], settings()['expected_voters']), (False, False))
        data = nodes(); data['items'].pop()
        self.assertEqual(probe.classify_nodes(data, settings()['expected_nodes'], settings()['expected_voters']), (False, False))

    def test_serializable_only_read_is_not_quorum_confirmation(self):
        def run(command, **_kwargs):
            return SimpleNamespace(returncode=0, stdout='ok' if '/readyz' in command else json.dumps(nodes()))
        def fetch(url, **_kwargs):
            if ':2381/' in url:
                return b'[+]serializable_read ok\nok\n'
            return json.dumps({'status': 'ok', 'storage': 'NAS'}).encode()
        result = probe.probe(settings(), run=run, fetch=fetch, now=lambda: 1000)
        self.assertTrue(result['cluster_api']['healthy'])
        self.assertFalse(result['cluster_quorum']['healthy'])

    def test_operational_health_response_only(self):
        self.assertTrue(probe.frontend_healthy('health', {'status': 'ok', 'storage': 'NAS'}, 1000))
        self.assertFalse(probe.frontend_healthy('health', {'status': 'ok', 'storage': 'NAS', 'synthetic_record': 'must not accept'}, 1000))

    def test_warning_wall_is_available_but_stale_or_upstream_missing_is_not(self):
        wall = {'generated_at': 1000, 'state': 'warning', 'targets': {'total': 7}}
        self.assertTrue(probe.frontend_healthy('alarms', wall, 1001))
        self.assertFalse(probe.frontend_healthy('alarms', wall, 1040))
        wall['targets']['total'] = 0
        self.assertFalse(probe.frontend_healthy('alarms', wall, 1001))

    def test_clinical_paths_external_urls_and_credentials_are_rejected(self):
        for url in ['http://synthetic.home.arpa/api/data', 'https://example.com/healthz',
                    'http://user:password@synthetic.home.arpa/healthz', 'http://synthetic.home.arpa/healthz?url=anything']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                probe.checked_endpoint('health', url)

    def test_failure_output_is_boolean_only_and_never_contains_response(self):
        def run(*_args, **_kwargs):
            raise OSError('SYNTHETIC-PRIVATE-ERROR')
        def fetch(*_args, **_kwargs):
            raise ValueError('SYNTHETIC-PRIVATE-RESPONSE')
        output = probe.probe(settings(), run=run, fetch=fetch, now=lambda: 1000)
        self.assertTrue(all(v == {'timestamp': 1000, 'healthy': False} for v in output.values()))
        self.assertNotIn('SYNTHETIC', json.dumps(output))

    def test_audiobookshelf_requires_exact_true_ping_schema(self):
        self.assertTrue(probe.frontend_healthy('audiobookshelf',{'success':True},1000))
        for document in [{'success':1},{'success':False},{'success':True,'library':'unexpected'},[],{'status':'ok'}]:
            self.assertFalse(probe.frontend_healthy('audiobookshelf',document,1000))
        probe.checked_endpoint('audiobookshelf','http://synthetic.home.arpa:13378/ping')
        with self.assertRaises(ValueError):probe.checked_endpoint('audiobookshelf','http://synthetic.home.arpa/api/libraries')

    def test_downloader_auth_check_never_reads_success_or_error_body(self):
        class NoBody(io.BytesIO):
            def read(self,*args):raise AssertionError('Response body must never be consumed')
        url='http://synthetic.home.arpa:8080/api/v2/app/version'
        for status in [401,403,301,500]:
            body=NoBody(b'synthetic-sensitive-response')
            opener=Mock();opener.open.side_effect=HTTPError(url,status,'synthetic',{},body)
            with patch.object(probe,'build_opener',return_value=opener):
                self.assertEqual(probe.unauthenticated_status(url),status)
            self.assertTrue(body.closed)
            request=opener.open.call_args.args[0]
            self.assertFalse(any(name.lower() in {'authorization','cookie'} for name in request.headers))
        response=MagicMock();response.status=200;response.__enter__.return_value=response
        opener=Mock();opener.open.return_value=response
        with patch.object(probe,'build_opener',return_value=opener):self.assertEqual(probe.unauthenticated_status(url),200)
        response.read.assert_not_called()

    def test_downloader_availability_and_authentication_are_separate_without_body_fetch(self):
        config=settings();config['frontends']={'frontend_qbittorrent':{'kind':'qbittorrent','url':'http://synthetic.home.arpa:8080/api/v2/app/version'}}
        config['frontends']['qbittorrent_authentication']={'kind':'qbittorrent_authentication','url':'http://synthetic.home.arpa:8080/api/v2/app/version'}
        def run(*_args,**_kwargs):raise OSError('synthetic')
        def no_body(url,**_kwargs):
            self.assertIn(':2381/',url)
            raise OSError('synthetic')
        for status in [200,401,403,302,404,500]:
            result=probe.probe(config,run=run,fetch=no_body,now=lambda:1000,
                               status_fetch=lambda _url:status,root_status_fetch=lambda _url:200)
            self.assertEqual(result['frontend_qbittorrent']['healthy'],status in {200,401,403})
            self.assertEqual(result['qbittorrent_authentication']['healthy'],status in {401,403})

    def test_fixed_source_kind_and_no_redirect_or_arbitrary_downloader_path(self):
        config=settings();config['frontends']['frontend_health']['kind']='qbittorrent'
        with self.assertRaises(ValueError):probe.validate(config)
        for url in ['http://synthetic.home.arpa/api/v2/torrents/info','http://synthetic.home.arpa/api/v2/app/version?token=synthetic','http://user:pass@synthetic.home.arpa/api/v2/app/version']:
            with self.assertRaises(ValueError):probe.unauthenticated_status(url)
        request=SimpleNamespace(full_url='http://synthetic.home.arpa/api/v2/app/version')
        with self.assertRaises(HTTPError):probe.NoRedirect().redirect_request(request,None,302,'redirect',{},'http://synthetic.home.arpa/other')

    def test_downloader_checks_share_one_observation_including_network_failure(self):
        url = 'http://synthetic.home.arpa:8080/api/v2/app/version'
        config = settings()
        config['frontends'] = {
            'frontend_qbittorrent': {'kind': 'qbittorrent', 'url': url},
            'qbittorrent_authentication': {'kind': 'qbittorrent_authentication', 'url': url},
        }
        for outcome in (401, OSError('synthetic timeout')):
            status = Mock(side_effect=[outcome, OSError('must not make a second request')])
            root = Mock(side_effect=[200, OSError('must not make a second root request')])
            result = probe.probe(config, run=Mock(side_effect=OSError('synthetic')),
                                 fetch=Mock(side_effect=OSError('synthetic')),
                                 now=lambda: 1000, status_fetch=status, root_status_fetch=root)
            status.assert_called_once_with(url)
            root.assert_called_once_with(url)
            expected = outcome == 401
            self.assertEqual(result['frontend_qbittorrent']['healthy'], expected)
            self.assertEqual(result['qbittorrent_authentication']['healthy'], expected)

    def test_host_rejection_is_not_healthy_just_because_api_requires_auth(self):
        url = 'http://synthetic.home.arpa:8080/api/v2/app/version'
        config = settings()
        config['frontends'] = {
            'frontend_qbittorrent': {'kind': 'qbittorrent', 'url': url},
            'qbittorrent_authentication': {'kind': 'qbittorrent_authentication', 'url': url},
        }
        for root_outcome in (401, 403, 302, 500, OSError('synthetic timeout')):
            result = probe.probe(config, run=Mock(side_effect=OSError('synthetic')),
                fetch=Mock(side_effect=OSError('synthetic')), now=lambda:1000,
                status_fetch=Mock(return_value=401),root_status_fetch=Mock(side_effect=[root_outcome]))
            self.assertFalse(result['frontend_qbittorrent']['healthy'])
            self.assertFalse(result['qbittorrent_authentication']['healthy'])

    def test_static_root_check_derives_same_origin_and_never_reads_body(self):
        response=MagicMock();response.status=200;response.__enter__.return_value=response
        opener=Mock();opener.open.return_value=response
        with patch.object(probe,'build_opener',return_value=opener):
            self.assertEqual(probe.unauthenticated_root_status('http://synthetic.home.arpa:8080/api/v2/app/version'),200)
        self.assertEqual(opener.open.call_args.args[0].full_url,'http://synthetic.home.arpa:8080/')
        response.read.assert_not_called()
        with self.assertRaises(ValueError):
            probe.unauthenticated_root_status('http://synthetic.home.arpa:8080/api/private')

    def test_known_external_lan_bypass_is_not_cleared_by_node_auth_denial(self):
        url='http://synthetic.home.arpa:8080/api/v2/app/version'
        config=settings()
        config['frontends']={
            'frontend_qbittorrent':{'kind':'qbittorrent','url':url},
            'qbittorrent_authentication':{'kind':'qbittorrent_authentication','url':url,
                                         'known_lan_authentication_bypass':True}}
        result=probe.probe(config,run=Mock(side_effect=OSError('synthetic')),
            fetch=Mock(side_effect=OSError('synthetic')),now=lambda:1000,
            status_fetch=Mock(return_value=403),root_status_fetch=Mock(return_value=200))
        self.assertTrue(result['frontend_qbittorrent']['healthy'])
        self.assertFalse(result['qbittorrent_authentication']['healthy'])
        self.assertEqual(set(result['qbittorrent_authentication']),{'timestamp','healthy'})

    def test_external_bypass_latch_requires_boolean_and_authentication_source(self):
        config=settings()
        endpoint={'kind':'qbittorrent_authentication',
                  'url':'http://synthetic.home.arpa:8080/api/v2/app/version'}
        config['frontends']={'qbittorrent_authentication':endpoint}
        for value in (1,'false',None):
            endpoint['known_lan_authentication_bypass']=value
            with self.assertRaises(ValueError):probe.validate(config)
        endpoint['known_lan_authentication_bypass']=True
        probe.validate(config)
        config=settings();config['frontends']['frontend_health']['known_lan_authentication_bypass']=True
        with self.assertRaises(ValueError):probe.validate(config)


if __name__ == '__main__':
    unittest.main()
