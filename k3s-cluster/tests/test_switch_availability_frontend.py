"""Endpoint moves preserve observer membership and separate auth classification."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from availability_probe import checked_endpoint
from switch_availability_frontend import changed_configuration


class EndpointSwitch(unittest.TestCase):
    def configuration(self):
        return {'expected_nodes': ['synthetic-node'], 'frontends': {
            'frontend_health': {'kind': 'health', 'url': 'http://old.home.arpa:8074/healthz'},
            'frontend_qbittorrent': {'kind': 'qbittorrent', 'url': 'http://old.home.arpa:8080/api/v2/app/version'},
            'qbittorrent_authentication': {'kind': 'qbittorrent_authentication', 'url': 'http://old.home.arpa:8080/api/v2/app/version'}}}

    def test_only_the_two_existing_fixed_downloader_urls_change(self):
        before = self.configuration()
        changed = changed_configuration(before, 'http://new.home.arpa:8080/api/v2/app/version', checked_endpoint)
        self.assertEqual(before['expected_nodes'], changed['expected_nodes'])
        self.assertEqual(before['frontends']['frontend_health'], changed['frontends']['frontend_health'])
        for name in ('frontend_qbittorrent', 'qbittorrent_authentication'):
            self.assertIn('old.home.arpa', before['frontends'][name]['url'])
            self.assertIn('new.home.arpa', changed['frontends'][name]['url'])
            self.assertEqual(before['frontends'][name]['kind'], changed['frontends'][name]['kind'])

    def test_unenrolled_or_wrong_kind_and_arbitrary_path_are_rejected(self):
        before = self.configuration()
        before['frontends']['qbittorrent_authentication']['kind'] = 'qbittorrent'
        with self.assertRaises(ValueError):
            changed_configuration(before, 'http://new.home.arpa:8080/api/v2/app/version', checked_endpoint)
        with self.assertRaises(ValueError):
            changed_configuration(self.configuration(), 'http://new.home.arpa:8080/api/v2/torrents/info', checked_endpoint)

    def test_known_external_bypass_is_auth_only_and_preserved_without_explicit_change(self):
        url='http://new.home.arpa:8080/api/v2/app/version'
        changed=changed_configuration(self.configuration(),url,checked_endpoint,known_lan_authentication_bypass=True)
        self.assertTrue(changed['frontends']['qbittorrent_authentication']['known_lan_authentication_bypass'])
        self.assertNotIn('known_lan_authentication_bypass',changed['frontends']['frontend_qbittorrent'])
        again=changed_configuration(changed,url,checked_endpoint)
        self.assertTrue(again['frontends']['qbittorrent_authentication']['known_lan_authentication_bypass'])
        with self.assertRaises(ValueError):
            changed_configuration(changed,url,checked_endpoint,known_lan_authentication_bypass='true')


if __name__ == '__main__':
    unittest.main()
