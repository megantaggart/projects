"""Legal probes use only the intended maintenance/core namespace and sandbox."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from qbittorrent_transfer_host import maintenance_container


class CoreContext(unittest.TestCase):
    def container(self, name, namespace='homelab-downloads', sandbox='accepted-core'):
        return {'id': name, 'metadata': {'name': name}, 'podSandboxId': sandbox,
                'labels': {'io.kubernetes.pod.namespace': namespace}}

    def test_separate_stateless_search_does_not_replace_intended_api_context(self):
        core = [self.container('qbittorrent'), self.container('maintenance')]
        search = [self.container('search-browser', 'homelab-download-search', 'search'),
                  self.container('search-tor', 'homelab-download-search', 'search')]
        self.assertEqual(maintenance_container(core + search)['id'], 'maintenance')

    def test_missing_extra_or_separate_sandbox_core_is_rejected(self):
        for containers in [[self.container('qbittorrent')],
                           [self.container('qbittorrent'), self.container('maintenance'), self.container('search-browser')],
                           [self.container('qbittorrent'), self.container('maintenance', sandbox='another-core')]]:
            with self.subTest(containers=containers), self.assertRaises(RuntimeError):
                maintenance_container(containers)


if __name__ == '__main__':
    unittest.main()
