"""Restart one voter service to verify owned DNS survives packaged regeneration.

No host reboot, Kodi restart, node-role change, or DNS pod rollout is requested.
Run on the Kodi voter after the three-server ownership files are installed.
"""
import hashlib
import json
from pathlib import Path
import socket
import struct
import subprocess
import time


def run(args,timeout=15,check=True):
    return subprocess.run(args,capture_output=True,text=True,timeout=timeout,check=check)


def api(args):
    return json.loads(run(['k3s','kubectl','--request-timeout=5s',*args]).stdout)


def snapshot():
    cm=api(['-n','kube-system','get','configmap','coredns','-o','json'])
    pods=api(['-n','kube-system','get','pods','-l','k8s-app=kube-dns','-o','json'])['items']
    specs={}
    for kind,name in [('deployment','coredns'),('hpa','coredns-ha'),('pdb','coredns-ha')]:
        specs[kind]=api(['-n','kube-system','get',kind,name,'-o','json'])['spec']
    return {'corefile':cm['data']['Corefile'],'pods':pods,'specs':specs}


def ready_peers():
    nodes=api(['get','nodes','-o','json'])['items'];local=socket.gethostname().split('.')[0]
    peers=[node for node in nodes if node['metadata']['name']!=local and
           any(c['type']=='EtcdIsVoter' and c['status']=='True' for c in node['status']['conditions'])]
    if len(peers)!=2:return False
    addresses=[]
    for node in peers:
        address=next(item['address'] for item in node['status']['addresses'] if item['type']=='InternalIP' and ':' not in item['address'])
        addresses.append(address)
        result=run(['k3s','kubectl','--server=https://'+address+':6443','--request-timeout=5s','get','--raw=/readyz'],check=False)
        if result.returncode or result.stdout.strip()!='ok':return False
    return len(set(addresses))==2


def dns(ip,name):
    question=struct.pack('!HHHHHH',12345,0x100,1,0,0,0)+b''.join(bytes([len(part)])+part.encode() for part in name.split('.'))+b'\0'+struct.pack('!HH',1,1)
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as stream:
        stream.settimeout(5);stream.sendto(question,(ip,53));data,_=stream.recvfrom(4096)
    header=struct.unpack('!HHHHHH',data[:12]);return header[0]==12345 and header[1]&15==0 and header[3]>0


def kodi_pids():
    found=[]
    for path in Path('/proc').glob('[0-9]*/comm'):
        try:
            if path.read_text().strip() in {'kodi','kodi.bin','kodi-gbm'}:found.append(path.parent.name)
        except OSError:pass
    return sorted(found)


def main():
    assert socket.gethostname().split('.')[0]=='k3s-cp-02'
    assert ready_peers()
    folder=Path('/var/lib/rancher/k3s/server/manifests')
    assert (folder/'coredns.yaml.skip').is_file()
    managed=(folder/'homelab-coredns-config.yaml').read_bytes()
    before=snapshot();assert json.loads(managed)['data']['Corefile']==before['corefile']
    packaged_before=(folder/'coredns.yaml').stat().st_mtime_ns
    kodi_before=kodi_pids();assert kodi_before
    run(['systemctl','restart','k3s.service'],timeout=150)
    for _ in range(35):
        try:
            nodes=api(['get','nodes','-o','json'])['items']
            ready=sum(any(c['type']=='Ready' and c['status']=='True' for c in n['status']['conditions']) for n in nodes)
            voters=sum(any(c['type']=='EtcdIsVoter' and c['status']=='True' for c in n['status']['conditions']) for n in nodes)
            if ready==5 and voters==3:break
        except Exception:pass
        time.sleep(2)
    after=snapshot()
    prior={pod['metadata']['uid']:sum(c['restartCount'] for c in pod['status']['containerStatuses']) for pod in before['pods']}
    current={pod['metadata']['uid']:sum(c['restartCount'] for c in pod['status']['containerStatuses']) for pod in after['pods']}
    queries=all(dns(pod['status']['podIP'],name) for pod in after['pods'] for name in ['example.com','k3s-cp-01.home.arpa','kubernetes.default.svc.cluster.local'])
    addon=api(['-n','kube-system','get','addon','homelab-coredns-config','-o','json'])
    with socket.create_connection(('127.0.0.1',8080),timeout=5):kodi_api=True
    report={'other_two_voters_healthy_before_restart':True,'k3s_service_restart_only':True,
       'ready_nodes':ready,'voters':voters,'corefile_unchanged':before['corefile']==after['corefile'],
       'managed_manifest_unchanged':managed==(folder/'homelab-coredns-config.yaml').read_bytes(),
       'packaged_manifest_rewritten':(folder/'coredns.yaml').stat().st_mtime_ns>packaged_before,
       'dns_pod_ids_restarts_unchanged':prior==current,'deployment_hpa_pdb_specs_unchanged':before['specs']==after['specs'],
       'public_home_cluster_dns_queries_passed':queries,'kodi_processes_unchanged':kodi_before==kodi_pids(),'kodi_api_available':kodi_api,
       'managed_addon_present':True,'addon_conditions':[{'type':c['type'],'status':c['status']} for c in addon.get('status',{}).get('conditions',[])]}
    report['passed']=all(report[k] for k in ['corefile_unchanged','managed_manifest_unchanged','packaged_manifest_rewritten','dns_pod_ids_restarts_unchanged','deployment_hpa_pdb_specs_unchanged','public_home_cluster_dns_queries_passed','kodi_processes_unchanged','kodi_api_available']) and ready==5 and voters==3
    print(json.dumps(report))


if __name__=='__main__':main()
