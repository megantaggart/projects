"""Prepare a local-only Home Assistant REST-pull package and native cards.

JSON stdin: wall_url, optional prefix (default homelab), max_problems (1..20).
JSON output contains package/dashboard objects (JSON is valid YAML) and an
include snippet. Rendered LAN addresses belong on NAS, not in this repository.
No Home Assistant request, credentials, MQTT, HACS or cloud service is involved.
"""

import ipaddress
import json
import re
import sys
from urllib.parse import urlsplit


def wall_base(value):
    parsed = urlsplit(value)
    if (parsed.scheme not in {'http', 'https'} or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in {'', '/'}):
        raise ValueError('Use a private LAN wall base URL without credentials or paths')
    try:
        address = ipaddress.ip_address(parsed.hostname)
        if not address.is_private or address.is_unspecified or address.is_loopback:
            raise ValueError('Use an explicit private LAN address')
    except ValueError:
        if not re.fullmatch(r'[a-z0-9][a-z0-9.-]*\.(?:home\.arpa|local)', parsed.hostname):
            raise ValueError('Use a private LAN address or local DNS name')
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise ValueError('Invalid wall port')
    return value.rstrip('/')


def render(settings):
    base = wall_base(settings['wall_url'])
    prefix = settings.get('prefix', 'homelab')
    if not isinstance(prefix, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,23}', prefix):
        raise ValueError('Invalid entity prefix')
    maximum = settings.get('max_problems', 15)
    if isinstance(maximum, bool) or not isinstance(maximum, int) or not 1 <= maximum <= 20:
        raise ValueError('Keep between one and 20 alarm details in HA attributes')
    name = prefix.replace('_', ' ').title()
    overall = 'sensor.' + prefix + '_alarm_level'
    link = 'binary_sensor.' + prefix + '_monitoring_link_problem'
    command = prefix + '_alarm_snapshot'
    variables = {
        'payload': "{{ response.content if response is mapping and response.content is mapping else (response.content | from_json({}) if response is mapping and response.content is string else {}) }}",
        'valid': "{{ response is mapping and response.get('status', 0) | int(0) == 200 and payload is mapping and payload.get('generated_at') is number and payload.get('state') in ['healthy','warning','critical','unknown'] and payload.get('fresh') is boolean and payload.get('counts') is mapping and payload.get('targets') is mapping and payload.get('problems') is sequence and payload.get('problems') is not string and payload.get('problems') is not mapping }}",
        'age': "{{ as_timestamp(now()) - (payload.get('generated_at', 0) | float(0) if payload is mapping else 0) }}",
        'link_bad': "{{ not valid or age > 45 or age < -30 or payload.targets.get('total', 0) | int(0) <= 0 }}",
        'safe_level': "{{ 'critical' if link_bad else ('unknown' if payload.state == 'healthy' and (not payload.fresh or payload.targets.get('up', 0) | int(0) < payload.targets.get('total', 0) | int(0) or payload.counts.get('critical', 0) | int(0) > 0 or payload.counts.get('warning', 0) | int(0) > 0 or payload.counts.get('unknown', 0) | int(0) > 0) else payload.state) }}",
    }
    actions = [{'variables': {'response': {'status': 0, 'content': {}}}},
               {'action': 'rest_command.' + command, 'response_variable': 'response', 'continue_on_error': True}]
    actions.extend({'variables': {key: value}} for key, value in variables.items())
    problems = ("{% set ns = namespace(items=[]) %}"
                "{% if not link_bad %}{% for p in payload.problems[:" + str(maximum) + "] if p is mapping %}"
                "{% set ns.items = ns.items + [{'severity': (p.get('severity', 'unknown') | string)[:16], 'title': (p.get('title', 'Problem') | string)[:160], "
                "'node': (p.get('node', '') | string)[:64], 'source': (p.get('source', '') | string)[:64], 'state': (p.get('state', 'unknown') | string)[:16]}] %}"
                "{% endfor %}{% endif %}{{ ns.items }}")
    def sensor(suffix, title, state, **extra):
        return {'name': name + ' ' + title, 'unique_id': prefix + '_' + suffix + '_v1',
                'default_entity_id': 'sensor.' + prefix + '_' + suffix, 'state': state, **extra}
    template = {
        'triggers': [{'trigger': 'homeassistant', 'event': 'start'}, {'trigger': 'time_pattern', 'seconds': '/15'}],
        'actions': actions,
        'binary_sensor': [{'name': name + ' Monitoring Link Problem', 'unique_id': prefix + '_monitoring_link_problem_v1',
                           'default_entity_id': link, 'device_class': 'problem', 'state': '{{ link_bad }}'}],
        'sensor': [
            sensor('alarm_level', 'Alarm Level', '{{ safe_level }}', icon='mdi:server-security', attributes={
                'generated_at': '{{ payload.generated_at | float(0) if valid else 0 }}',
                'checked_at': '{{ as_timestamp(now()) }}', 'link_problem': '{{ link_bad }}',
                'problems': problems, 'problems_total': '{{ payload.problems | length if valid else 0 }}',
                'problems_truncated': '{{ valid and payload.problems | length > ' + str(maximum) + ' }}',
                'fresh_sources': '{{ payload.sources.get("fresh", 0) | int(0) if not link_bad and payload.get("sources") is mapping else 0 }}',
                'total_sources': '{{ payload.sources.get("total", 0) | int(0) if valid and payload.get("sources") is mapping else 0 }}',
                'coverage_note': '{{ (payload.get("coverage_note", "") | string)[:240] if not link_bad else "Monitoring unavailable; current service state is unknown." }}',
            }),
            sensor('critical_alarms', 'Critical Alarms', '{{ 1 if link_bad else payload.counts.get("critical", 0) | int(0) }}', unit_of_measurement='alarms', icon='mdi:alert-circle'),
            sensor('warning_alarms', 'Warning Alarms', '{{ payload.counts.get("warning", 0) | int(0) if valid else 0 }}', availability='{{ not link_bad }}', unit_of_measurement='alarms', icon='mdi:alert'),
            sensor('unknown_alarms', 'Unknown Alarms', '{{ payload.counts.get("unknown", 0) | int(0) if valid else 0 }}', availability='{{ not link_bad }}', unit_of_measurement='alarms', icon='mdi:help-circle'),
            sensor('monitoring_age', 'Monitoring Age', '{{ age | round(0) }}', availability='{{ valid }}', unit_of_measurement='s', icon='mdi:timer-outline'),
        ],
    }
    package = {'rest_command': {command: {'url': base + '/api/status', 'method': 'get', 'timeout': 5,
                                         'headers': {'Accept': 'application/json'}}}, 'template': [template]}
    status_content = (
        "{% set level = states('" + overall + "') %}\n"
        "{% set broken = is_state('" + link + "', 'on') %}\n"
        "{% if broken %}<ha-alert alert-type=\"error\">CRITICAL: Monitoring connection unavailable. Current system state is unknown.</ha-alert>\n"
        "{% elif level == 'critical' %}<ha-alert alert-type=\"error\">Critical system alarms need attention.</ha-alert>\n"
        "{% elif level == 'warning' %}<ha-alert alert-type=\"warning\">A monitored service needs attention.</ha-alert>\n"
        "{% elif level == 'healthy' %}<ha-alert alert-type=\"success\">Monitored services are healthy.</ha-alert>\n"
        "{% else %}<ha-alert alert-type=\"warning\">Status is incomplete. This is not an all-clear.</ha-alert>{% endif %}\n"
        "\nFresh status: {{ state_attr('" + overall + "', 'fresh_sources') | int(0) }} / {{ state_attr('" + overall + "', 'total_sources') | int(0) }}\n\n"
        "{{ state_attr('" + overall + "', 'coverage_note') or 'Waiting for monitoring.' }}"
    )
    problems_content = (
        "{% if is_state('" + link + "', 'on') %}\nCurrent problems cannot be retrieved. Restore monitoring before relying on this display.\n"
        "{% else %}{% set problems = state_attr('" + overall + "', 'problems') or [] %}\n"
        "{% for p in problems %}\n### {{ p.title }}\n{{ p.severity | upper }} · {{ p.node or 'Monitoring system' }} · {{ p.source }}\n\n"
        "{% else %}{{ 'No active problems in monitored services.' if is_state('" + overall + "', 'healthy') else 'Status is incomplete; check the summary.' }}{% endfor %}\n"
        "{% if state_attr('" + overall + "', 'problems_truncated') %}\nAdditional problems are listed in the full alarm wall.\n{% endif %}{% endif %}"
    )
    tiles = [{'type': 'tile', 'entity': 'sensor.' + prefix + '_' + suffix, 'name': title, 'color': colour,
              'vertical': True, 'tap_action': {'action': 'more-info'}, 'icon_tap_action': {'action': 'more-info'}}
             for suffix, title, colour in [('critical_alarms', 'Critical', 'red'), ('warning_alarms', 'Warnings', 'amber'), ('unknown_alarms', 'Unknown', 'grey')]]
    cards = {'type': 'vertical-stack', 'cards': [
        {'type': 'markdown', 'title': 'Cluster & system alarms', 'content': status_content},
        {'type': 'grid', 'columns': 3, 'square': False, 'cards': tiles},
        {'type': 'markdown', 'title': 'Active problems', 'content': problems_content},
        {'type': 'entities', 'entities': [link, 'sensor.' + prefix + '_monitoring_age']},
        {'type': 'button', 'name': 'Open full alarm wall', 'icon': 'mdi:monitor-dashboard', 'icon_height': '40px',
         'tap_action': {'action': 'url', 'url_path': base}},
    ]}
    snippet = 'homeassistant:\n  packages:\n    ' + prefix + '_alarms: !include packages/' + prefix + '_alarms.yaml\n'
    return {'package': package, 'dashboard_cards': cards, 'configuration_snippet': snippet,
            'prepared_only': True, 'max_problems': maximum,
            'notes': ['No HA connection or change has been made.',
                      'Merge the package include into existing configuration; never duplicate the homeassistant key.',
                      'Review entity IDs, HA version and check_config before installing.',
                      'Uses local GET every 15 seconds; failure, invalid response, missing upstream or age over 45 seconds becomes a critical monitoring-link problem.',
                      'Native cards avoid HTTPS-to-HTTP iframe mixed-content restrictions; the button opens the wall as a top-level page.']}


if __name__ == '__main__':
    print(json.dumps(render(json.load(sys.stdin)), indent=2))
