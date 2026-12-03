"""Isolated startup-guard acceptance using only mount metadata and an exit sentinel.

Run as root on an existing API/NAS-capable observer. Private stdin supplies the
exact renderer guard, its hash, candidate namespace and approved target node.
No application state, credentials, downloaded files or global mounts are read.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid


def command(args, **kwargs):
    return subprocess.run(['k3s', 'kubectl', *args], capture_output=True, text=True, timeout=100, **kwargs)


def main():
    request = json.load(sys.stdin)
    if os.geteuid() != 0 or hashlib.sha256(request['guard'].encode()).hexdigest() != request['guard_sha256']:
        raise ValueError('Root and the exact reviewed guard are required')
    sys.dont_write_bytecode = True
    sys.path.insert(0, '/usr/local/libexec/homelab-app-state')
    from service_state import NASStore
    deployment = json.loads(command(['-n', request['candidate_namespace'], 'get', 'deployment', 'qbittorrent', '-o', 'json'], check=True).stdout)
    spec = deployment['spec']['template']['spec']
    application = next(item for item in spec['containers'] if item['name'] == 'qbittorrent')
    download = next(item for item in application['volumeMounts'] if item['mountPath'] == '/downloads')
    path = next(item['hostPath']['path'] for item in spec['volumes'] if item['name'] == download['name'])
    if not Path(path).is_absolute() or '..' in Path(path).parts:
        raise ValueError('Expected an existing approved absolute download mount')
    namespace = 'homelab-nas-guard-proof-' + uuid.uuid4().hex[:12]
    assert command(['get', 'namespace', namespace]).returncode != 0
    label = {'homelab.local/owned-test': 'nas-startup-guard'}
    classifier = r'''awk '$5 == "/downloads" { for(i=1;i<=NF;i++) if($i=="-") print $(i+1) }' /proc/self/mountinfo
exec /bin/sh -ec "$1" nas-guard /bin/sh -c 'exit 0'
'''
    def pod(name, volume):
        return {'apiVersion': 'v1', 'kind': 'Pod', 'metadata': {'name': name, 'namespace': namespace, 'labels': label},
                'spec': {'nodeName': request['node'], 'automountServiceAccountToken': False, 'enableServiceLinks': False,
                         'restartPolicy': 'Never', 'terminationGracePeriodSeconds': 10,
                         'securityContext': {'runAsNonRoot': True, 'runAsUser': 1000, 'runAsGroup': 1000,
                                             'seccompProfile': {'type': 'RuntimeDefault'}},
                         'containers': [{'name': 'sentinel', 'image': application['image'], 'imagePullPolicy': 'Never',
                                         'command': ['/bin/sh', '-ec', classifier, 'classify', request['guard']],
                                         'securityContext': {'readOnlyRootFilesystem': True, 'allowPrivilegeEscalation': False,
                                                             'capabilities': {'drop': ['ALL']}},
                                         'resources': {'requests': {'cpu': '10m', 'memory': '16Mi'},
                                                       'limits': {'cpu': '100m', 'memory': '64Mi'}},
                                         'volumeMounts': [{'name': 'downloads', 'mountPath': '/downloads', 'readOnly': True}]}],
                         'volumes': [{'name': 'downloads', **volume}]}}
    objects = [
        {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy', 'metadata': {'name': 'deny-all', 'namespace': namespace},
         'spec': {'podSelector': {}, 'policyTypes': ['Ingress', 'Egress'], 'ingress': [], 'egress': []}},
        pod('local-empty-directory', {'emptyDir': {}}),
        pod('approved-readonly-network', {'hostPath': {'path': path, 'type': 'Directory'}}),
    ]
    proof = {'guard_sha256': request['guard_sha256'], 'namespace': namespace, 'node': request['node'],
             'image': application['image'], 'approved_download_host_path': path, 'network_denied': True,
             'no_serviceaccount_token': True, 'no_application_or_file_reads': True, 'actual_nas_outage_tested': False}
    created = False
    with NASStore(request['nas_root'], 'review/infrastructure/qbittorrent') as store:
        store.write_json('nas-startup-guard-before.json', {'proof': proof, 'objects': objects})
        try:
            command(['apply', '-f', '-'], input=json.dumps({'apiVersion': 'v1', 'kind': 'Namespace',
                    'metadata': {'name': namespace, 'labels': label}}), check=True)
            created = True
            command(['apply', '-f', '-'], input=json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': objects}), check=True)
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                pods = json.loads(command(['-n', namespace, 'get', 'pods', '-o', 'json'], check=True).stdout)['items']
                terminated = {item['metadata']['name']: item['status'].get('containerStatuses', [{}])[0].get('state', {}).get('terminated') for item in pods}
                if len(terminated) == 2 and all(terminated.values()):
                    break
                time.sleep(1)
            else:
                raise RuntimeError('Owned guard probes did not complete')
            cases = {}
            for name, state in terminated.items():
                filesystem = command(['-n', namespace, 'logs', name], check=True).stdout.strip()
                if filesystem not in {'cifs', 'nfs', 'nfs4', 'ext4', 'xfs', 'btrfs', 'tmpfs', 'overlay'}:
                    raise RuntimeError('Unexpected mount metadata class')
                cases[name] = {'filesystem': filesystem, 'exit_code': state['exitCode']}
            assert cases['local-empty-directory']['exit_code'] == 78
            assert cases['local-empty-directory']['filesystem'] not in {'cifs', 'nfs', 'nfs4'}
            assert cases['approved-readonly-network']['exit_code'] == 0
            assert cases['approved-readonly-network']['filesystem'] in {'cifs', 'nfs', 'nfs4'}
            proof.update({'accepted': True, 'cases': cases, 'local_fallback_rejected_before_sentinel': True,
                          'approved_readonly_mount_passed_sentinel': True})
        except BaseException as error:
            proof.update({'accepted': False, 'error_type': type(error).__name__})
        finally:
            cleanup = command(['delete', 'namespace', namespace, '--wait=true', '--timeout=90s']) if created else None
            proof['owned_namespace_removed'] = cleanup is None or cleanup.returncode == 0
            store.write_json('nas-startup-guard-acceptance.json', proof)
        if not proof.get('accepted') or not proof['owned_namespace_removed']:
            raise RuntimeError('NAS startup guard acceptance did not pass; evidence stays on NAS')
        print(json.dumps({'accepted': True, 'local_fallback_exit': 78,
                          'readonly_network_exit': 0, 'filesystem_classes': {k: v['filesystem'] for k, v in proof['cases'].items()},
                          'owned_namespace_removed': True, 'no_actual_nas_outage': True}))


if __name__ == '__main__': main()
