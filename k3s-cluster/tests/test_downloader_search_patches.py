from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from downloader_search_patches import contract_replacements, rewrite_origins, SERVICE


class OriginPatch(unittest.TestCase):
    def test_browser_interpreted_proxy_payload_stays_pair_local(self):
        contract = {'original_browser_http_origin':'http://127.0.0.1:8888',
                    'browser_http_origin':'http://' + SERVICE + ':8888',
                    'original_tor_socks_origin':'socks5://127.0.0.1:9050',
                    'tor_socks_origin':'socks5://' + SERVICE + ':9050'}
        source = "BROWSER='http://127.0.0.1:8888'\nTOR_PROXY='socks5://127.0.0.1:9050'\npayload={'proxy':TOR_PROXY}\n"
        changed, records = rewrite_origins(source, contract_replacements(contract))
        self.assertIn("TOR_PROXY='socks5://127.0.0.1:9050'", changed)
        self.assertIn('http://' + SERVICE + ':8888', changed)
        self.assertEqual(len(records), 1)

    def test_helper_only_replacement_preserves_core_api_and_other_ports(self):
        source = "HELPER='http://127.0.0.1:8888/fetch'\nAPI='http://127.0.0.1:8080/api/v2/'\nOTHER='http://127.0.0.1:88880/fetch'\n"
        changed, records = rewrite_origins(source, {'http://127.0.0.1:8888': 'http://' + SERVICE + ':8888'})
        self.assertIn('http://' + SERVICE + ':8888/fetch', changed)
        self.assertIn('http://127.0.0.1:8080/api/v2/', changed)
        self.assertIn('http://127.0.0.1:88880/fetch', changed)
        self.assertEqual(records[0]['count'], 1)

    def test_external_origin_path_port_change_or_arbitrary_target_is_rejected(self):
        for old, new in [('https://external.invalid:8888', 'https://' + SERVICE + ':8888'),
                         ('http://127.0.0.1:8888/path', 'http://' + SERVICE + ':8888'),
                         ('http://127.0.0.1:8888', 'http://' + SERVICE + ':9999'),
                         ('http://127.0.0.1:8888', 'http://other.home.arpa:8888'),
                         ('socks5://127.0.0.1:9050', 'socks5://' + SERVICE + ':9050')]:
            with self.subTest(old=old, new=new), self.assertRaises(ValueError):
                rewrite_origins('pass\n', {old: new})


if __name__ == '__main__':
    unittest.main()
