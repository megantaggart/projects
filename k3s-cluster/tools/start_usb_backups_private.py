"""Enable the accepted six-hour copy jobs; never format or claim a full copy."""
import json

from private_admin_input import read_request
import rollout_host_vpn as transport
from usb_backup_mounts_private import private_ssh, protect


ACCEPT = r'''
import datetime,json,os,re,sys
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
root='/mnt/nas/Health/health-monitor';results=[]
for host in ['k3s-cp-01','k3s-worker-01']:
 with NASStore(root,'review/infrastructure/vpn/'+host) as store:
  for phase in ['copy','cleanup']+(['smb'] if host=='k3s-worker-01' else []):
   prefix='usb-backup-acceptance-'+phase+'-'
   names=sorted(n for n in os.listdir(store.fd) if n.startswith(prefix) and n.endswith('.json'));assert names
   name=names[-1];stamp=datetime.datetime.strptime(name[-21:-5],'%Y%m%dT%H%M%SZ').replace(tzinfo=datetime.timezone.utc)
   assert -30<=(datetime.datetime.now(datetime.timezone.utc)-stamp).total_seconds()<1800
   result=store.read_json(name)
   assert result.get('accepted') is not False
   if phase=='copy':assert result['synthetic_disk_copies_verified']==2 and result['production_success_state_changed'] is False
   if phase=='cleanup':assert result['synthetic_fixtures_removed']==2 and result['production_success_state_changed'] is False
   if phase=='smb':assert result['combined_share_files_verified']==4 and result['smb_write_denied'] is True and result['unauthenticated_share_denied'] is True
   results.append({'host':host,'phase':phase,'receipt':name})
with NASStore(root,'review/infrastructure/nas-backup') as store:
 store.write_json('usb-acceptance-current.json',{'accepted':True,'proofs':results,'synthetic_fixtures_cleaned':True,
  'observed_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'full_backup_complete':False})
 plan=store.read_json('deployment-plan.json')
 print(json.dumps({'accepted':True,'hosts':{host:[d['disk_id'] for d in config['drives']] for host,config in plan['hosts'].items()}}))
'''


WORKER = r"""
def load_nas_modules(modules):assert modules=={}

def worker(p):
 import json,os,pathlib,re,subprocess,sys,time
 sys.path.insert(0,'/usr/local/libexec/homelab-usb-backup')
 import usb_backup as b
 def command(args):
  result=subprocess.run(args,capture_output=True,text=True,timeout=35)
  if result.returncode:raise RuntimeError('Backup start operation failed')
  return result.stdout
 assert pathlib.Path('/proc/sys/kernel/core_pattern').read_text().strip()=='|/bin/false'
 before={};configs=[]
 for identifier in p['disk_ids']:
  assert re.fullmatch(r'(?:cp01|worker01)-(?:4|8|10)tb',identifier)
  config=b.load_config('/etc/homelab-usb-backup/'+identifier+'.json');assert config['disk_id']==identifier
  with b.checked_drive(config) as disk:
   state=b.state_document(disk['destination']);assert state.get('completed_once') is False
   usage=os.fstatvfs(disk['destination']);before[identifier]=(usage.f_blocks-usage.f_bfree)*usage.f_frsize
   evidence=b.open_absolute(config['evidence_root'])
   try:b.resolve_assignments(config,evidence)
   finally:os.close(evidence)
  for key in ['source_root','destination_root']:
   wrong={**config,key:'/tmp'}
   try:
    with b.checked_drive(wrong):pass
   except b.Refused:pass
   else:raise RuntimeError('Missing-mount fallback was not rejected')
  unit='homelab-usb-backup-'+identifier+'.service'
  folder=pathlib.Path('/etc/systemd/system')/(unit+'.d');folder.mkdir(mode=0o755,exist_ok=True)
  assert folder.resolve(strict=True)==folder
  file=folder/'15-retry.conf';file.write_text('[Unit]\nStartLimitIntervalSec=0\n[Service]\nRestart=on-failure\nRestartSec=15min\n');file.chmod(0o644)
  configs.append(config)
 command(['systemctl','daemon-reload'])
 for config in configs:
  unit='homelab-usb-backup-'+config['disk_id']
  command(['systemctl','enable','--now',unit+'.timer'])
  command(['systemctl','start','--no-block',unit+'.service'])
 time.sleep(12)
 rows=[]
 for config in configs:
  with b.checked_drive(config) as disk:
   state=b.state_document(disk['destination']);usage=os.fstatvfs(disk['destination'])
   allocated=(usage.f_blocks-usage.f_bfree)*usage.f_frsize-before[config['disk_id']]
   receipt=b.operational_receipt(state,config)
   rows.append({'disk_id':config['disk_id'],'running':state.get('running') is True,
    'full_copy_complete':state.get('completed_once') is True,'heartbeat_fresh':time.time()-state.get('heartbeat_at',0)<30,
    'allocated_bytes_since_start':max(0,allocated),'six_hour_timer_enabled':True,'last_attempt_failed':state.get('last_attempt_failed',False)})
 assert all(row['running'] and row['heartbeat_fresh'] and not row['last_attempt_failed'] for row in rows)
 return {'initial_copy_jobs':rows,'source_and_destination_root_fallback_rejected':True}
"""


def main():
    compile(WORKER, 'start_usb_backups_worker', 'exec')
    protect()
    request = read_request()
    accepted = transport.ssh_python('agent.home.arpa', ACCEPT)
    assert accepted['accepted'] is True
    results = {}
    for node, identifiers in accepted['hosts'].items():
        host = node + '.home.arpa'
        result = private_ssh(host, {'module': WORKER, 'nas_modules': {}, 'disk_ids': identifiers},
                             password=request.get('ssh_password') if node == 'k3s-worker-01' else None)
        transport.archive(host, 'usb-backup-initial-copy-started', result)
        results[node] = result
    transport.ssh_python('agent.home.arpa', r'''
import datetime,json,sys
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
p=json.load(sys.stdin)
with NASStore('/mnt/nas/Health/health-monitor','review/infrastructure/nas-backup') as store:
 store.write_json('initial-copy-started.json',{'hosts':p,'full_backup_complete':False,
  'started_at':datetime.datetime.now(datetime.timezone.utc).isoformat()})
 plan=store.read_json('usb-plan-inspected.json');plan.update(any_backup_copied=True,initial_copy_in_progress=True)
 store.write_json('usb-plan-inspected.json',plan)
print(json.dumps({'initial_copy_recorded':True}))
''', results)
    print(json.dumps({'hosts': results, 'full_backup_complete': False}), flush=True)


if __name__ == '__main__': main()
