"""Private-PTY controller for the protected stopped-owner patch worker."""
import json
from pathlib import Path

from private_admin_input import read_request
import rollout_host_vpn
import ssh_admin


HOST = r'''
import json,os,sys,subprocess,uuid
from pathlib import Path
p=json.load(sys.stdin)
assert os.geteuid()==0
repair=p['request'].get('repair_proxy_payload') is True
timer='homelab-qbittorrent-backup.timer';backup='homelab-qbittorrent-backup.service'
timer_active=False
if repair:
 import time
 timer_active=subprocess.run(['systemctl','is-active','--quiet',timer],capture_output=True).returncode==0
 subprocess.run(['systemctl','stop',timer],check=True,capture_output=True)
 deadline=time.monotonic()+195
 while subprocess.run(['systemctl','show',backup,'-p','ActiveState','--value'],capture_output=True,text=True,check=True).stdout.strip() in {'active','activating','reloading','deactivating'}:
  if time.monotonic()>=deadline:raise RuntimeError('Previous backup did not finish')
  time.sleep(1)
run=Path('/run/homelab-services');run.mkdir(mode=0o755,exist_ok=True)
assert any(line.split()[4]=='/run' and line.partition(' - ')[2].split()[0]=='tmpfs' for line in Path('/proc/self/mountinfo').read_text().splitlines())
identifier=uuid.uuid4().hex
script=run/('search-patch-'+identifier+'.py');request=run/('search-patch-'+identifier+'.json')
for path,value in [(script,p['worker_source']),(request,json.dumps(p['request']))]:
 descriptor=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
 with os.fdopen(descriptor,'w') as output:output.write(value);output.flush();os.fsync(output.fileno())
try:
 result=subprocess.run(['systemd-run','--unit=homelab-search-patch-'+identifier[:16],'--wait','--collect',
  '--property=Type=oneshot','--property=MemorySwapMax=0','--property=MemoryMax=2G',
  '--property=LimitCORE=0','--property=StandardOutput=null','--property=StandardError=null',
  '--property=TimeoutStartSec=150','/usr/bin/python3',str(script),str(request)],capture_output=True,text=True,timeout=175)
 sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
 from service_state import NASStore
 with NASStore(p['request']['nas_root'],'review/infrastructure/qbittorrent') as store:
  store.write_json('candidate-search-patch-job.json',{'returncode':result.returncode,'stdout':result.stdout,'stderr':result.stderr,'owner_generation':p['request']['owner_generation']})
  if result.returncode:raise RuntimeError('Protected candidate patch job failed; operational receipt on NAS')
  receipt=store.read_json('candidate-search-consumer-patches.json')
  repair_receipt=store.read_json('candidate-browser-proxy-payload-repair.json') if repair else None
 assert receipt['owner_generation']==p['request']['owner_generation'] and receipt['status']=='candidate_patched'
 assert receipt['protected_execution']['dumpable']==0 and receipt['protected_execution']['memory_swap_max']=='0' and receipt['protected_execution']['memory_swap_current']=='0'
 if repair:
  assert repair_receipt['accepted'] is True and repair_receipt['owner_generation']==p['request']['owner_generation']
  assert repair_receipt['protected_execution']['dumpable']==0 and repair_receipt['protected_execution']['memory_swap_max']=='0'
  subprocess.run(['systemctl','start',backup],check=True,capture_output=True,timeout=195)
  fresh=json.loads(Path('/run/homelab-services/qbittorrent-backup.json').read_text());assert fresh.get('healthy') is True
  if timer_active:subprocess.run(['systemctl','start',timer],check=True,capture_output=True)
 summary={'candidate_patched':True,'code_mount_patches':len(receipt['code_mount_patches']),
  'cloned_plugin_patches':len(receipt['cloned_plugin_patches']),'original_sources_unchanged':receipt['original_sources_unchanged'],
  'plan_unchanged':receipt['plan_unchanged'],'protected_execution_verified':True}
 if repair:summary.update(proxy_payload_repaired=True,same_core_sandbox_verified=True,active_search_jobs=0,fresh_backup_healthy=True)
 else:summary['core_fenced_verified']=receipt['core_fenced_verified']
 print(json.dumps(summary))
finally:
 script.unlink(missing_ok=True);request.unlink(missing_ok=True)
'''


def main():
    request = read_request()
    tools = Path(__file__).parent
    repair = request.get('repair_proxy_payload') is True
    worker = (tools / ('downloader_proxy_payload_repair.py' if repair else 'downloader_search_patches.py')).read_text()
    compile(worker, 'reviewed_search_patch.py', 'exec')
    settings = {key: request[key] for key in ['nas_root', 'owner_generation', 'core_controller_held_zero']}
    if repair:
        settings.update(repair_proxy_payload=True, legal_source=(tools / 'qbittorrent_legal_transfer.py').read_text(),
                        patch_helper_source=(tools / 'downloader_search_patches.py').read_text())
    result = ssh_admin.run(request['host'], HOST, {'worker_source': worker,
        'request': settings},
        password=request.get('ssh_password'), timeout=500 if repair else 220)
    rollout_host_vpn.archive(request['host'], 'candidate-search-patches', result)
    if result['returncode']:
        print(json.dumps({'candidate_patched': False, 'private_diagnostic_on_nas': True}))
        raise SystemExit(2)
    print(json.dumps(json.loads(result['stdout'])), flush=True)


if __name__ == '__main__':
    main()
