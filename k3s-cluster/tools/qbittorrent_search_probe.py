"""Protected intended-maintenance API inspection and bounded benign search.

The reviewed bootstrap supplies ``legal`` (the shared API/protection module).
No result names, links, provider details, credentials or response bodies escape.
"""
import json
import re
import sys
import time
from urllib.parse import urlencode
from urllib.request import Request


def inspect(api, request):
    preferences = api.document('/api/v2/app/preferences')
    plugins = api.document('/api/v2/search/plugins')
    proxy_type = preferences.get('proxy_type')
    return {'plugin_configuration': {alias: {'installed': any(item.get('name') == name for item in plugins),
              'enabled': any(item.get('name') == name and item.get('enabled') is True for item in plugins)}
              for alias, name in request['engines'].items()},
            'proxy_type_known': type(proxy_type) in {int, str},
            'proxy_enabled': proxy_type not in {None, -1, 0, 'None', 'none', 'Disabled', 'disabled'},
            'proxy_host_is_loopback': preferences.get('proxy_ip', '').lower() in {'127.0.0.1', 'localhost', '::1'},
            'proxy_host_is_search_service': preferences.get('proxy_ip') == 'torrent-search.homelab-download-search.svc.cluster.local',
            'proxy_port_is_retained_tor': preferences.get('proxy_port') == request['socks_port'],
            'proxy_peer_connections': preferences.get('proxy_peer_connections') is True,
            'proxy_auth_enabled': preferences.get('proxy_auth_enabled') is True}


def search(api, request, *, clock=time.monotonic, sleep=time.sleep):
    engine = request['engines']['browser_search']
    if not re.fullmatch(r'[A-Za-z0-9_]{1,100}', engine):
        raise ValueError('Expected one exact retained search engine')
    current = inspect(api, request)
    if current['plugin_configuration']['browser_search'] != {'installed': True, 'enabled': True}:
        raise RuntimeError('The retained browser search engine is not enabled')
    queue_before = legal['queue_fingerprint'](api.document('/api/v2/torrents/info'))
    before = api.document('/api/v2/search/status')
    before_ids = {item['id'] for item in before}
    identifier = None; result = {'accepted': False, 'search_result_count': 0, 'own_search_removed': False}
    try:
        with api.opener.open(Request(api.base + '/api/v2/search/start',
                data=urlencode({'pattern': 'Ubuntu Linux', 'plugins': engine, 'category': 'all'}).encode(),
                headers=api.headers), timeout=15) as response:
            document = response.read(4096)
            if response.status != 200 or len(document) >= 4096:
                raise RuntimeError('Bounded search start response required')
            identifier = json.loads(document)['id']
        if type(identifier) is not int or identifier < 0 or identifier in before_ids:
            identifier = None
            raise RuntimeError('Search did not allocate an isolated new job')
        started = clock()
        while clock() - started <= 120:
            statuses = api.document('/api/v2/search/status?' + urlencode({'id': identifier}))
            if len(statuses) != 1 or statuses[0].get('id') != identifier:
                raise RuntimeError('Search job identity changed')
            if statuses[0].get('status') == 'Stopped' or statuses[0].get('total', 0) > 0:
                break
            sleep(1)
        document = api.document('/api/v2/search/results?' + urlencode({'id': identifier, 'limit': 5, 'offset': 0}))
        records = document.get('results', [])
        result['search_result_count'] = int(document.get('total', 0))
        result['returned_result_count'] = len(records)
        result['result_schema_valid'] = bool(records) and len(records) <= 5 and all(
            isinstance(item.get('fileName'), str) and isinstance(item.get('fileUrl'), str)
            and item['fileUrl'].startswith(('http://', 'https://', 'magnet:')) for item in records)
        result['elapsed_seconds'] = round(clock() - started, 3)
    except Exception as error:
        result['error_type'] = type(error).__name__
    finally:
        if identifier is not None:
            try:
                api.post('/api/v2/search/stop', {'id': identifier})
                api.post('/api/v2/search/delete', {'id': identifier})
                after = api.document('/api/v2/search/status')
                result['own_search_removed'] = identifier not in {item['id'] for item in after}
                result['other_search_jobs_preserved'] = {item['id'] for item in after} == before_ids
            except Exception as error:
                result['cleanup_error_type'] = type(error).__name__
        result['queue_unchanged'] = queue_before == legal['queue_fingerprint'](api.document('/api/v2/torrents/info'))
    result['accepted'] = (not result.get('error_type') and result.get('result_schema_valid') is True
                          and result['search_result_count'] > 0 and result['own_search_removed']
                          and result.get('other_search_jobs_preserved') is True and result['queue_unchanged'])
    return result


def main():
    protection = legal['protect_api_process']()  # before private request/password/cookie access
    request = json.load(sys.stdin)
    api = legal['API'](request['port'])
    result = inspect(api, request) if request.get('mode') == 'inspect' else search(api, request)
    result['process_protection'] = protection
    print(json.dumps(result))
    if request.get('mode') != 'inspect' and result.get('accepted') is not True:
        raise SystemExit(2)


if __name__ == '__main__':
    main()
