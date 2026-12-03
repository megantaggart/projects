"""Read-only LAN alarm wall. Only fixed internal Prometheus GET requests exist."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlencode, urlsplit
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


STATIC = Path(__file__).parent / 'static'
QUERIES = {
    'fresh': '/api/v1/query?' + urlencode({'query': 'homelab_status_source_fresh'}),
    'healthy': '/api/v1/query?' + urlencode({'query': 'homelab_status_source_healthy'}),
    'targets': '/api/v1/targets',
    'alerts': '/api/v1/alerts',
}
TITLES = {
    'HomelabStatusExporterMissing': 'Host monitoring unavailable',
    'HomelabStatusStale': 'Status unavailable',
    'HomelabSourceUnhealthy': 'Service reports a problem',
    'HomelabVPNUnavailable': 'VPN unavailable — Internet access blocked',
    'HomelabVPNGuardMissing': 'VPN blocking protection is not confirmed',
    'HomelabVPNDirectFallback': 'Unexpected direct Internet access',
    'HomelabVPNDoubleHopMissing': 'Double VPN is not confirmed',
    'HomelabNodeExporterMissing': 'Host performance monitoring unavailable',
    'HomelabLowMemory': 'Available memory is low',
    'HomelabLocalDiskSpaceLow': 'Local disk space is low',
    'HomelabHealthFrontendUnconfirmed': 'Health dashboard is unavailable',
    'HomelabAlarmFrontendUnconfirmed': 'Alarm wall is unavailable',
    'HomelabAudiobookshelfFrontendUnconfirmed': 'Audiobookshelf is unavailable',
    'HomelabDownloaderFrontendUnconfirmed': 'Downloader is unavailable',
    'HomelabDownloaderAuthenticationDisabled': 'Downloader API allows unauthenticated LAN access',
}
SOURCE_NAMES = {'vpn': 'VPN', 'clock': 'Clock synchronisation', 'cluster_service': 'Cluster service',
                'updates': 'System updates', 'backup': 'Backup', 'collector': 'Device collector',
                'frontend_health': 'Health dashboard', 'frontend_alarms': 'Alarm wall',
                'frontend_audiobookshelf': 'Audiobookshelf', 'frontend_qbittorrent': 'Downloader',
                'qbittorrent_authentication': 'Downloader API authentication',
                'qbittorrent_backup': 'Downloader backup', 'audiobookshelf_backup': 'Audiobookshelf backup'}


def label(value, maximum=96):
    # Do not forward arbitrary annotations, URLs, raw labels or metrics values.
    return re.sub(r'[^A-Za-z0-9_. -]', '', str(value))[:maximum]


def parse_time(value):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (AttributeError, TypeError, ValueError):
        return 0


def checked_base(value):
    parsed = urlsplit(value)
    if (parsed.scheme != 'http' or parsed.hostname not in {'prometheus', 'prometheus.homelab-monitoring.svc',
                                                          'prometheus.homelab-monitoring.svc.cluster.local', '127.0.0.1'}
            or parsed.username or parsed.password or parsed.path not in {'', '/'} or parsed.query or parsed.fragment):
        raise ValueError('Use the fixed internal Prometheus service or loopback')
    return value.rstrip('/')


def fetch(base, path):
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, request, fp, code, message, headers, new_url):
            raise HTTPError(request.full_url, code, 'Monitoring redirects are not allowed', headers, fp)

    request = Request(base + path, headers={'Accept': 'application/json'})
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=3) as response:
        raw = response.read(1048577)
    if len(raw) > 1048576:
        raise ValueError('Monitoring response exceeds maximum size')
    result = json.loads(raw)
    if result.get('status') != 'success':
        raise ValueError('Monitoring query failed')
    return result['data']


def summary(data, now):
    sources = {}
    for series in data['fresh']['result']:
        key = (label(series['metric'].get('node', 'Unknown host')), label(series['metric'].get('source', 'unknown')))
        sources[key] = {'fresh': series['value'][1] == '1', 'healthy': False}
    for series in data['healthy']['result']:
        key = (label(series['metric'].get('node', 'Unknown host')), label(series['metric'].get('source', 'unknown')))
        if key in sources:
            sources[key]['healthy'] = series['value'][1] == '1'
    targets = data['targets']['activeTargets']
    targets_ok = sum(t.get('health') == 'up' and 0 <= now - parse_time(t.get('lastScrape')) <= 90 for t in targets)
    problems = []
    pending = 0
    for alert in data['alerts']['alerts']:
        labels = alert['labels']
        name = labels.get('alertname', '')
        if not name.startswith('Homelab') or name == 'HomelabMonitoringHeartbeat':
            continue
        node, source = label(labels.get('node', '')), label(labels.get('source', ''))
        # Missing status is added directly below, without waiting for the rule's
        # grace period or displaying a duplicate when the rule becomes firing.
        if name == 'HomelabStatusStale':
            continue
        state = alert.get('state', 'pending')
        if state != 'firing':
            pending += 1
        severity = 'critical' if labels.get('severity') == 'critical' and state == 'firing' else 'warning'
        problems.append({'id': name + ':' + node + ':' + source, 'severity': severity,
                         'state': state, 'title': TITLES.get(name, label(name)),
                         'node': node, 'source': SOURCE_NAMES.get(source, source),
                         'since': parse_time(alert.get('activeAt'))})
    for (node, source), status in sorted(sources.items()):
        if not status['fresh']:
            problems.append({'id': 'stale:' + node + ':' + source, 'severity': 'unknown', 'state': 'unknown',
                             'title': SOURCE_NAMES.get(source, source) + ' status unavailable',
                             'node': node, 'source': SOURCE_NAMES.get(source, source), 'since': 0})
    if targets_ok != len(targets) or not targets:
        problems.append({'id': 'monitoring-targets', 'severity': 'unknown', 'state': 'unknown',
                         'title': 'Some monitoring sources are unreachable or stale', 'node': '', 'source': '', 'since': 0})
    if not sources:
        problems.append({'id': 'monitoring-no-sources', 'severity': 'unknown', 'state': 'unknown',
                         'title': 'No operational status is being received', 'node': '', 'source': '', 'since': 0})
    fresh_count = sum(s['fresh'] for s in sources.values())
    unhealthy = any(s['fresh'] and not s['healthy'] for s in sources.values())
    counts = {severity: sum(p['severity'] == severity for p in problems) for severity in ['critical', 'warning', 'unknown']}
    state = ('critical' if counts['critical'] else 'warning' if counts['warning'] or unhealthy
             else 'unknown' if counts['unknown'] else 'healthy')
    # Alert rules may not yet have evaluated a freshly unhealthy receipt.
    if unhealthy and not counts['warning'] and not counts['critical']:
        problems.append({'id': 'monitoring-fresh-unhealthy', 'severity': 'warning', 'state': 'pending',
                         'title': 'A monitored service reports a problem', 'node': '', 'source': '', 'since': 0})
        counts['warning'] += 1
    problems.sort(key=lambda p: ({'critical': 0, 'warning': 1, 'unknown': 2}[p['severity']], p['node'], p['title']))
    return {'generated_at': now, 'state': state, 'fresh': targets_ok == len(targets) and bool(targets) and fresh_count == len(sources) and bool(sources),
            'counts': counts, 'pending': pending, 'problems': problems,
            'sources': {'fresh': fresh_count, 'total': len(sources)},
            'targets': {'up': targets_ok, 'total': len(targets)},
            'hosts': sorted({node for node, _ in sources}),
            'coverage_note': 'Hosts, VPN, clock, cluster/quorum, selected frontends and backups are monitored. Home Assistant reads this status. General NAS, update/reboot and further service checks remain pending.'}


class State:
    def __init__(self, base):
        self.base = checked_base(base)
        self.lock = threading.Lock()
        self.cached = None
        self.cached_at = 0

    def get(self):
        with self.lock:
            now = time.time()
            if self.cached is not None and now - self.cached_at < 3:
                return self.cached
            try:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    results = dict(zip(QUERIES, pool.map(lambda path: fetch(self.base, path), QUERIES.values())))
                result = summary(results, now)
            except (OSError, ValueError, TypeError, KeyError):
                result = {'generated_at': now, 'state': 'unknown', 'fresh': False,
                          'counts': {'critical': 0, 'warning': 0, 'unknown': 1}, 'pending': 0,
                          'problems': [{'id': 'backend-unavailable', 'severity': 'unknown', 'state': 'unknown',
                                        'title': 'Monitoring unavailable — current system state is unknown', 'node': '', 'source': '', 'since': 0}],
                          'sources': {'fresh': 0, 'total': 0}, 'targets': {'up': 0, 'total': 0}, 'hosts': [],
                          'coverage_note': 'Cannot reach monitoring. This is not an all-clear.'}
            self.cached, self.cached_at = result, time.time()
            return result


def handler(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.path == '/api/status':
                body, mime = json.dumps(state.get()).encode(), 'application/json; charset=utf-8'
            elif self.path in {'/healthz', '/readyz'}:
                body, mime = b'wall-ready\n', 'text/plain; charset=utf-8'
            elif self.path in {'/', '/index.html', '/app.js', '/style.css'}:
                filename = {'/': 'index.html'}.get(self.path, self.path.lstrip('/'))
                body = (STATIC / filename).read_bytes()
                mime = {'index.html': 'text/html', 'app.js': 'text/javascript', 'style.css': 'text/css'}[filename] + '; charset=utf-8'
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'self'")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            self.send_error(405, 'Read-only display')

        do_PUT = do_DELETE = do_PATCH = do_POST

    return Handler


if __name__ == '__main__':
    ThreadingHTTPServer(('0.0.0.0', 8080), handler(State(os.environ.get('PROMETHEUS_URL', 'http://prometheus:9090')))).serve_forever()
