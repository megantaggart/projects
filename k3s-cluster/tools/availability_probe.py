"""Continuous operational API, quorum and fixed frontend checks.

Uses only the observer's existing local K3s configuration and loopback etcd
readiness endpoint. Frontends expose only fixed operational paths. The downloader
check is unauthenticated status-only and never reads a response body. No clinical
API, credentials, redirect target or response payload is retained.
"""

import argparse
import importlib.util
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


def checked_endpoint(kind, url):
    parsed = urlsplit(url)
    expected = {'health': '/healthz', 'alarms': '/api/status', 'audiobookshelf': '/ping',
                'qbittorrent': '/api/v2/app/version', 'qbittorrent_authentication': '/api/v2/app/version'}
    if (kind not in expected or parsed.scheme not in {'http', 'https'}
            or parsed.path != expected[kind] or parsed.username or parsed.password
            or parsed.query or parsed.fragment or not parsed.hostname
            or any(character.isspace() for character in url)):
        raise ValueError('Only fixed operational endpoint paths are allowed')
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise ValueError('Invalid operational endpoint port')
    try:
        address = ipaddress.ip_address(parsed.hostname)
        if not address.is_private or address.is_unspecified or address.is_loopback:
            raise ValueError('Use a private LAN frontend')
    except ValueError:
        if not re.fullmatch(r'[a-z0-9][a-z0-9.-]*\.(?:home\.arpa|local)', parsed.hostname):
            raise ValueError('Use a private LAN frontend')
    return url


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        raise HTTPError(request.full_url, code, 'Redirect forbidden', headers, fp)


def get(url, maximum=131072):
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(Request(url, headers={'Accept': 'application/json,text/plain'}), timeout=3) as response:
        if response.status != 200:
            raise ValueError('Operational endpoint unavailable')
        value = response.read(maximum + 1)
    if len(value) > maximum:
        raise ValueError('Operational response too large')
    return value


def _status_without_body(url):
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        # No cookie/auth handler or credentials are supplied. Neither success nor
        # error bodies are consumed, even if auth has accidentally been disabled.
        with opener.open(Request(url, headers={'Accept': 'text/plain'}), timeout=3) as response:
            return response.status
    except HTTPError as error:
        status = error.code
        error.close()
        return status


def unauthenticated_status(url):
    return _status_without_body(checked_endpoint('qbittorrent', url))


def unauthenticated_root_status(api_url):
    # Derive exactly the same origin's static WebUI root. A 401 on both paths
    # can be a rejected Host header, rather than a usable login page.
    parsed = urlsplit(checked_endpoint('qbittorrent', api_url))
    return _status_without_body(urlunsplit((parsed.scheme, parsed.netloc, '/', '', '')))


def frontend_healthy(kind, document, now):
    if not isinstance(document, dict):
        return False
    if kind == 'health':
        return (document.get('status') == 'ok' and document.get('storage') == 'NAS'
                and set(document) <= {'status', 'storage'})
    if kind == 'alarms':
        timestamp = document.get('generated_at')
        return (type(timestamp) in {int, float} and -30 <= now - timestamp <= 30
                and document.get('state') in {'healthy', 'warning', 'critical', 'unknown'}
                and isinstance(document.get('targets'), dict)
                and type(document['targets'].get('total')) is int and document['targets']['total'] > 0)
    if kind == 'audiobookshelf':
        return set(document) == {'success'} and document['success'] is True
    return False


def classify_nodes(document, expected_nodes, expected_voters):
    nodes = document.get('items', []) if isinstance(document, dict) else []
    actual = {}
    for node in nodes:
        name = node.get('metadata', {}).get('name')
        if not isinstance(name, str):
            continue
        conditions = {c.get('type'): c.get('status') for c in node.get('status', {}).get('conditions', [])}
        actual[name] = {'ready': conditions.get('Ready') == 'True', 'voter': conditions.get('EtcdIsVoter') == 'True'}
    ready = (bool(expected_nodes) and set(actual) == set(expected_nodes)
             and all(actual.get(name, {}).get('ready') for name in expected_nodes))
    voters = {name for name, node in actual.items() if node['voter']}
    voter_redundancy = (voters == set(expected_voters)
                        and all(actual.get(name, {}).get('ready') for name in expected_voters))
    return bool(ready), bool(voter_redundancy)


def validate(settings):
    if settings.get('kubeconfig') != '/etc/rancher/k3s/k3s.yaml':
        raise ValueError('Use only this voting observer\'s existing local K3s configuration')
    for key in ['expected_nodes', 'expected_voters']:
        names = settings[key]
        if not isinstance(names, list) or not names or len(names) != len(set(names)) or any(not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', name) for name in names):
            raise ValueError('Invalid expected cluster membership')
    if not set(settings['expected_voters']) <= set(settings['expected_nodes']):
        raise ValueError('Expected voters must belong to the expected nodes')
    if len(settings['expected_voters']) < 3 or len(settings['expected_voters']) % 2 != 1:
        raise ValueError('Inspect voter topology before changing the expected odd member set')
    allowed = {'frontend_health': 'health', 'frontend_alarms': 'alarms',
               'frontend_audiobookshelf': 'audiobookshelf', 'frontend_qbittorrent': 'qbittorrent',
               'qbittorrent_authentication': 'qbittorrent_authentication'}
    for name, endpoint in settings['frontends'].items():
        if name not in allowed or endpoint.get('kind') != allowed[name]:
            raise ValueError('Unknown operational frontend source')
        if 'known_lan_authentication_bypass' in endpoint and (
                endpoint['kind'] != 'qbittorrent_authentication'
                or type(endpoint['known_lan_authentication_bypass']) is not bool):
            raise ValueError('Known LAN bypass is an explicit authentication-check boolean')
        checked_endpoint(endpoint['kind'], endpoint['url'])


def probe(settings, run=subprocess.run, fetch=get, now=time.time,
          status_fetch=unauthenticated_status, root_status_fetch=unauthenticated_root_status):
    validate(settings)
    healthy = {'cluster_api': False, 'cluster_nodes': False, 'cluster_quorum': False, 'cluster_voters': False}
    command = ['/usr/local/bin/k3s', 'kubectl', '--kubeconfig', settings['kubeconfig'], '--request-timeout=5s']
    try:
        response = run(command + ['get', '--raw', '/readyz'], capture_output=True, text=True, timeout=8)
        healthy['cluster_api'] = response.returncode == 0 and response.stdout.strip() == 'ok'
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        # Raw NodeList avoids kubectl's disk discovery cache; response metadata
        # remains in process memory and is reduced to booleans immediately.
        response = run(command + ['get', '--raw', '/api/v1/nodes'], capture_output=True, text=True, timeout=8)
        if response.returncode == 0 and len(response.stdout) <= 2097152:
            healthy['cluster_nodes'], healthy['cluster_voters'] = classify_nodes(
                json.loads(response.stdout), settings['expected_nodes'], settings['expected_voters'])
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        pass
    try:
        # Local /readyz explicitly includes the linearizable read check. No
        # datastore value, write or copied TLS credential is involved.
        readiness = fetch('http://127.0.0.1:2381/readyz?verbose', maximum=4096)
        healthy['cluster_quorum'] = b'[+]linearizable_read ok' in readiness and readiness.strip().endswith(b'ok')
    except (OSError, ValueError, TypeError):
        pass
    statuses, roots = {}, {}
    for name, endpoint in settings['frontends'].items():
        try:
            if endpoint['kind'] in {'qbittorrent', 'qbittorrent_authentication'}:
                url = endpoint['url']
                if url not in statuses:
                    try:
                        statuses[url] = status_fetch(url)
                    except (OSError, ValueError, TypeError):
                        statuses[url] = None
                    try:
                        roots[url] = root_status_fetch(url)
                    except (OSError, ValueError, TypeError):
                        roots[url] = None
                # Availability and authentication must describe the same HTTP
                # observation. A second request could time out after the first
                # was denied and incorrectly claim an authentication bypass.
                status = statuses[url]
                # An authentication bypass is a real policy fault, not an
                # unavailable app. Keep its warning separate from outage checks.
                healthy[name] = roots[url] == 200 and status in (
                    {200, 401, 403} if endpoint['kind'] == 'qbittorrent' else {401, 403})
                if endpoint['kind'] == 'qbittorrent_authentication' and endpoint.get('known_lan_authentication_bypass', False):
                    # Node-origin traffic may be translated differently from a
                    # real LAN client. A known external bypass remains a policy
                    # warning until an explicit external recheck clears it.
                    healthy[name] = False
            else:
                healthy[name] = frontend_healthy(endpoint['kind'], json.loads(fetch(endpoint['url'])), now())
        except (OSError, ValueError, TypeError):
            healthy[name] = False
    checked_at = now()
    return {name: {'timestamp': checked_at, 'healthy': value} for name, value in healthy.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    args = parser.parse_args()
    settings = json.loads(Path(args.config).read_text())
    result = probe(settings)
    spec = importlib.util.spec_from_file_location('operational_publisher', '/usr/local/libexec/homelab-status-probe.py')
    publisher = importlib.util.module_from_spec(spec); spec.loader.exec_module(publisher)
    for name, value in result.items():
        publisher.publish('/run/homelab-status', name, value)


if __name__ == '__main__':
    main()
