"""Bounded synthetic worker pod/network-policy acceptance; receipts NAS-only."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid


def main():
    assert os.geteuid() == 0
    settings = json.load(sys.stdin)
    worker, client = settings['worker'], settings['client_node']
    assert re.fullmatch(r'k3s-(?:worker|gpu)-[0-9]{2}', worker) and worker != client
    helper = {'__name__': 'pinned_acceptance_receipt'}
    exec(settings['nas_helper'], helper)
    fd = helper['open_destination']('/mnt/nas/Health/health-monitor',
                                   ['review', 'infrastructure', 'vpn', worker])
    namespace = 'homelab-worker-check-' + uuid.uuid4().hex[:10]
    report = {'namespace': namespace, 'operations': []}
    summary = {'network_accepted': False, 'synthetic_namespace_removed': False}

    def kubectl(*arguments, document=None, timeout=45, check=True):
        result = subprocess.run(['k3s', 'kubectl', '--request-timeout=15s', *arguments],
                                input=json.dumps(document) if document is not None else None,
                                capture_output=True, text=True, timeout=timeout)
        report['operations'].append({'arguments': arguments, 'code': result.returncode,
                                     'stdout': result.stdout, 'stderr': result.stderr})
        if check and result.returncode:
            raise RuntimeError('Synthetic worker network action failed')
        return result

    def pod(name, node, server):
        command = ['sh', '-c', "printf 'worker-ok' >/www/index.html; exec httpd -f -p 8080 -h /www"] if server else ['sleep', '600']
        return {'apiVersion': 'v1', 'kind': 'Pod', 'metadata': {'name': name, 'namespace': namespace,
                'labels': {'app': 'worker-check-' + name}}, 'spec': {
            'nodeName': node, 'automountServiceAccountToken': False, 'restartPolicy': 'Never',
            'tolerations': [{'key': 'homelab.local/commissioning', 'operator': 'Exists', 'effect': 'NoSchedule'}],
            'securityContext': {'runAsNonRoot': True, 'runAsUser': 65534, 'runAsGroup': 65534,
                                'fsGroup': 65534, 'seccompProfile': {'type': 'RuntimeDefault'}},
            'containers': [{'name': 'check', 'image': 'docker.io/library/busybox:1.36.1', 'command': command,
                'resources': {'requests': {'cpu': '10m', 'memory': '16Mi'}, 'limits': {'cpu': '100m', 'memory': '32Mi'}},
                'securityContext': {'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True,
                                    'capabilities': {'drop': ['ALL']}},
                'volumeMounts': [{'name': 'www', 'mountPath': '/www'}]}],
            'volumes': [{'name': 'www', 'emptyDir': {'sizeLimit': '1Mi'}}]}}

    created = False
    try:
        kubectl('create', '-f', '-', document={'apiVersion': 'v1', 'kind': 'Namespace',
                'metadata': {'name': namespace, 'labels': {'pod-security.kubernetes.io/enforce': 'restricted',
                                                         'homelab.local/owner': 'worker-acceptance'}}})
        created = True
        for item in (pod('server', worker, True), pod('client', client, False)):
            kubectl('create', '-f', '-', document=item)
        kubectl('wait', '-n', namespace, '--for=condition=Ready', 'pod/server', 'pod/client', '--timeout=120s', timeout=135)
        kubectl('create', '-f', '-', document={'apiVersion': 'v1', 'kind': 'Service',
                'metadata': {'name': 'worker-http', 'namespace': namespace}, 'spec': {
                'selector': {'app': 'worker-check-server'}, 'ports': [{'port': 8080, 'targetPort': 8080}]}})
        dns = kubectl('exec', '-n', namespace, 'server', '--', 'nslookup', 'kubernetes.default.svc.cluster.local')
        http = kubectl('exec', '-n', namespace, 'client', '--', 'wget', '-q', '-T', '8', '-O', '-',
                       'http://worker-http:8080')
        assert http.stdout.strip() == 'worker-ok'
        destination = 'http://1.1.1.1/cdn-cgi/trace'
        internet = kubectl('exec', '-n', namespace, 'server', '--', 'wget', '-q', '-T', '8', '-O', '/dev/null', destination)
        kubectl('create', '-f', '-', document={'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy',
                'metadata': {'name': 'deny-check-egress', 'namespace': namespace}, 'spec': {
                    'podSelector': {'matchLabels': {'app': 'worker-check-server'}}, 'policyTypes': ['Egress'], 'egress': []}})
        time.sleep(1)
        denied = kubectl('exec', '-n', namespace, 'server', '--', 'wget', '-q', '-T', '5', '-O', '/dev/null', destination, check=False)
        assert denied.returncode != 0
        kubectl('delete', 'networkpolicy', 'deny-check-egress', '-n', namespace)
        time.sleep(1)
        recovered = kubectl('exec', '-n', namespace, 'server', '--', 'wget', '-q', '-T', '8', '-O', '/dev/null', destination)
        summary.update(network_accepted=True, cluster_dns=True, cross_node_service_http=True,
                       pod_vpn_internet=True, network_policy_blocks_egress=True, policy_removal_recovers=True)
    except Exception as error:
        report.update(error_type=type(error).__name__, error=str(error))
        summary['failure_type'] = type(error).__name__
    finally:
        if created:
            removed = kubectl('delete', 'namespace', namespace, '--wait=true', '--timeout=45s', timeout=60, check=False)
            summary['synthetic_namespace_removed'] = removed.returncode == 0
        report['summary'] = summary
        helper['atomic_write'](fd, worker+'-pod-network-acceptance.json', [json.dumps(report, indent=2).encode()])
        os.close(fd)
    print(json.dumps(summary))


if __name__ == '__main__':
    main()
