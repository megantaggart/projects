"""Bind generation-matched protected consumer patches into the zero-replica core."""
import json
from pathlib import Path
import os
import stat
import subprocess
import sys
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
p=json.load(sys.stdin)
def run(args):
 r=subprocess.run(args,capture_output=True,text=True,timeout=30)
 if r.returncode:raise RuntimeError('Candidate patch binding prerequisite failed')
 return r.stdout
with NASStore(p['nas_root'],'review/infrastructure/qbittorrent') as store:
 plan=store.read_json('migration-plan.json');patches=store.read_json('candidate-search-consumer-patches.json')
 assert plan['settings']['bundle_layout']=='core-with-search-service'
 assert patches['status']=='candidate_patched' and patches['owner_generation']==plan['owner_generation']
 assert patches['core_fenced_verified'] and patches['original_sources_unchanged']
 assert patches['target_service_fqdn']==plan['search']['service_fqdn']
 containers=json.loads(run(['k3s','crictl','ps','-a','-o','json']))['containers']
 pods=json.loads(run(['k3s','crictl','pods','-o','json']))['items']
 assert not any(v.get('labels',{}).get('io.kubernetes.pod.namespace')=='homelab-downloads' for v in containers)
 assert not any(v.get('metadata',{}).get('namespace')=='homelab-downloads' for v in pods)
 ids=[v['id'] for v in plan['source_containers']]
 assert run(['docker','inspect','--format','{{.State.Running}} {{.State.Pid}} {{.HostConfig.RestartPolicy.Name}}',*ids]).splitlines()==['false 0 no']*5
 for patch in patches['code_mount_patches']:
  assert patch['role'] in {'qbittorrent','maintenance'} and patch['mount_destination'] not in {'/config','/state','/downloads','/run/secrets/qb_password'}
  definition=next(v for v in plan['settings']['containers'] if v['role']==patch['role'])
  mount=next(v for v in definition['mounts'] if v['destination']==patch['mount_destination'])
  assert mount['source']==patch['original_source'] and mount['writable'] is False
  path=Path(patch['new_source']);assert path.is_absolute() and path.resolve(strict=True)==path and path.is_file()
  info=path.stat();assert info.st_uid==0 and not stat.S_IMODE(info.st_mode)&0o022
  mount['source']=str(path)
 root=Path(plan['candidate_state_roots']['config']).resolve(strict=True)
 for patch in patches['cloned_plugin_patches']:
  path=Path(patch['path']);assert path.resolve(strict=True).is_relative_to(root) and path.suffix=='.py'
 plan['settings']['search_egress_ports']=sorted({plan['search']['http_port'],plan['search']['socks_port']})
 plan['search']['direct_core_socks_required']=True
 plan['search_consumer_patches']={'receipt':'candidate-search-consumer-patches.json','owner_generation':plan['owner_generation'],
  'accepted':True,'cloned_plugins':len(patches['cloned_plugin_patches']),'code_mounts':len(patches['code_mount_patches'])}
 renderer={'__name__':'renderer'};exec(p['renderer'],renderer)
 manifest=renderer['render'](plan['settings'])
 store.write_json('migration-plan.json',plan);store.write_json('candidate-inactive.json',manifest)
 print(json.dumps({'matching_owner_patches_bound':True,'cloned_plugin_patches':len(patches['cloned_plugin_patches']),
  'core_egress_scoped_http_and_socks':True,'replicas':0,'original_sources_unchanged':True}))
