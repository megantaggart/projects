"""Renderer safety and deployment-contract checks using synthetic target names."""
import importlib.util
import json
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('render_monitoring', Path(__file__).parents[1] / 'tools/render_monitoring.py')
renderer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(renderer)


def settings():
    return {'prometheus_image': 'prom/prometheus:v3.0.0',
            'alertmanager_image': 'prom/alertmanager:v0.28.0',
            'targets': [{'name': 'synthetic-node-a', 'host': 'synthetic-a.home.arpa', 'node_exporter_port': 9100},
                        {'name': 'synthetic-node-b', 'host': 'synthetic-b.home.arpa'}]}


class MonitoringRenderTests(unittest.TestCase):
    def test_targets_cannot_use_public_or_credential_urls(self):
        for host in ['8.8.8.8', '0.0.0.0', '127.0.0.1', 'https://user:password@host/', 'example.com']:
            value = settings(); value['targets'][0]['host'] = host
            with self.subTest(host=host), self.assertRaises(ValueError):
                renderer.render(value)

    def test_image_must_be_pinned(self):
        for image in ['prom/prometheus', 'prom/prometheus:latest', 'registry.invalid:5000/prometheus']:
            value = settings(); value['prometheus_image'] = image
            with self.subTest(image=image), self.assertRaises(ValueError):
                renderer.render(value)

    def test_duplicate_or_invalid_node_names_rejected(self):
        for name in ['synthetic-node-a', 'label\"injection']:
            value = settings(); value['targets'][1]['name'] = name
            with self.subTest(name=name), self.assertRaises(ValueError):
                renderer.render(value)

    def test_each_alertmanager_receives_alerts_without_load_balancer(self):
        output = renderer.render(settings())
        config = next(x for x in output['items'] if x['kind'] == 'ConfigMap' and x['metadata']['name'] == 'prometheus')
        parsed = json.loads(config['data']['prometheus.yml'])
        self.assertEqual(parsed['alerting']['alertmanagers'][0]['static_configs'][0]['targets'],
                         ['alertmanager-0.alertmanager:9093', 'alertmanager-1.alertmanager:9093'])
        self.assertEqual(len(parsed['scrape_configs'][0]['static_configs']), 2)

    def test_no_public_exposure_or_pi_scheduling_or_shared_disk_dependency(self):
        output = renderer.render(settings())
        controllers = [x for x in output['items'] if x['kind'] in ['Deployment', 'StatefulSet']]
        for controller in controllers:
            pod = controller['spec']['template']['spec']
            self.assertEqual(pod['nodeSelector'], {'homelab.local/workloads': 'enabled'})
            self.assertFalse(pod['automountServiceAccountToken'])
            self.assertIn('requiredDuringSchedulingIgnoredDuringExecution', pod['affinity']['podAntiAffinity'])
            self.assertNotIn('tolerations', pod)
            self.assertTrue(all('hostPath' not in v and 'persistentVolumeClaim' not in v for v in pod['volumes']))
        for service in (x for x in output['items'] if x['kind'] == 'Service'):
            self.assertNotIn('externalIPs', service['spec'])
            self.assertNotIn(service['spec'].get('type'), ['NodePort', 'LoadBalancer'])
        self.assertTrue(any(x['kind'] == 'NetworkPolicy' for x in output['items']))

    def test_vpn_alarm_rules_require_source_freshness_and_no_fallback(self):
        rules = {r['alert']: r for r in renderer.rules()['groups'][0]['rules']}
        self.assertIn('homelab_status_source_fresh == 1', rules['HomelabVPNUnavailable']['expr'])
        self.assertEqual(rules['HomelabVPNDirectFallback']['labels']['severity'], 'critical')
        self.assertEqual(rules['HomelabVPNGuardMissing']['for'], '0s')


if __name__ == '__main__':
    unittest.main()
