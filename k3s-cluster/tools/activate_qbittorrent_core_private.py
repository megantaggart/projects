"""Activate the fenced CORE2 owner; keep stateless search acceptance separate."""
import datetime
import json
from pathlib import Path
from private_admin_input import read_request
from qbittorrent_handover_private import ARCHIVE,READ
from rollout_host_vpn import ssh_python
from stage_qbittorrent_private import STAGE
import ssh_admin

def main():
 p=read_request();tools=Path(__file__).parent;helper=(tools/'backup_k3s.py').read_text()
 stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
 def archive(name,record):return ssh_python('agent.home.arpa',ARCHIVE,{'helper':helper,'nas_root':p['nas_root'],'name':name,'record':record})
 def context(action):return ssh_python('agent.home.arpa',READ,{'helper':helper,'nas_root':p['nas_root'],'action':action})
 def cluster(action,known=()):
  result=ssh_admin.run(p['controller'],(tools/'qbittorrent_cluster_action.py').read_text(),{'action':action,**context(action),'known_pod_uids':list(known)},password=p['controller_password'],timeout=2000 if action=='stop-candidate' else 270)
  archive('core2-'+stamp+'-'+action+'.json',result)
  if result['returncode']:raise RuntimeError('Core controller operation failed')
  report=json.loads(result['stdout'])
  if 'api_zero_proof' in report:archive('candidate-zero-proof.json',report['api_zero_proof'])
  if action=='activate':archive('candidate-activation.json',report)
  return report
 def host(action):
  payload={'action':action,'nas_root':p['nas_root'],'probe':(tools/'qbittorrent_local_probe.py').read_text(),
   'sources':{name:(tools/name).read_text() for name in ('backup_k3s.py','service_migration_backup.py','service_state.py','qbittorrent_state.py')}}
  result=ssh_admin.run(p['host'],(tools/'qbittorrent_handover_host.py').read_text(),payload,password=p['ssh_password'],timeout=300)
  archive('core2-'+stamp+'-'+action+'.json',result)
  if result['returncode']:raise RuntimeError('Core host verification failed')
  return json.loads(result['stdout'])
 activated=False
 try:
  prepared=context('assert-zero')
  staged=ssh_admin.run(p['controller'],STAGE,{'manifest':prepared['manifest']},password=p['controller_password'],timeout=240)
  archive('core2-'+stamp+'-stage-zero.json',staged)
  if staged['returncode']:raise RuntimeError('Core zero-replica validation failed')
  cluster('assert-zero');host('prepared-core-proof')
  activated=True;cluster('activate')
  print(json.dumps({'phase':'core2-ready-api-backup-checking'}),flush=True)
  report=host('verify-candidate')
  archive('core-acceptance.json',report)
  print(json.dumps({'phase':'core-accepted-search-and-vip-pending',**report}),flush=True)
 except Exception:
  if activated:
   proof=cluster('stop-candidate')['api_zero_proof']
   host('cleanup-candidate');cluster('assert-zero',proof['known_pod_uids']);host('rollback-source')
   print(json.dumps({'phase':'core-repair-held-both-owners-stopped'}),flush=True)
  raise RuntimeError('Core acceptance incomplete; private NAS evidence retained') from None
if __name__=='__main__':main()
