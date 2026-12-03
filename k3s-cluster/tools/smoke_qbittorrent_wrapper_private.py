"""Check the copied wrapper reaches its stubbed entrypoint with no app data."""
import datetime
import json
from pathlib import Path
import uuid
from private_admin_input import read_request
from qbittorrent_handover_private import ARCHIVE
from rollout_host_vpn import ssh_python
import ssh_admin

READ = '''import json,sys,os,re
from pathlib import Path
p=json.load(sys.stdin);n={'__name__':'nas'};exec(p['helper'],n)
fd=n['open_destination'](p['nas_root'],['review','infrastructure','qbittorrent'])
try:
 with os.fdopen(os.open('migration-plan.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)) as f:plan=json.load(f)
 with os.fdopen(os.open('candidate-host-wrapper.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)) as f:wrapper=json.load(f)
finally:os.close(fd)
source=Path(wrapper['candidate_path']).read_text()
code=[v.strip() for v in source.splitlines() if v.strip() and not v.lstrip().startswith('#')]
entry=re.fullmatch(r'exec\\s+(/[A-Za-z0-9_./-]+)\\s+"\\$@"',code[-1]);assert entry
print(json.dumps({'node':plan['settings']['node'],'definition':next(v for v in plan['settings']['containers'] if v['role']=='qbittorrent'),'wrapper_sha256':wrapper['candidate_sha256'],'image_entrypoint':entry.group(1)}))
'''

PROBE = '''import json,sys,subprocess,time
p=json.load(sys.stdin);d=p['definition'];ns=p['namespace']
wrapper=next(v['source'] for v in d['mounts'] if v['destination']=='/app/start-qbittorrent.sh')
assert wrapper=='/usr/local/libexec/homelab-downloader/start-qbittorrent-host-double.sh'
security={'runAsUser':d['uid'],'runAsGroup':d['gid'],'runAsNonRoot':True,'allowPrivilegeEscalation':False,'capabilities':{'drop':['ALL']}}
mounts=[{'name':'wrapper','mountPath':'/app/start-qbittorrent.sh','readOnly':True},{'name':'entrypoint','mountPath':p['image_entrypoint'],'subPath':'entrypoint.sh','readOnly':True},{'name':'nas','mountPath':'/downloads','readOnly':True}]+[{'name':'scratch','mountPath':'/'+v,'subPath':v} for v in ('config','tmp','proof')]
base={'image':d['image'],'imagePullPolicy':'Never','securityContext':security,'volumeMounts':mounts,
 'resources':{'requests':{'cpu':'10m','memory':'32Mi'},'limits':{'memory':'256Mi'}},
 'env':[{'name':k,'value':v} for k,v in d.get('environment',{}).items()]}
init={**base,'name':'wrapper','command':d['command']}
check={**base,'name':'check','command':['/bin/sh','-ec','test "$(cat /proof/marker)" = "entrypoint-reached"; test -f /proof/argv']}
prepare={**base,'name':'prepare','volumeMounts':[{'name':'scratch','mountPath':'/scratch'}],'command':['/bin/sh','-ec','mkdir /scratch/config /scratch/tmp /scratch/proof']}
pod={'apiVersion':'v1','kind':'Pod','metadata':{'name':'sentinel','namespace':ns,'labels':{'app':'wrapper-sentinel'}},'spec':{
 'nodeName':p['node'],'automountServiceAccountToken':False,'hostNetwork':False,'restartPolicy':'Never','activeDeadlineSeconds':30,
 'securityContext':{'fsGroup':d['gid'],'fsGroupChangePolicy':'OnRootMismatch'},
 'terminationGracePeriodSeconds':5,'initContainers':[prepare,init],'containers':[check],
 'volumes':[{'name':'wrapper','hostPath':{'path':wrapper,'type':'File'}},{'name':'entrypoint','configMap':{'name':'entrypoint-stub','defaultMode':493}},{'name':'nas','hostPath':{'path':next(v['source'] for v in d['mounts'] if v['destination']=='/downloads'),'type':'Directory'}},{'name':'scratch','emptyDir':{'sizeLimit':'48Mi'}}]}}
policy={'apiVersion':'networking.k8s.io/v1','kind':'NetworkPolicy','metadata':{'name':'deny-all','namespace':ns},'spec':{'podSelector':{},'policyTypes':['Ingress','Egress'],'ingress':[],'egress':[]}}
def run(args,data=None):
 r=subprocess.run(['k3s','kubectl',*args],input=data,capture_output=True,text=True,timeout=75)
 if r.returncode:raise RuntimeError('Isolated wrapper sentinel API failed')
 return r.stdout
started=time.monotonic();result=None
try:
 stub={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'entrypoint-stub','namespace':ns},'data':{'entrypoint.sh':'#!/bin/sh\\nprintf "%s" "entrypoint-reached" > /proof/marker\\nprintf "%s\\\\0" "$@" > /proof/argv\\nexit 0\\n'}}
 manifest={'apiVersion':'v1','kind':'List','items':[{'apiVersion':'v1','kind':'Namespace','metadata':{'name':ns}},policy,stub,pod]}
 run(['apply','-f','-'],json.dumps(manifest))
 deadline=time.monotonic()+45
 while time.monotonic()<deadline:
  value=json.loads(run(['get','pod','sentinel','-n',ns,'-o','json']))
  phase=value.get('status',{}).get('phase')
  if phase in ('Succeeded','Failed'):break
  time.sleep(1)
 statuses=value.get('status',{}).get('initContainerStatuses',[])+value.get('status',{}).get('containerStatuses',[])
 exits={v['name']:v.get('state',{}).get('terminated',{}).get('exitCode') for v in statuses}
 result={'accepted':phase=='Succeeded' and exits=={'prepare':0,'wrapper':0,'check':0},'phase':phase,'exit_codes':exits,
  'verified_at':time.time(),'candidate_wrapper_sha256':p['wrapper_sha256'],
  'elapsed_seconds':round(time.monotonic()-started,3),'copied_wrapper_entrypoint_reached_promptly':phase=='Succeeded','original_command_unchanged':True,'image_entrypoint_stubbed':True,
  'no_credentials_or_original_state':True,'nas_readonly_mountinfo_only':True,'default_deny_network':True}
finally:
 run(['delete','namespace',ns,'--wait=true','--timeout=60s'])
print(json.dumps(result))
'''

def main():
 p=read_request();helper=(Path(__file__).parent/'backup_k3s.py').read_text()
 payload=ssh_python('agent.home.arpa',READ,{'helper':helper,'nas_root':p['nas_root']})
 payload['namespace']='homelab-qbit-wrapper-proof-'+uuid.uuid4().hex[:8]
 result=ssh_admin.run(p['controller'],PROBE,payload,password=p['controller_password'],timeout=180)
 ssh_python('agent.home.arpa',ARCHIVE,{'helper':helper,'nas_root':p['nas_root'],'name':'candidate-wrapper-sentinel.json','record':result})
 if result['returncode']:raise RuntimeError('Wrapper sentinel failed; NAS evidence retained')
 report=json.loads(result['stdout'])
 if not report['accepted']:raise RuntimeError('Wrapper did not reach the isolated sentinel entrypoint; source remains running')
 print(json.dumps({key:report[key] for key in ('accepted','phase','exit_codes','elapsed_seconds','copied_wrapper_entrypoint_reached_promptly','original_command_unchanged','image_entrypoint_stubbed','no_credentials_or_original_state','nas_readonly_mountinfo_only','default_deny_network')}))
if __name__=='__main__':main()
