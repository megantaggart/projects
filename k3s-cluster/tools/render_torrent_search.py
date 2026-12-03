"""Render the stateless browser/Tor pair from private, inspected settings.

Real launchers, images and configuration are private inputs retained on NAS.
No qBittorrent state, NAS mount, credentials or service-account token is used.
"""
import hashlib
import json
from pathlib import PurePosixPath
import re
from urllib.parse import urlsplit


NAMESPACE = 'homelab-download-search'
APP = {'app.kubernetes.io/name': 'torrent-search'}


def image(value):
    if not re.fullmatch(r'homelab/[a-z0-9._/-]+:sha256-[0-9a-f]{64}', value):
        raise ValueError('Use an inspected pre-imported content-addressed image')
    return value


def private_home(value):
    path = PurePosixPath(value)
    if (not path.is_absolute() or '..' in path.parts or str(path) != value
            or value == '/' or path.parts[1] in {'proc', 'sys', 'dev', 'etc', 'run'}):
        raise ValueError('Use the retained unprivileged browser home')
    return value


def render(settings):
    namespace = settings.get('namespace', NAMESPACE)
    if not re.fullmatch(r'homelab-download-search(?:-test-[0-9a-f]{8,16})?', namespace):
        raise ValueError('Unexpected addon namespace')
    nodes = settings['eligible_nodes']
    replicas = settings.get('replicas', 1)
    if (not nodes or len(nodes) != len(set(nodes)) or any(not re.fullmatch(r'k3s-[a-z0-9-]+', n) for n in nodes)
            or type(replicas) is not int or not 1 <= replicas <= min(len(nodes), 3)):
        raise ValueError('Inspect image-ready hosts before scheduling addons')
    definitions = {x['role']: x for x in settings['definitions']}
    if set(definitions) != {'search-browser', 'search-tor'}:
        raise ValueError('Keep the browser and Tor together')
    browser = definitions['search-browser']; tor = definitions['search-tor']
    environment = dict(browser.get('environment', {}))
    if (set(environment) - {'HOME', 'HOST', 'PORT', 'PROXY_URL', 'LOG_HTML', 'LOG_LEVEL', 'TZ'}
            or any(not isinstance(v, str) or '\x00' in v for v in environment.values())
            or tor.get('environment', {})):
        raise ValueError('Only inspected nonsecret addon environment is accepted')
    port = int(environment['PORT'])
    proxy = urlsplit(environment['PROXY_URL'])
    if (proxy.scheme not in {'socks5', 'socks5h'} or proxy.hostname not in {'127.0.0.1', 'localhost'}
            or proxy.username or proxy.password or proxy.path not in {'', '/'} or proxy.query or proxy.fragment):
        raise ValueError('Retain the colocated localhost Tor proxy')
    socks = proxy.port
    if not socks or port == socks or any(not 1024 <= p <= 65535 for p in [port, socks]):
        raise ValueError('Use inspected unprivileged addon ports')
    home = private_home(environment.get('HOME', '/tmp'))
    environment.update(HOST='0.0.0.0', LOG_HTML='false')
    launchers = settings['launchers']
    if set(launchers) != {'browser.py', 'tor.sh'} or any(not isinstance(v, str) or len(v) > 65536 for v in launchers.values()):
        raise ValueError('Provide the reviewed versioned launchers')
    codehash = hashlib.sha256(json.dumps(launchers, sort_keys=True).encode()).hexdigest()
    cm_name = 'torrent-search-launchers-' + codehash[:16]
    def meta(name):
        return {'name': name, 'namespace': namespace}
    def security(d):
        if any(type(d[k]) is not int or not 1 <= d[k] <= 65535 for k in ['uid', 'gid']):
            raise ValueError('Preserve inspected nonroot identities')
        return {'runAsUser': d['uid'], 'runAsGroup': d['gid'], 'runAsNonRoot': True,
                'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}}
    init, containers = [], []
    for role, definition in [('browser', browser), ('tor', tor)]:
        tmp = role + '-tmp'
        directories = ['/scratch/' + tmp]
        mounts = [{'name': 'scratch', 'mountPath': '/tmp', 'subPath': tmp},
                  {'name': 'launchers', 'mountPath': '/homelab', 'readOnly': True}]
        if role == 'browser' and home != '/tmp':
            if home.startswith('/tmp/'):
                directories.append('/scratch/' + tmp + home[4:])
            else:
                directories.append('/scratch/browser-home')
                mounts.append({'name': 'scratch', 'mountPath': home, 'subPath': 'browser-home'})
        init.append({'name': 'prepare-' + role, 'image': image(definition['image']), 'imagePullPolicy': 'Never',
                     'command': ['/bin/sh', '-ec', 'mkdir -p "$@"', 'prepare', *directories],
                     'securityContext': {**security(definition), 'readOnlyRootFilesystem': True},
                     'volumeMounts': [{'name': 'scratch', 'mountPath': '/scratch'}],
                     'resources': {'requests': {'cpu': '10m', 'memory': '16Mi'}, 'limits': {'cpu': '200m', 'memory': '64Mi'}}})
        if role == 'browser':
            mounts.append({'name': 'browser-shm', 'mountPath': '/dev/shm'})
        app_port = port if role == 'browser' else socks
        container = {'name': role, 'image': image(definition['image']), 'imagePullPolicy': 'Never',
                     'command': (['/usr/bin/dumb-init', '--', 'python3', '-u', '/homelab/browser.py'] if role == 'browser'
                                 else ['/bin/sh', '/homelab/tor.sh']),
                     'env': [{'name': k, 'value': v} for k, v in sorted(environment.items())] if role == 'browser'
                            else [{'name': 'HOMELAB_TOR_SOCKS_LISTEN', 'value': '0.0.0.0:' + str(socks)}],
                     'securityContext': security(definition), 'volumeMounts': mounts,
                     'ports': [{'name': 'http' if role == 'browser' else 'socks', 'containerPort': app_port}],
                     'resources': {'requests': {'cpu': '100m' if role == 'browser' else '25m', 'memory': '384Mi' if role == 'browser' else '64Mi'},
                                   'limits': {'cpu': '1500m' if role == 'browser' else '500m', 'memory': '2Gi' if role == 'browser' else '384Mi'}}}
        check = {'httpGet': {'path': '/health', 'port': 'http'}} if role == 'browser' else {'tcpSocket': {'port': 'socks'}}
        container.update(startupProbe={**check, 'periodSeconds': 5, 'failureThreshold': 60},
                         readinessProbe={**check, 'periodSeconds': 10, 'timeoutSeconds': 3},
                         livenessProbe={**check, 'periodSeconds': 30, 'failureThreshold': 4, 'timeoutSeconds': 5})
        containers.append(container)
    pod = {'automountServiceAccountToken': False, 'hostNetwork': False,
           'dnsPolicy': 'ClusterFirst', 'dnsConfig': {'options': [{'name': 'ndots', 'value': '1'}]},
           'nodeSelector': {'homelab.local/workloads': 'enabled', 'kubernetes.io/arch': 'amd64'},
           'securityContext': {'fsGroup': 1000, 'fsGroupChangePolicy': 'OnRootMismatch', 'seccompProfile': {'type': 'RuntimeDefault'}},
           'affinity': {'nodeAffinity': {'requiredDuringSchedulingIgnoredDuringExecution': {'nodeSelectorTerms': [
               {'matchFields': [{'key': 'metadata.name', 'operator': 'In', 'values': nodes}]}]}},
               'podAntiAffinity': {'requiredDuringSchedulingIgnoredDuringExecution': [{'labelSelector': {'matchLabels': APP}, 'topologyKey': 'kubernetes.io/hostname'}]}},
           'terminationGracePeriodSeconds': 30, 'initContainers': init, 'containers': containers,
           'volumes': [{'name': 'launchers', 'configMap': {'name': cm_name}},
                       {'name': 'scratch', 'emptyDir': {'sizeLimit': '1Gi'}},
                       {'name': 'browser-shm', 'emptyDir': {'medium': 'Memory', 'sizeLimit': '256Mi'}}]}
    ports = [{'name': 'http', 'port': port, 'targetPort': 'http'}, {'name': 'socks', 'port': socks, 'targetPort': 'socks'}]
    return {'apiVersion': 'v1', 'kind': 'List', 'items': [
        {'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': namespace}},
        {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': meta(cm_name), 'immutable': True, 'data': launchers},
        {'apiVersion': 'apps/v1', 'kind': 'Deployment', 'metadata': meta('torrent-search'),
         'spec': {'replicas': replicas, 'strategy': {'type': 'RollingUpdate', 'rollingUpdate': {'maxSurge': 0, 'maxUnavailable': 1}},
                  'selector': {'matchLabels': APP}, 'template': {'metadata': {'labels': APP, 'annotations': {'homelab.local/launcher-sha256': codehash}}, 'spec': pod}}},
        {'apiVersion': 'v1', 'kind': 'Service', 'metadata': meta('torrent-search'), 'spec': {'selector': APP, 'ports': ports}},
        {'apiVersion': 'policy/v1', 'kind': 'PodDisruptionBudget', 'metadata': meta('torrent-search'),
         'spec': {'minAvailable': 1 if replicas > 1 else 0, 'selector': {'matchLabels': APP}}},
        {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy', 'metadata': meta('torrent-search'),
         'spec': {'podSelector': {'matchLabels': APP}, 'policyTypes': ['Ingress', 'Egress'],
                  'ingress': [{'from': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'homelab-downloads'}},
                                        'podSelector': {'matchLabels': {'app.kubernetes.io/name': 'qbittorrent'}}}],
                               'ports': [{'protocol': 'TCP', 'port': p} for p in [port, socks]]}],
                  'egress': [{'to': [{'ipBlock': {'cidr': '0.0.0.0/0', 'except': ['10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8', '169.254.0.0/16', '224.0.0.0/4', '240.0.0.0/4']}}]},
                             {'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'kube-system'}}, 'podSelector': {'matchLabels': {'k8s-app': 'kube-dns'}}}],
                              'ports': [{'protocol': p, 'port': 53} for p in ['UDP', 'TCP']]}]}},
    ]}


if __name__ == '__main__':
    import sys
    print(json.dumps(render(json.load(sys.stdin))))
