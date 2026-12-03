"""Offline YAML/Jinja validation with synthetic operational snapshots only."""
import copy
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import unittest

import yaml
from jinja2 import StrictUndefined
from jinja2.nativetypes import NativeEnvironment

spec = importlib.util.spec_from_file_location('render_ha_alarms', Path(__file__).parents[1] / 'tools/render_ha_alarms.py')
renderer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(renderer)


def snapshot():
    return {'generated_at': 1000, 'state': 'healthy', 'fresh': True,
            'counts': {'critical': 0, 'warning': 0, 'unknown': 0},
            'targets': {'up': 7, 'total': 7}, 'sources': {'fresh': 15, 'total': 15},
            'problems': [], 'coverage_note': 'Synthetic coverage'}


def evaluate(response, now=1001):
    result = renderer.render({'wall_url': 'http://synthetic-wall.home.arpa:19091'})
    block = result['package']['template'][0]
    env = NativeEnvironment(undefined=StrictUndefined)
    def from_json(value, default=None):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return default
    env.filters['from_json'] = from_json
    env.globals.update(now=lambda: datetime.fromtimestamp(now, timezone.utc), as_timestamp=lambda value: value.timestamp())
    context = {'response': response}
    for action in block['actions'][2:]:
        for name, template in action['variables'].items():
            context[name] = env.from_string(template).render(context)
    entities = {}
    for entity in block['sensor'] + block['binary_sensor']:
        state = env.from_string(entity['state']).render(context)
        attributes = {key: env.from_string(value).render(context) for key, value in entity.get('attributes', {}).items()}
        entities[entity['default_entity_id']] = {'state': state, 'attributes': attributes,
            'available': env.from_string(entity.get('availability', '{{ true }}')).render(context)}
    return context, entities


class HAAlarmRenderTests(unittest.TestCase):
    def test_yaml_compatible_and_native_cards_only(self):
        output = renderer.render({'wall_url': 'http://synthetic-wall.home.arpa:19091'})
        self.assertEqual(yaml.safe_load(json.dumps(output['package'])), output['package'])
        text = json.dumps(output)
        self.assertNotIn('custom:', text)
        self.assertNotIn('iframe', json.dumps(output['dashboard_cards']))
        command = next(iter(output['package']['rest_command'].values()))
        self.assertEqual(command['method'], 'get')
        self.assertEqual(command['timeout'], 5)

    def test_healthy_snapshot_is_healthy(self):
        context, entities = evaluate({'status': 200, 'content': snapshot()})
        self.assertFalse(context['link_bad'])
        self.assertEqual(entities['sensor.homelab_alarm_level']['state'], 'healthy')

    def test_missing_vpn_source_does_not_become_monitoring_link_failure(self):
        value = snapshot(); value.update(state='unknown', fresh=False)
        context, entities = evaluate({'status': 200, 'content': value})
        self.assertFalse(context['link_bad'])
        self.assertEqual(entities['sensor.homelab_alarm_level']['state'], 'unknown')

    def test_failed_invalid_and_stale_polls_are_critical_not_old_green(self):
        cases = [{}, {'status': 0, 'content': {}}, {'status': 503, 'content': snapshot()},
                 {'status': 200, 'content': '{invalid'}, {'status': 200, 'content': []},
                 {'status': 200, 'content': {'generated_at': 1000}},
                 {'status': 200, 'content': snapshot()}]
        for response in cases:
            with self.subTest(response=response):
                context, entities = evaluate(response, now=1100)
                self.assertTrue(context['link_bad'])
                self.assertEqual(entities['sensor.homelab_alarm_level']['state'], 'critical')
                self.assertEqual(entities['sensor.homelab_critical_alarms']['state'], 1)
                self.assertFalse(entities['sensor.homelab_warning_alarms']['available'])

    def test_upstream_monitoring_unavailable_is_link_problem(self):
        value = snapshot(); value.update(state='unknown', fresh=False, targets={'up': 0, 'total': 0})
        context, _ = evaluate({'status': 200, 'content': value})
        self.assertTrue(context['link_bad'])

    def test_inconsistent_healthy_and_future_timestamp_never_green(self):
        value = snapshot(); value['fresh'] = False
        _, entities = evaluate({'status': 200, 'content': value})
        self.assertEqual(entities['sensor.homelab_alarm_level']['state'], 'unknown')
        context, _ = evaluate({'status': 200, 'content': snapshot()}, now=900)
        self.assertTrue(context['link_bad'])

    def test_problem_attributes_are_bounded_and_drop_unknown_fields(self):
        value = snapshot(); value.update(state='warning')
        value['problems'] = [{'title': 'x' * 1000, 'node': 'n' * 1000, 'source': 's' * 1000,
                              'severity': 'warning', 'state': 'firing', 'private_payload': 'SYNTHETIC-DO-NOT-STORE'}] * 100
        _, entities = evaluate({'status': 200, 'content': value})
        attrs = entities['sensor.homelab_alarm_level']['attributes']
        self.assertEqual(len(attrs['problems']), 15)
        self.assertTrue(attrs['problems_truncated'])
        self.assertEqual(attrs['problems_total'], 100)
        self.assertLess(len(json.dumps(attrs)), 12000)
        self.assertNotIn('SYNTHETIC-DO-NOT-STORE', json.dumps(attrs))

    def test_public_urls_and_entity_injection_rejected(self):
        for url in ['https://example.com', 'http://8.8.8.8', 'http://user:secret@synthetic.home.arpa', 'http://synthetic.home.arpa/api/status']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                renderer.render({'wall_url': url})
        with self.assertRaises(ValueError):
            renderer.render({'wall_url': 'http://synthetic.home.arpa', 'prefix': 'bad.entity'})


if __name__ == '__main__':
    unittest.main()
