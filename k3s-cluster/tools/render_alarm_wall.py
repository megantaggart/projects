"""Render the code-only read-only alarm wall; no private addresses are needed."""

import json
import re
import sys


def render(image):
    if not re.fullmatch(r'docker\.io/homelab/alarm-wall:[0-9a-f]{16}', image):
        raise ValueError('Use the pre-imported code-hash alarm-wall image')
    namespace = 'homelab-monitoring'
    labels = {'app': 'alarm-wall'}
    metadata = {'name': 'alarm-wall', 'namespace': namespace}
    pod = {
        'automountServiceAccountToken': False,
        'nodeSelector': {'homelab.local/workloads': 'enabled', 'kubernetes.io/arch': 'amd64',
                         'homelab.local/alarm-wall-code': image.rsplit(':', 1)[1]},
        'securityContext': {'runAsNonRoot': True, 'runAsUser': 65534, 'runAsGroup': 65534,
                            'seccompProfile': {'type': 'RuntimeDefault'}},
        'affinity': {'podAntiAffinity': {'requiredDuringSchedulingIgnoredDuringExecution': [
            {'labelSelector': {'matchLabels': labels}, 'topologyKey': 'kubernetes.io/hostname'}]}},
        'containers': [{
            'name': 'alarm-wall', 'image': image, 'imagePullPolicy': 'Never',
            'env': [{'name': 'PROMETHEUS_URL', 'value': 'http://prometheus:9090'}],
            'ports': [{'name': 'http', 'containerPort': 8080}],
            'resources': {'requests': {'cpu': '20m', 'memory': '32Mi'}, 'limits': {'cpu': '300m', 'memory': '128Mi'}},
            'securityContext': {'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True,
                                'capabilities': {'drop': ['ALL']}},
            'readinessProbe': {'httpGet': {'path': '/readyz', 'port': 'http'}, 'periodSeconds': 5},
            'livenessProbe': {'httpGet': {'path': '/healthz', 'port': 'http'}, 'initialDelaySeconds': 10, 'periodSeconds': 15},
        }],
    }
    return {'apiVersion': 'v1', 'kind': 'List', 'items': [
        {'apiVersion': 'apps/v1', 'kind': 'Deployment', 'metadata': metadata,
         'spec': {'replicas': 2, 'selector': {'matchLabels': labels},
                  'strategy': {'type': 'RollingUpdate', 'rollingUpdate': {'maxSurge': 0, 'maxUnavailable': 1}},
                  'template': {'metadata': {'labels': labels}, 'spec': pod}}},
        {'apiVersion': 'v1', 'kind': 'Service', 'metadata': metadata,
         'spec': {'selector': labels, 'ports': [{'name': 'http', 'port': 8080, 'targetPort': 'http'}]}},
        {'apiVersion': 'policy/v1', 'kind': 'PodDisruptionBudget', 'metadata': metadata,
         'spec': {'minAvailable': 1, 'selector': {'matchLabels': labels}}},
        {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy', 'metadata': metadata,
         'spec': {'podSelector': {'matchLabels': labels}, 'policyTypes': ['Ingress', 'Egress'],
                  'ingress': [{'from': [{'podSelector': {}}], 'ports': [{'port': 8080, 'protocol': 'TCP'}]}],
                  'egress': [
                      {'to': [{'podSelector': {'matchLabels': {'app': 'prometheus'}}}],
                       'ports': [{'port': 9090, 'protocol': 'TCP'}]},
                      {'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'kube-system'}},
                               'podSelector': {'matchLabels': {'k8s-app': 'kube-dns'}}}],
                       'ports': [{'port': 53, 'protocol': protocol} for protocol in ['UDP', 'TCP']]},
                  ]}},
    ]}


if __name__ == '__main__':
    print(json.dumps(render(json.load(sys.stdin)['image'])))
