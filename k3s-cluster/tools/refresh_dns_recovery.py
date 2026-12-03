"""Bounded DNS recovery refresh: read hosts, publish exact bytes only on NAS.

Does not change live hosts, initial cluster-init plans, or opaque node archives.
All NAS writes use the pinned descriptor guard used by the cluster backup tool.
"""
import json
from pathlib import Path

from private_admin_input import read_request
import rollout_host_vpn as ctl
import ssh_admin


COLLECT = r'''
import json,sys,os,stat,base64,hashlib,socket,subprocess
from pathlib import Path
p=json.load(sys.stdin);folder=Path('/var/lib/rancher/k3s/server/manifests');files={}
for name in ['coredns.yaml.skip','homelab-coredns-config.yaml','coredns.yaml']:
 path=folder/name;fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
 with os.fdopen(fd,'rb') as source:
  st=os.fstat(source.fileno());assert stat.S_ISREG(st.st_mode) and st.st_uid==0
  content=source.read(2_000_001);assert len(content)<=2_000_000
 files[name]={'base64':base64.b64encode(content).decode(),'sha256':hashlib.sha256(content).hexdigest(),'mode':stat.S_IMODE(st.st_mode)}
result={'node':socket.gethostname().split('.')[0],'files':files,'version':subprocess.run(['k3s','--version'],capture_output=True,text=True,check=True).stdout.splitlines()[0]}
if p.get('resources'):
 resources={}
 for kind,name in [('deployment','coredns'),('hpa','coredns-ha'),('pdb','coredns-ha'),('configmap','coredns')]:
  resources[kind]=json.loads(subprocess.run(['k3s','kubectl','--request-timeout=5s','-n','kube-system','get',kind,name,'-o','json'],capture_output=True,text=True,check=True).stdout)
 result['resources']=resources
print(json.dumps(result))
'''

PUBLISH = r'''
import json,sys,os,hashlib,base64,datetime,re
from pathlib import Path
p=json.load(sys.stdin);ns={'__name__':'dns_backup_guard'};exec(compile(p['fd_helper'],'<nas-fd-guard>','exec'),ns)
root='/mnt/nas/Health/health-monitor';parts=['review','infrastructure','k3s','dns-recovery']
records=p['records'];assert len(records)==3
nodes={record['node'] for record in records};assert nodes=={'k3s-cp-01','k3s-cp-02','k3s-cp-03'}
assert len({record['version'] for record in records})==1
decoded={};managed_hashes=set()
for record in records:
 assert set(record['files'])=={'coredns.yaml.skip','homelab-coredns-config.yaml','coredns.yaml'}
 decoded[record['node']]={}
 for name,item in record['files'].items():
  data=base64.b64decode(item['base64'],validate=True);assert hashlib.sha256(data).hexdigest()==item['sha256']
  decoded[record['node']][name]=data
 managed_hashes.add(record['files']['homelab-coredns-config.yaml']['sha256'])
assert len(managed_hashes)==1
first=next(record for record in records if record['node']=='k3s-cp-01')
resources=first['resources'];managed=decoded[first['node']]['homelab-coredns-config.yaml']
manifest=json.loads(managed);assert manifest['kind']=='ConfigMap' and manifest['metadata']['name']=='coredns'
assert manifest['data']['Corefile']==resources['configmap']['data']['Corefile']
vendor=decoded[first['node']]['coredns.yaml'];lines={line.strip() for line in vendor.decode().splitlines()}
required={'ServiceAccount','ClusterRole','ClusterRoleBinding','Service','Deployment','ConfigMap'}
assert all('kind: '+kind in lines for kind in required),'Complete vendor bootstrap resources are required'
index=[]
for record in records:
 fd=ns['open_destination'](root,[*parts,record['node']])
 try:
  saved={name:ns['atomic_write'](fd,name,[data]) for name,data in decoded[record['node']].items()}
  ns['atomic_write'](fd,'file-metadata.json',[json.dumps({'node':record['node'],'version':record['version'],'files':record['files']},indent=2).encode()])
 finally:os.close(fd)
 index.append({'node':record['node'],'files':saved})
fd=ns['open_destination'](root,parts)
try:
 ns['atomic_write'](fd,'managed-coredns-config.json',[managed])
 ns['atomic_write'](fd,'vendor-coredns.yaml',[vendor])
 for key in ['deployment','hpa','pdb']:
  ns['atomic_write'](fd,key+'.json',[json.dumps(resources[key],indent=2).encode()])
 ns['atomic_write'](fd,'resource-specs.json',[json.dumps({key:resources[key]['spec'] for key in ['deployment','hpa','pdb']},indent=2).encode()])
 ns['atomic_write'](fd,'archive-index.json',[json.dumps({'created_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'servers':index,'vendor_version':first['version'],'vendor_resource_kinds':sorted(required)},indent=2).encode()])
finally:os.close(fd)
note={'schema_version':1,'created_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),
 'canonical_managed_manifest':'dns-recovery/managed-coredns-config.json','complete_vendor_bootstrap':'dns-recovery/vendor-coredns.yaml',
 'exact_voter_files':'dns-recovery/<node>/{coredns.yaml.skip,homelab-coredns-config.yaml,coredns.yaml}',
 'availability_spec_backups':['dns-recovery/deployment.json','dns-recovery/hpa.json','dns-recovery/pdb.json'],
 'required_payload_field':'managed_coredns_manifest',
 'replacement_or_etcd_restore':{'precondition':'Verify the existing/restored datastore already contains the CoreDNS ServiceAccount, RBAC, Service and Deployment resources.',
 'steps':['Validate current proxy LAN addresses and pinned K3s/CoreDNS compatibility.','Stage coredns.yaml.skip and the identical managed ConfigMap addon BEFORE the replacement voter first starts K3s.','Pass canonical managed-coredns-config.json as managed_coredns_manifest to k3s_node.py.','Verify DNS resources, two replicas on distinct CPU hosts, PDB, error failover and clocks after join.']},
 'full_fresh_cluster_without_etcd_restore':{'warning':'A CM-only skip/bootstrap leaves DNS absent in an empty datastore.',
 'steps':['Stage the skip marker before K3s starts.','Install the complete compatible vendor ServiceAccount, RBAC, Service and Deployment bootstrap resources BEFORE applying the managed Corefile ConfigMap.','If applying the full archived vendor YAML, apply it first and the canonical managed ConfigMap last, so the vendor default Corefile cannot replace the guarded forward policy.','Restore/review the archived Deployment, HPA and PDB specifications, including required anti-affinity and minimum two replicas.','Do not blindly reuse initial cluster-init seed plans with a CM-only skip modification.']},
 'initial_install_plan_modified':False,'opaque_node_configuration_archive_modified':False,
 'replay_payload_changes':0,
 'plan_policy':'No clearly identified replacement-specific payload was changed; this canonical reference is the recovery entry point.'}
fd=ns['open_destination'](root,['review','infrastructure','k3s'])
try:ns['atomic_write'](fd,'dns-recovery.json',[json.dumps(note,indent=2).encode()])
finally:os.close(fd)
print(json.dumps({'server_count':len(records),'exact_server_files':sum(len(value) for value in decoded.values()),
 'canonical_managed_manifest_saved':True,'complete_vendor_bootstrap_saved':True,'availability_specs_saved':3,
 'initial_cluster_init_plans_modified':False,'replacement_payloads_modified':0,'dns_recovery_reference_saved':True}))
'''


def main():
    request=read_request();records=[]
    for i,server in enumerate(request['servers']):
        result=ssh_admin.run(server['host'],COLLECT,{'resources':i==0},password=server.get('ssh_password'),timeout=45)
        if result['returncode']:raise RuntimeError('Read-only DNS collection failed')
        records.append(json.loads(result['stdout']))
    payload={'records':records,'fd_helper':(Path(__file__).parent/'backup_k3s.py').read_text()}
    outcome=ctl.ssh_python('agent.home.arpa',PUBLISH,payload,timeout=45)
    print(json.dumps(outcome),flush=True)


if __name__=='__main__':main()
