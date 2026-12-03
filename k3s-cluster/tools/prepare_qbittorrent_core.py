"""Prepare a clean CORE2 owner from protected NAS state while all writers are off."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlsplit
import uuid
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore,require_local_directory
from backup_k3s import require_network_fd
p=json.load(sys.stdin)
def run(args,timeout=40):
 r=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
 if r.returncode:raise RuntimeError('Core preparation prerequisite failed')
 return r.stdout
def no_runtime():
 containers=json.loads(run(['k3s','crictl','ps','-a','-o','json']))['containers']
 pods=json.loads(run(['k3s','crictl','pods','-o','json']))['items']
 assert not any(v.get('labels',{}).get('io.kubernetes.pod.namespace')=='homelab-downloads' for v in containers)
 assert not any(v.get('metadata',{}).get('namespace')=='homelab-downloads' for v in pods)
with NASStore(p['nas_root'],'review/infrastructure/qbittorrent') as store:
 plan=store.read_json('migration-plan.json')
 proof=store.read_json('candidate-zero-proof.json')
 assert proof['deployment_uid']==plan['deployment_uid'] and proof['desired_replicas']==0
 assert proof['controllers_observed_zero'] and proof['pods_deleted'] and time.time()-proof['verified_at']<30
 assert all(v==0 for v in proof['deployment_status_counts'].values())
 no_runtime()
 ids=[v['id'] for v in plan['source_containers']]
 rows=run(['docker','inspect','--format','{{.State.Running}} {{.State.Pid}} {{.HostConfig.RestartPolicy.Name}}',*ids]).splitlines()
 assert len(rows)==5 and all(v=='false 0 no' for v in rows)
 run(['systemctl','stop','homelab-qbittorrent-backup.timer'])
 assert run(['systemctl','show','homelab-qbittorrent-backup.service','-p','ActiveState','--value']).strip() not in {'active','activating','reloading'}
 settings=json.loads(Path('/etc/homelab-services/qbittorrent-backup.json').read_text())
 definitions=plan['settings']['containers']
 core=[copy.deepcopy(v) for v in definitions if v['role'] in {'qbittorrent','maintenance'}]
 search=[copy.deepcopy(v) for v in definitions if v['role'] in {'search-browser','search-tor'}]
 assert len(core)==2 and len(search)==2
 qbit=next(v for v in core if v['role']=='qbittorrent')
 maintenance=next(v for v in core if v['role']=='maintenance')
 assert (qbit['uid'],qbit['gid'])==(maintenance['uid'],maintenance['gid'])
 parent=require_local_directory('/var/lib/homelab-services/qbittorrent')
 target=parent/'k3s-gpu-owner-4';assert not target.exists() and not target.is_symlink()
 script="import sys,json,os\nfrom pathlib import Path\nsys.path.insert(0,'/usr/local/libexec/homelab-downloader')\nimport qbittorrent_state as q\nprotection=q.protect_backup_process()\nfrom service_state import NASStore,restore_archive\n"
 script+="with NASStore("+repr(p['nas_root'])+",'review/infrastructure/qbittorrent') as s:final=s.read_json('final-source-snapshot.json')\n"
 script+="assert final['healthy']\nwith NASStore("+repr(p['nas_root'])+","+repr(settings['relative_directory'])+") as s:\n manifest=s.read_json(final['manifest'])\n assert manifest['service']=='qbittorrent' and manifest['consistency']=='stopped-source-verified'\n result=restore_archive(s,manifest['archive'],"+repr(str(target))+",manifest,uid="+str(qbit['uid'])+",gid="+str(qbit['gid'])+",allowed_prefixes=('config','state'))\n"
 script+="for name in ('config','state'):\n path=Path("+repr(str(target))+")/name\n path.mkdir(mode=0o700,exist_ok=True)\n os.chown(path,"+str(qbit['uid'])+","+str(qbit['gid'])+")\n"
 script+="result['process_protection']=protection\nwith NASStore("+repr(p['nas_root'])+",'review/infrastructure/qbittorrent') as s:s.write_json('owner4-state-restore.json',result)\n"
 script_path=Path('/run/homelab-services')/('qbit-core-restore-'+uuid.uuid4().hex+'.py')
 descriptor=os.open(script_path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
 with os.fdopen(descriptor,'w') as f:f.write(script);f.flush();os.fsync(f.fileno())
 try:
  run(['systemd-run','--unit=homelab-qbittorrent-core-restore-'+uuid.uuid4().hex[:12],'--wait','--collect',
   '--property=Type=oneshot','--property=MemorySwapMax=0','--property=MemoryMax=2G','--property=LimitCORE=0',
   '--property=StandardOutput=null','--property=StandardError=null','--property=TimeoutStartSec=180','/usr/bin/python3',str(script_path)],200)
 finally:script_path.unlink()
 restored=store.read_json('owner4-state-restore.json');assert restored['process_protection']['dumpable']==0
 no_runtime()
 browser=next(v for v in search if v['role']=='search-browser')['environment']
 socks=urlsplit(browser['PROXY_URL']);assert socks.hostname in {'127.0.0.1','localhost'} and socks.port
 http_port=int(browser['PORT']);assert 1024<=http_port<=65535
 roots={name:str(target/name) for name in ('config','state')}
 for definition in core:
  for mount in definition['mounts']:
   if mount['destination'] in {'/config','/state'}:mount['source']=roots[mount['destination'].lstrip('/')]
 new_settings=copy.deepcopy(plan['settings'])
 new_settings.update(containers=core,bundle_layout='core-with-search-service',search_namespace='homelab-download-search',search_egress_ports=[http_port])
 renderer={'__name__':'renderer'};exec(p['renderer'],renderer)
 manifest=renderer['render'](new_settings)
 store.write_json('migration-plan-before-core-split.json',plan)
 plan.update(settings=new_settings,owner_generation='k3s-gpu-owner-4',candidate_state_directory=str(target),candidate_state_roots=roots,
  status='core2-prepared-zero',canonical_endpoint_mode='cluster-vip',
  search={'namespace':'homelab-download-search','service_name':'torrent-search','service_fqdn':'torrent-search.homelab-download-search.svc.cluster.local',
   'containers':search,'http_port':http_port,'socks_port':socks.port,'direct_core_socks_required':False})
 store.write_json('migration-plan.json',plan);store.write_json('candidate-inactive.json',manifest)
 with NASStore(p['nas_root'],settings['relative_directory']) as backups:
  backups.write_json('owner.json',{'backend':'cri','node':new_settings['node'],'owner_generation':plan['owner_generation'],
    'machine_id_sha256':hashlib.sha256(Path('/etc/machine-id').read_bytes()).hexdigest()})
 print(json.dumps({'core2_prepared_zero':True,'source_stopped':5,'core_runtime_all_states':0,'new_owner':'k3s-gpu-owner-4',
  'restored_files':restored['restored_files'],'restore_process_private':True,'search_preserved_separately':True}))
