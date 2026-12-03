"""Bound expired candidate shutdown to exact proven nonwriter containers.

Normal CRI stop is attempted first. An explicitly authorised last resort kills
only the pinned wrapper/Tor tasks after normal Pod grace has expired; Kubernetes
and all-state fencing remain mandatory before the Docker writer is restarted.
"""
import json
from pathlib import Path
import time
from private_admin_input import read_request
from rollout_host_vpn import ssh_python
from qbittorrent_handover_private import ARCHIVE, READ
import ssh_admin

API = '''import json,sys,subprocess,time,datetime
p=json.load(sys.stdin)
def get(kind,name=None):
 args=['k3s','kubectl','get',kind]+([name] if name else [])+['-n','homelab-downloads','-o','json']
 return json.loads(subprocess.check_output(args,text=True))
d=get('deployment','qbittorrent');assert d['metadata']['uid']==p['expected_deployment_uid'] and d['spec']['replicas']==0
pods=get('pods')['items'];assert len(pods)==1
pod=pods[0];assert pod['metadata'].get('deletionTimestamp')
stamp=datetime.datetime.fromisoformat(pod['metadata']['deletionTimestamp'].replace('Z','+00:00')).timestamp()
rsuid=pod['metadata']['ownerReferences'][0]['uid']
rs=[v for v in get('replicasets')['items'] if v['metadata']['uid']==rsuid];assert len(rs)==1
assert any(v['uid']==d['metadata']['uid'] for v in rs[0]['metadata']['ownerReferences'])
if p.get('shorten'):
 assert p['proof']['pod_uid']==pod['metadata']['uid'] and time.time()-p['inspection_at']<30
 subprocess.run(['k3s','kubectl','delete','pod',pod['metadata']['name'],'-n','homelab-downloads','--grace-period=30','--wait=false'],capture_output=True,text=True,check=True)
print(json.dumps({'pod_uid':pod['metadata']['uid'],'pod_name':pod['metadata']['name'],'node':pod['spec']['nodeName'],'verified_at':time.time(),'expired_api_grace':time.time()>stamp}))
'''

HOST = '''import json,sys,subprocess,time,os,signal,concurrent.futures
from pathlib import Path
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
p=json.load(sys.stdin)
def run(args,timeout=20):return subprocess.run(args,capture_output=True,text=True,timeout=timeout)
def values(args,key):
 r=run(args);assert r.returncode==0;return json.loads(r.stdout)[key]
with NASStore(p['nas_root'],'review/infrastructure/qbittorrent') as s:
 plan=s.read_json('migration-plan.json');assert p['proof']['node']==plan['settings']['node'] and time.time()-p['proof']['verified_at']<60
 assert s.read_json('api-before.json')['queue_count']==0
 ids=[v['id'] for v in plan['source_containers']]
 assert run(['docker','inspect','--format','{{.State.Running}}',*ids]).stdout.split()==['false']*5
 allitems=values(['k3s','crictl','ps','-o','json'],'containers')
 selected=[v for v in allitems if v.get('labels',{}).get('io.kubernetes.pod.namespace')=='homelab-downloads']
 assert selected and all(v['labels']['io.kubernetes.pod.uid']==p['proof']['pod_uid'] for v in selected)
 assert {v['metadata']['name'] for v in selected}<={'qbittorrent','search-tor','search-browser'}
 for role in ('search-tor','search-browser'):
  assert not next(v for v in plan['settings']['containers'] if v['role']==role)['mounts']
 def no_writer(item):
  r=run(['k3s','crictl','inspect',item['id']]);assert r.returncode==0
  pid=json.loads(r.stdout)['info']['pid'];assert pid>1
  inode=os.stat('/proc/'+str(pid)+'/ns/pid').st_ino
  for q in Path('/proc').iterdir():
   if not q.name.isdigit():continue
   try:
    if os.stat(q/'ns/pid').st_ino==inode:assert 'qbittorrent' not in (q/'comm').read_text()
   except (FileNotFoundError,ProcessLookupError):pass
  return pid
 pinned={v['id']:no_writer(v) for v in selected}
 s.write_json('expired-waiter-stop-before.json',{'proof':p['proof'],'containers':selected,'pids':pinned,'no_qbittorrent_writer':True,'empty_baseline_queue':True})
 if p.get('inspect_only'):
  print(json.dumps({'no_qbittorrent_writer':True,'inspection_at':time.time()}));raise SystemExit(0)
 assert p['proof']['expired_api_grace'] is True
 def stop(v):
  try:r=run(['k3s','crictl','stop','--timeout','30',v['id']],40);return {'id':v['id'],'returncode':r.returncode,'stderr':r.stderr}
  except subprocess.TimeoutExpired:return {'id':v['id'],'timeout':True}
 with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(stop,selected))
 s.write_json('expired-waiter-normal-stop.json',results)
 remaining=values(['k3s','crictl','ps','-o','json'],'containers')
 remaining=[v for v in remaining if v['id'] in pinned]
 for item in remaining:
  assert item['labels']['io.kubernetes.pod.uid']==p['proof']['pod_uid'] and no_writer(item)==pinned[item['id']]
  r=run(['k3s','ctr','-n','k8s.io','tasks','kill','--signal','SIGKILL','--all',item['id']],15)
  s.write_json('expired-waiter-kernel-stop-'+item['metadata']['name']+'.json',{'returncode':r.returncode,'stderr':r.stderr,'id':item['id'],'reason':'expired-normal-grace-nonwriter-only'})
  assert r.returncode==0
 print(json.dumps({'normal_stop_attempted':len(selected),'expired_nonwriter_tasks_killed':len(remaining)}))
'''

def main():
 p=read_request();helper=(Path(__file__).parent/'backup_k3s.py').read_text()
 context=ssh_python('agent.home.arpa',READ,{'helper':helper,'nas_root':p['nas_root'],'action':'assert-zero'})
 a=ssh_admin.run(p['controller'],API,context,password=p['controller_password'],timeout=60)
 ssh_python('agent.home.arpa',ARCHIVE,{'helper':helper,'nas_root':p['nas_root'],'name':'expired-waiter-api-binding.json','record':a})
 if a['returncode']:raise RuntimeError('Expired candidate API binding could not be proved')
 proof=json.loads(a['stdout'])
 if not proof['expired_api_grace']:
  inspected=ssh_admin.run(p['host'],HOST,{'nas_root':p['nas_root'],'proof':proof,'inspect_only':True},password=p['ssh_password'],timeout=45)
  if inspected['returncode']:raise RuntimeError('No-writer proof failed; grace unchanged')
  inspection=json.loads(inspected['stdout']);assert inspection['no_qbittorrent_writer']
  shortened=ssh_admin.run(p['controller'],API,{**context,'shorten':True,'proof':proof,'inspection_at':inspection['inspection_at']},password=p['controller_password'],timeout=60)
  ssh_python('agent.home.arpa',ARCHIVE,{'helper':helper,'nas_root':p['nas_root'],'name':'normal-grace-shortening.json','record':shortened})
  if shortened['returncode']:raise RuntimeError('Normal grace shortening failed')
  print(json.dumps({'normal_grace_shortened_after_no_writer_proof':True}),flush=True)
  time.sleep(31)
  refreshed=ssh_admin.run(p['controller'],API,context,password=p['controller_password'],timeout=60)
  if refreshed['returncode']:
   print(json.dumps({'pod_already_absent_after_normal_grace':True}));return
  proof=json.loads(refreshed['stdout'])
 result=ssh_admin.run(p['host'],HOST,{'nas_root':p['nas_root'],'proof':proof},password=p['ssh_password'],timeout=120)
 ssh_python('agent.home.arpa',ARCHIVE,{'helper':helper,'nas_root':p['nas_root'],'name':'expired-waiter-stop-result.json','record':result})
 if result['returncode']:raise RuntimeError('Exact candidate stop failed; NAS evidence retained')
 print(result['stdout'])
if __name__=='__main__':main()
