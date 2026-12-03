"""Read-only verification of the intended DNS availability configuration."""
import json
import subprocess


def get(kind,name=None,namespace=True):
    args=['k3s','kubectl','--request-timeout=5s']
    if namespace:args+=['-n','kube-system']
    args+=['get',kind]
    if name:args+=[name]
    args+=['-o','json']
    return json.loads(subprocess.run(args,capture_output=True,text=True,timeout=10,check=True).stdout)


deployment=get('deployment','coredns')
affinity=deployment['spec']['template']['spec'].get('affinity',{}).get('podAntiAffinity',{}).get('requiredDuringSchedulingIgnoredDuringExecution',[])
required=any(rule.get('topologyKey')=='kubernetes.io/hostname' and rule.get('labelSelector',{}).get('matchLabels',{}).get('k8s-app')=='kube-dns' for rule in affinity)
nodes=get('nodes',namespace=False)['items']
cpus={node['metadata']['name'] for node in nodes if node['metadata'].get('labels',{}).get('homelab.local/workloads')=='enabled'}
pods=get('pods')['items']
dns=[pod for pod in pods if pod['metadata'].get('labels',{}).get('k8s-app')=='kube-dns' and
     any(c['type']=='Ready' and c['status']=='True' for c in pod['status'].get('conditions',[]))]
hosts={pod['spec']['nodeName'] for pod in dns}
hpa=get('hpa','coredns-ha');pdb=get('pdb','coredns-ha')
print(json.dumps({'required_anti_affinity':required,'ready_dns_pods':len(dns),
                  'distinct_hosts':len(hosts),'all_dns_hosts_application_eligible':hosts<=cpus,
                  'hpa_min_replicas':hpa['spec']['minReplicas'],'pdb_min_available':pdb['spec']['minAvailable']}))
