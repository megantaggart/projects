"""Read-only interrupted-migration audit; detailed evidence stays on NAS."""
import datetime
import json
from pathlib import Path
from private_admin_input import read_request
from qbittorrent_handover_private import ARCHIVE
from rollout_host_vpn import ssh_python
import ssh_admin

HOST = '''import json,sys,subprocess,time
from pathlib import Path
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
p=json.load(sys.stdin)
def run(args):
 r=subprocess.run(args,capture_output=True,text=True,timeout=25)
 if r.returncode:raise RuntimeError('Interrupted downloader audit failed')
 return r.stdout
with NASStore(p['nas_root'],'review/infrastructure/qbittorrent') as s:
 plan=s.read_json('migration-plan.json')
 ids=[v['id'] for v in plan['source_containers']]
 rows=[v.split() for v in run(['docker','inspect','--format','{{.State.Running}} {{.State.Pid}} {{.HostConfig.RestartPolicy.Name}}',*ids]).splitlines()]
 containers=json.loads(run(['k3s','crictl','ps','-a','-o','json']))['containers']
 sandboxes=json.loads(run(['k3s','crictl','pods','-o','json']))['items']
 def count(ns):return sum(v.get('labels',{}).get('io.kubernetes.pod.namespace')==ns for v in containers)
 def sandbox_count(ns):return sum(v.get('metadata',{}).get('namespace')==ns for v in sandboxes)
 unit={v:run(['systemctl','show',v,'-p','ActiveState','--value']).strip() for v in ('homelab-qbittorrent-backup.service','homelab-qbittorrent-backup.timer')}
 vpn=json.loads(Path('/run/homelab-vpn/status.json').read_text())
 result={'verified_at':time.time(),'plan_status':plan['status'],'owner_generation':plan['owner_generation'],
  'deployment_uid':plan['deployment_uid'],'source_containers':len(rows),'source_running':sum(v[0]=='true' for v in rows),
  'source_stopped_restart_no':sum(v==['false','0','no'] for v in rows),
  'core_cri_all_states':count('homelab-downloads'),'core_sandboxes_all_states':sandbox_count('homelab-downloads'),
  'search_cri_all_states':count('homelab-download-search'),'search_sandboxes_all_states':sandbox_count('homelab-download-search'),
  'backup_units':unit,'host_vpn_healthy':vpn['healthy'],'host_guard_enforced':vpn['guard_enforced'],
  'double_vpn':vpn['double_vpn'],'direct_fallback':vpn['direct_fallback']}
 s.write_json('resume-host-audit.json',result)
print(json.dumps(result))
'''

API = '''import json,sys,subprocess,time
p=json.load(sys.stdin)
def get(kind,namespace,name=None):
 args=['k3s','kubectl','get',kind]+([name] if name else [])+['-n',namespace,'-o','json']
 r=subprocess.run(args,capture_output=True,text=True,timeout=25)
 if r.returncode:raise RuntimeError('Controller audit failed')
 return json.loads(r.stdout)
d=get('deployment','homelab-downloads','qbittorrent');assert d['metadata']['uid']==p['deployment_uid']
pods=get('pods','homelab-downloads')['items']
rs=get('replicasets','homelab-downloads')['items']
owned=[v for v in rs if any(o.get('uid')==d['metadata']['uid'] for o in v['metadata'].get('ownerReferences',[]))]
result={'verified_at':time.time(),'desired_replicas':d['spec']['replicas'],'core_pods':len(pods),
 'controller_observed_current':d.get('status',{}).get('observedGeneration',0)>=d['metadata']['generation'],
 'all_owned_replica_sets_zero':all(v['spec'].get('replicas',1)==0 for v in owned),
 'all_owned_replica_sets_observed':all(v.get('status',{}).get('observedGeneration',0)>=v['metadata']['generation'] for v in owned)}
print(json.dumps(result))
'''

def main():
 p=read_request();helper=(Path(__file__).parent/'backup_k3s.py').read_text()
 host=ssh_admin.run(p['host'],HOST,{'nas_root':p['nas_root']},password=p['ssh_password'],timeout=120)
 if host['returncode']:raise RuntimeError('Host migration audit failed')
 h=json.loads(host['stdout'])
 api=ssh_admin.run(p['controller'],API,{'deployment_uid':h['deployment_uid']},password=p['controller_password'],timeout=120)
 stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
 ssh_python('agent.home.arpa',ARCHIVE,{'helper':helper,'nas_root':p['nas_root'],'name':'resume-audit-'+stamp+'.json','record':{'host':host,'controller':api}})
 if api['returncode']:raise RuntimeError('Controller migration audit failed')
 a=json.loads(api['stdout'])
 print(json.dumps({'legacy_running':h['source_running'],'legacy_stopped_restart_no':h['source_stopped_restart_no'],
  'core_runtime_all_states':h['core_cri_all_states'],'core_sandboxes':h['core_sandboxes_all_states'],
  'search_runtime_all_states':h['search_cri_all_states'],'core_desired':a['desired_replicas'],'core_pods':a['core_pods'],
  'controllers_observed_zero':a['controller_observed_current'] and a['all_owned_replica_sets_zero'] and a['all_owned_replica_sets_observed'],
  'host_vpn_healthy':h['host_vpn_healthy'],'host_guard_enforced':h['host_guard_enforced'],'owner_generation':h['owner_generation'],'plan_status':h['plan_status']}))
if __name__=='__main__':main()
