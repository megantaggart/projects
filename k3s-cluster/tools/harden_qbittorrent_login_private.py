"""Disable login bypasses through the intended protected maintenance context.

Credentials arrive only on private PTY stdin, are never written by this tool,
and remain unchanged. Exact operational evidence and recovery copies stay on NAS.
"""
import json
from pathlib import Path
import subprocess
import uuid

from private_admin_input import read_request
import rollout_host_vpn as transport
import ssh_admin


EXTERNAL = r'''
import ctypes,http.cookiejar,ipaddress,json,pathlib,resource,sys
from urllib.error import HTTPError
from urllib.parse import urlencode,urlsplit
from urllib.request import HTTPRedirectHandler,HTTPCookieProcessor,ProxyHandler,Request,build_opener
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
libc=ctypes.CDLL(None);assert libc.prctl(4,0,0,0,0)==0 and libc.prctl(3,0,0,0,0)==0
relative=next(line.split(':',2)[2] for line in pathlib.Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0::'))
group=pathlib.Path('/sys/fs/cgroup')/relative.lstrip('/')
assert group.resolve().is_relative_to(pathlib.Path('/sys/fs/cgroup'))
assert (group/'memory.swap.max').read_text().strip()=='0' and (group/'memory.swap.current').read_text().strip()=='0'
p=json.load(sys.stdin);base=p['url'];parsed=urlsplit(base)
assert parsed.scheme=='http' and ipaddress.IPv4Address(parsed.hostname).is_private
assert not parsed.username and not parsed.password and parsed.path in {'','/'} and not parsed.query and not parsed.fragment
base=base.rstrip('/')
class NoRedirect(HTTPRedirectHandler):
 def redirect_request(self,*args):return None
plain=build_opener(ProxyHandler({}),NoRedirect())
def status(opener,path,**kwargs):
 try:
  with opener.open(Request(base+path,**kwargs),timeout=8) as response:return response.status
 except HTTPError as error:
  value=error.code;error.close();return value
root=status(plain,'/');denied=status(plain,'/api/v2/app/version')
assert root==200 and denied in {401,403}
session=build_opener(ProxyHandler({}),NoRedirect(),HTTPCookieProcessor(http.cookiejar.CookieJar()))
headers={'Origin':base,'Referer':base+'/'}
body=urlencode({'username':p['expected_username'],'password':p['expected_password']}).encode()
with session.open(Request(base+'/api/v2/auth/login',data=body,headers=headers),timeout=8) as response:
 payload=response.read(1025);assert len(payload)<=1024
 assert response.status==204 and not payload or response.status==200 and payload.strip()==b'Ok.'
del body,p
authenticated=status(session,'/api/v2/app/version',headers=headers)
assert authenticated==200
logout=status(session,'/api/v2/auth/logout',data=b'',headers=headers)
print(json.dumps({'accepted':True,'external_root_status':root,'external_cookie_free_api_status':denied,
 'external_fresh_password_login_proven':True,'external_authenticated_api_status':authenticated,
 'own_session_logged_out':logout in {200,204},'process_protected':True,'credential_values_recorded':False}))
'''


PROGRAM = r'''
import ctypes,datetime,hashlib,json,pathlib,resource,subprocess,sys,time
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
libc=ctypes.CDLL(None);assert libc.prctl(4,0,0,0,0)==0 and libc.prctl(3,0,0,0,0)==0
p=json.load(sys.stdin)
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
def run(*args,timeout=45,check=True,input=None):
 return subprocess.run(args,input=input,capture_output=True,text=True,check=check,timeout=timeout)
def runtime():
 rows=json.loads(run('k3s','crictl','ps','-o','json').stdout)['containers']
 rows=[r for r in rows if r.get('labels',{}).get('io.kubernetes.pod.namespace')=='homelab-downloads']
 assert len(rows)==2 and {r['metadata']['name'] for r in rows}=={'qbittorrent','maintenance'}
 assert len({r['podSandboxId'] for r in rows})==1
 return next(r for r in rows if r['metadata']['name']=='maintenance')
with NASStore(p['nas_root'],'review/infrastructure/qbittorrent') as store:
 plan=store.read_json('migration-plan.json')
 initial=runtime()
 ids=[v['id'] for v in plan['source_containers']]
 old=run('docker','inspect','--format','{{.State.Running}} {{.State.Pid}} {{.HostConfig.RestartPolicy.Name}}',*ids).stdout.splitlines()
 assert len(old)==5 and all(v=='false 0 no' for v in old)
 timer='homelab-qbittorrent-backup.timer';job='homelab-qbittorrent-backup.service'
 active=run('systemctl','is-active','--quiet',timer,check=False).returncode==0
 def backup():
  started=time.time();run('systemctl','start',job,timeout=195)
  receipt=json.loads(pathlib.Path('/run/homelab-services/qbittorrent-backup.json').read_text())
  assert receipt.get('healthy') is True and receipt.get('timestamp',0)>=started-2
  return receipt
 def probe(mode,expected=None):
  current=runtime();assert current['id']==initial['id'] and current['podSandboxId']==initial['podSandboxId']
  request={'mode':mode,'port':plan['settings']['webui_port'],
   'expected_username':p['expected_username'],'expected_password':p['expected_password']}
  if expected is not None:request['expected_before_fingerprint']=expected
  result=run('k3s','crictl','exec','-i',current['id'],'python3','-c',p['probe_source'],
   input=json.dumps(request),timeout=80,check=False)
  if len(result.stdout)>131072:raise RuntimeError('Unexpected authentication control output size')
  value=json.loads(result.stdout) if result.stdout.strip() else {'accepted':False,'error_code':'probe_failed'}
  return result.returncode,value
 if p.get('inspect_only'):
  code,value=probe('compare-credentials' if p.get('credential_comparison') else 'inspect-current' if p.get('inspect_existing') else 'inspect')
  store.write_json('authentication-inspection-current.json',{'returncode':code,'inspection':value})
  print(json.dumps(value));raise SystemExit(code)
 run('systemctl','stop',timer)
 try:
  deadline=time.monotonic()+200
  while run('systemctl','show',job,'-p','ActiveState','--value').stdout.strip() in {'active','activating','reloading','deactivating'}:
   if time.monotonic()>deadline:raise RuntimeError('Earlier backup did not finish')
   time.sleep(1)
  before_backup=backup()
  code,before=probe('inspect')
  store.write_json('authentication-inspection-current.json',{'returncode':code,'inspection':before})
  assert code==0 and before['accepted'] is True
  before_record={'owner_generation':plan['owner_generation'],'before':before,'backup':before_backup,
   'recorded_at':datetime.datetime.now(datetime.timezone.utc).isoformat()}
  stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
  store.write_json('authentication-hardening-before-'+stamp+'.json',before_record)
  store.write_json('authentication-hardening-before.json',before_record)
  code,after=probe('apply',before['before_fingerprint'])
  accepted=code==0 and after.get('accepted') is True
  record={'owner_generation':plan['owner_generation'],'after':after,'accepted':accepted,
   'credentials_retained':accepted,'observed_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),
   'external_verification_pending':True}
  store.write_json('authentication-hardening-result-'+stamp+'.json',record)
  store.write_json('authentication-hardening-current.json',record)
  if not accepted:raise RuntimeError('Authentication change refused or failed; NAS result retained')
  after_backup=backup()
  record['post_change_backup']=after_backup
  record['post_change_backup_healthy']=True
  store.write_json('authentication-hardening-current.json',record)
  plan['authorized_authentication_hardening']={'receipt':'authentication-hardening-current.json',
   'credentials_retained':True,'owner_generation':plan['owner_generation'],'observed_at':record['observed_at']}
  store.write_json('migration-plan.json',plan)
  summary={'accepted':True,'credentials_retained':True,'fresh_password_login_proven':after['fresh_password_login_proven'],
   'unauthenticated_local_api_denied':after['fresh_cookie_free_denied'],
   'queue_unchanged':after['queue_unchanged'],'unrelated_preferences_unchanged':after['unrelated_preferences_unchanged'],
   'post_change_backup_healthy':True,'application_restarted':False}
 finally:
  if active:run('systemctl','start',timer)
 summary['backup_timer_restored']=not active or run('systemctl','is-active','--quiet',timer,check=False).returncode==0
 print(json.dumps(summary))
'''


FINALIZE = r'''
import datetime,json,sys
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
p=json.load(sys.stdin);proof=p['proof']
assert proof['accepted'] is True and proof['external_fresh_password_login_proven'] is True
assert proof['external_root_status']==200 and proof['external_cookie_free_api_status'] in {401,403}
assert proof['external_authenticated_api_status']==200 and proof['process_protected'] is True
assert proof['credential_values_recorded'] is False
with NASStore(p['nas_root'],'review/infrastructure/qbittorrent') as store:
 record=store.read_json('authentication-hardening-current.json');plan=store.read_json('migration-plan.json')
 assert record['accepted'] is True and record['post_change_backup_healthy'] is True
 assert record['owner_generation']==plan['owner_generation']==p['owner_generation']
 assert record['after']['fresh_password_login_proven'] is True
 record.update(external_verification_pending=False,external_verification=proof,
  external_verified_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
 store.write_json('authentication-hardening-current.json',record)
 plan['authorized_authentication_hardening'].update(external_verification_pending=False,
  external_verified_at=record['external_verified_at'])
 store.write_json('migration-plan.json',plan)
 print(json.dumps({'external_proof_recorded':True,'external_verification_pending':False}))
'''


def main(*, application_restarted=False):
    request = read_request()
    if request['host'] != 'agent.home.arpa':
        raise ValueError('Use only the current inspected downloader owner')
    payload = {key: request[key] for key in ('nas_root', 'expected_username', 'expected_password')}
    payload['inspect_only'] = request.get('inspect_only') is True
    payload['credential_comparison'] = request.get('credential_comparison') is True
    payload['inspect_existing'] = request.get('inspect_existing') is True
    payload['probe_source'] = (Path(__file__).parent / 'qbittorrent_authentication.py').read_text()
    result = ssh_admin.run(request['host'], PROGRAM, payload,
                           password=request.get('ssh_password'), timeout=600)
    transport.archive(request['host'], 'downloader-login-hardening-controller', result)
    if payload['inspect_only']:
        value = json.loads(result['stdout']) if result['stdout'].strip() else {'accepted':False,'error_code':'inspection_failed'}
        print(json.dumps(value), flush=True)
        raise SystemExit(result['returncode'])
    if result['returncode']:
        raise RuntimeError('Login hardening failed; diagnostics retained on NAS')
    metadata = transport.ssh_python('agent.home.arpa', r'''
import json,sys
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
with NASStore('/mnt/nas/Health/health-monitor','review/infrastructure/ingress') as store:
 config=store.read_json('current.json')['config']
 rows=[s for s in config['services'] if s['namespace']=='homelab-downloads'];assert len(rows)==1
 item=rows[0]
 url='http://'+item['address']+':'+str(item['port'])
with NASStore('/mnt/nas/Health/health-monitor','review/infrastructure/qbittorrent') as store:
 generation=store.read_json('authentication-hardening-current.json')['owner_generation']
 print(json.dumps({'url':url,'owner_generation':generation}))
''')
    external = subprocess.run(['systemd-run', '--user', '--pipe', '--quiet', '--wait', '--collect',
        '--unit=downloader-login-check-' + uuid.uuid4().hex[:12],
        '--property=MemorySwapMax=0', '--property=LimitCORE=0', '--property=RuntimeMaxSec=60s',
        'python3', '-c', EXTERNAL],
        input=json.dumps({**metadata, 'expected_username': request['expected_username'],
                          'expected_password': request['expected_password']}),
        capture_output=True, text=True, timeout=75)
    transport.archive(request['host'], 'downloader-login-external-verification',
        {'returncode': external.returncode, 'stdout': external.stdout, 'stderr': external.stderr})
    if external.returncode:
        raise RuntimeError('Hardened settings retained; external verification failed, see NAS')
    proof = json.loads(external.stdout)
    if proof.get('accepted') is not True:
        raise RuntimeError('External login not verified; alarm latch must remain set')
    finalized = transport.ssh_python(request['host'], FINALIZE, {
        'nas_root': request['nas_root'], 'owner_generation': metadata['owner_generation'], 'proof': proof})
    if finalized.get('external_proof_recorded') is not True:
        raise RuntimeError('External proof not published; NAS acceptance remains pending')
    print(json.dumps({**json.loads(result['stdout']), **proof,
                      'application_restarted': application_restarted}), flush=True)


if __name__ == '__main__':
    main()
