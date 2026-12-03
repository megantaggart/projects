import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('render_torrent_search', Path(__file__).parents[1] / 'tools/render_torrent_search.py')
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def settings():
    return {'eligible_nodes': ['k3s-synthetic-worker'], 'definitions': [
        {'role': 'search-browser', 'image': 'homelab/synthetic:sha256-' + '1' * 64, 'uid': 1003, 'gid': 1003,
         'environment': {'HOME': '/tmp/browser', 'PORT': '8200', 'HOST': '127.0.0.1', 'PROXY_URL': 'socks5://127.0.0.1:9100'}},
        {'role': 'search-tor', 'image': 'homelab/synthetic:sha256-' + '2' * 64, 'uid': 1004, 'gid': 1004, 'environment': {}}],
        'launchers': {'browser.py': 'print("synthetic")\n', 'tor.sh': '#!/bin/sh\nexit 0\n'}}


class SearchRendererTests(unittest.TestCase):
    def test_stateless_nonroot_pair_preserves_local_proxy(self):
        result = tool.render(settings())
        deployment = next(x for x in result['items'] if x['kind'] == 'Deployment')
        pod = deployment['spec']['template']['spec']
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertFalse(pod['hostNetwork'])
        self.assertTrue(all(not any(k in v for k in ['hostPath', 'secret', 'persistentVolumeClaim']) for v in pod['volumes']))
        self.assertEqual([x['securityContext']['runAsUser'] for x in pod['containers']], [1003, 1004])
        for c in pod['containers']:
            self.assertEqual(c['securityContext']['capabilities'], {'drop': ['ALL']})
            self.assertFalse(c['securityContext']['allowPrivilegeEscalation'])
        env = {x['name']: x['value'] for x in pod['containers'][0]['env']}
        self.assertEqual(env['PROXY_URL'], 'socks5://127.0.0.1:9100')
        self.assertEqual(env['HOST'], '0.0.0.0')
        self.assertEqual(env['LOG_HTML'], 'false')

    def test_ingress_is_only_core_namespace_and_workload_egress_excludes_private(self):
        result = tool.render(settings())
        policy = next(x for x in result['items'] if x['kind'] == 'NetworkPolicy')['spec']
        source = policy['ingress'][0]['from'][0]
        self.assertEqual(source['namespaceSelector']['matchLabels'], {'kubernetes.io/metadata.name': 'homelab-downloads'})
        self.assertEqual(source['podSelector']['matchLabels'], {'app.kubernetes.io/name': 'qbittorrent'})
        self.assertIn('10.0.0.0/8', policy['egress'][0]['to'][0]['ipBlock']['except'])
        service = next(x for x in result['items'] if x['kind'] == 'Service')
        self.assertNotIn('type', service['spec'])
        self.assertNotIn('externalIPs', service['spec'])

    def test_immutable_launcher_version_and_replica_bound(self):
        result = tool.render(settings())
        cm = next(x for x in result['items'] if x['kind'] == 'ConfigMap')
        self.assertTrue(cm['immutable'])
        s = settings(); s['replicas'] = 2
        with self.assertRaises(ValueError):
            tool.render(s)

    def test_root_identity_proxy_credentials_and_unexpected_env_rejected(self):
        for change in ['root', 'proxy', 'secret']:
            s = settings()
            if change == 'root': s['definitions'][0]['uid'] = 0
            if change == 'proxy': s['definitions'][0]['environment']['PROXY_URL'] = 'socks5://user:password@127.0.0.1:9100'
            if change == 'secret': s['definitions'][0]['environment']['API_TOKEN'] = 'synthetic'
            with self.subTest(change=change), self.assertRaises(ValueError):
                tool.render(s)


if __name__ == '__main__':
    unittest.main()
