"""Controlled stopped-owner password configuration for an explicit short login.

This is manual source-compatible configuration, not an API password setter.
Original Docker credentials remain untouched. New plaintext credentials and
recovery evidence are written only to guarded NAS storage.
"""
import json
from pathlib import Path
import sys

from private_admin_input import read_request
import rollout_host_vpn as transport
import ssh_admin
import harden_qbittorrent_login_private as harden


PREPARE = r'''
import ctypes,datetime,hashlib,json,os,pathlib,re,resource,subprocess,sys,time,uuid
resource.setrlimit(resource.RLIMIT_CORE,(0,0));libc=ctypes.CDLL(None)
assert libc.prctl(4,0,0,0,0)==0 and libc.prctl(3,0,0,0,0)==0
p=json.load(sys.stdin);sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
def run(*args,timeout=45,input=None,check=True):return subprocess.run(args,input=input,capture_output=True,text=True,check=check,timeout=timeout)
with NASStore(p['nas_root'],'review/infrastructure/qbittorrent') as store:
 plan=store.read_json('migration-plan.json')
 rows=json.loads(run('k3s','crictl','ps','-o','json').stdout)['containers']
 rows=[r for r in rows if r.get('labels',{}).get('io.kubernetes.pod.namespace')=='homelab-downloads']
 assert len(rows)==2 and {r['metadata']['name'] for r in rows}=={'qbittorrent','maintenance'} and len({r['podSandboxId'] for r in rows})==1
 maintenance=next(r for r in rows if r['metadata']['name']=='maintenance')
 inspected=run('k3s','crictl','exec','-i',maintenance['id'],'python3','-c',p['probe'],input=json.dumps({
  'mode':'inspect-current','port':plan['settings']['webui_port'],'expected_username':p['expected_username'],'expected_password':p['expected_password']}))
 before=json.loads(inspected.stdout);assert before['accepted'] and before['fresh_password_login_proven']
 ids=[r['id'] for r in plan['source_containers']]
 old=run('docker','inspect','--format','{{.State.Running}} {{.State.Pid}} {{.HostConfig.RestartPolicy.Name}}',*ids).stdout.splitlines()
 assert len(old)==5 and all(r=='false 0 no' for r in old)
 vpn=json.loads(pathlib.Path('/run/homelab-vpn/status.json').read_text())
 assert vpn['healthy'] and vpn['guard_enforced'] and vpn['double_vpn'] and not vpn['direct_fallback'] and -30<=time.time()-vpn['timestamp']<=90
 config=pathlib.Path(plan['candidate_state_roots']['config']);assert config.resolve(strict=True)==config
 candidates=[];seen=0
 for directory,dirs,files in os.walk(config,followlinks=False):
  dirs[:]=[d for d in dirs if not pathlib.Path(directory,d).is_symlink() and d not in {'logs','__pycache__'}]
  seen+=len(files)+len(dirs);assert seen<=4096
  if 'qBittorrent.conf' in files:candidates.append(pathlib.Path(directory,'qBittorrent.conf'))
 assert len(candidates)==1 and candidates[0].resolve(strict=True)==candidates[0]
 definition=next(v for v in plan['settings']['containers'] if v['role']=='maintenance')
 secret=next(v['source'] for v in definition['mounts'] if v['destination']=='/run/secrets/qb_password')
 timer='homelab-qbittorrent-backup.timer';job='homelab-qbittorrent-backup.service'
 active=run('systemctl','is-active','--quiet',timer,check=False).returncode==0
 run('systemctl','stop',timer)
 try:
  deadline=time.monotonic()+200
  while run('systemctl','show',job,'-p','ActiveState','--value').stdout.strip() in {'active','activating','reloading','deactivating'}:
   if time.monotonic()>deadline:raise RuntimeError('Backup still running')
   time.sleep(1)
  started=time.time();run('systemctl','start',job,timeout=195)
  backup=json.loads(pathlib.Path('/run/homelab-services/qbittorrent-backup.json').read_text())
  assert backup['healthy'] and backup['timestamp']>=started-2
  record={'owner_generation':plan['owner_generation'],'deployment_uid':plan['deployment_uid'],
   'old_secret_path':secret,'configuration_path':str(candidates[0]),'backup_timer_was_active':active,
   'before_probe':before,'backup':backup,'plan_fingerprint':hashlib.sha256(json.dumps(plan,sort_keys=True).encode()).hexdigest(),
   'run_name':'password-rotation-'+uuid.uuid4().hex,'prepared_at':time.time()}
  try:previous=store.read_json('password-rotation-preparation.json')
  except FileNotFoundError:previous={}
  candidates=[]
  if previous.get('owner_generation')==plan['owner_generation'] and re.fullmatch(r'password-rotation-[0-9a-f]{32}',previous.get('run_name','')):
   candidates.append(previous['run_name'])
   candidates.extend(v for v in previous.get('previous_inactive_credential_candidates',[]) if re.fullmatch(r'password-rotation-[0-9a-f]{32}',v))
  assert len(set(candidates))<=20
  record['previous_inactive_credential_candidates']=sorted(set(candidates))
  store.write_json('password-rotation-preparation.json',record)
 except BaseException:
  if active:run('systemctl','start',timer)
  raise
 print(json.dumps(record))
'''


WORKER = r'''
import ctypes,hashlib,json,os,pathlib,stat,subprocess,sys,time,types
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from qbittorrent_state import protect_backup_process
protection=protect_backup_process()
from service_state import NASStore
from backup_k3s import atomic_write
p=json.load(sys.stdin);assert os.geteuid()==0
module=types.ModuleType('password_configuration');exec(p['helper'],module.__dict__)
proof=p['zero_proof'];assert proof['desired_replicas']==0 and proof['controllers_observed_zero'] and proof['pods_deleted']
assert 0<=time.time()-proof['verified_at']<=120
def runtime_zero():
 for command,key in [(('ps','-a'),'containers'),(('pods',),'items')]:
  r=subprocess.run(['k3s','crictl',*command,'-o','json'],capture_output=True,text=True,check=True,timeout=30)
  values=json.loads(r.stdout)[key]
  selected=[v for v in values if v.get('labels',{}).get('io.kubernetes.pod.namespace')=='homelab-downloads' or v.get('metadata',{}).get('namespace')=='homelab-downloads']
  known=set(proof['known_pod_uids'])
  for value in selected:
   if key=='containers':
    assert value['state']=='CONTAINER_EXITED' and value['labels'].get('io.kubernetes.pod.uid') in known
    operation='rm'
   else:
    assert value['state']=='SANDBOX_NOTREADY' and value['metadata']['uid'] in known
    operation='rmp'
   subprocess.run(['k3s','crictl',operation,value['id']],capture_output=True,check=True,timeout=30)
  again=json.loads(subprocess.run(['k3s','crictl',*command,'-o','json'],capture_output=True,text=True,check=True,timeout=30).stdout)[key]
  assert not any(v.get('labels',{}).get('io.kubernetes.pod.namespace')=='homelab-downloads' or v.get('metadata',{}).get('namespace')=='homelab-downloads' for v in again)
runtime_zero()
def publish(path,data,info):
 pending=path.with_name('.'+path.name+'.password-pending')
 fd=os.open(pending,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,stat.S_IMODE(info.st_mode))
 try:
  with os.fdopen(fd,'wb') as stream:
   os.fchown(stream.fileno(),info.st_uid,info.st_gid);os.fchmod(stream.fileno(),stat.S_IMODE(info.st_mode))
   stream.write(data);stream.flush();os.fsync(stream.fileno())
  os.replace(pending,path)
  parent=os.open(path.parent,os.O_DIRECTORY|os.O_NOFOLLOW)
  try:os.fsync(parent)
  finally:os.close(parent)
 finally:
  if pending.exists():pending.unlink()
with NASStore(p['nas_root'],'review/infrastructure/qbittorrent') as store:
 prep=store.read_json('password-rotation-preparation.json');plan=store.read_json('migration-plan.json')
 assert prep['owner_generation']==plan['owner_generation'] and proof['deployment_uid']==prep['deployment_uid']
 path=pathlib.Path(prep['configuration_path']);assert path.resolve(strict=True)==path and path.is_relative_to(pathlib.Path(plan['candidate_state_roots']['config']))
 pending_recovery=path.with_name('qBittorrent_new.conf')
 assert not pending_recovery.exists() or pending_recovery.stat().st_size==0
 descriptor=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
 with os.fdopen(descriptor,'rb') as stream:
  info=os.fstat(stream.fileno());assert stat.S_ISREG(info.st_mode) and info.st_size<=2*1024*1024
  current=stream.read(2*1024*1024+1);assert len(current)<=2*1024*1024
 with NASStore(p['nas_root'],'review/infrastructure/qbittorrent/'+prep['run_name']) as recovery:
  if p['action']=='apply':
   assert hashlib.sha256(json.dumps(plan,sort_keys=True).encode()).hexdigest()==prep['plan_fingerprint']
   updated=module.rotate_password_ini(current,p['expected_password'])
   recovery.write_json('plan-before.json',plan)
   recovery.write_json('manifest-before.json',store.read_json('candidate-inactive.json'))
   atomic_write(recovery.fd,'configuration-before.bin',[current])
   assert recovery.read_bytes('configuration-before.bin',max_bytes=2*1024*1024)==current
   secret=recovery.read_json('secret-ready.json')
   assert secret['owner_generation']==plan['owner_generation'] and secret['nonroot_secret_read_verified'] and secret['unrelated_user_secret_open_denied']
   new_secret=secret['new_secret_path']
   assert new_secret==str(pathlib.Path(p['nas_root'])/'review/infrastructure/qbittorrent'/prep['run_name']/'credentials/qb-password')
   secret_path=pathlib.Path(new_secret);assert secret_path.resolve(strict=True)==secret_path
   definition=next(v for v in plan['settings']['containers'] if v['role']=='maintenance')
   secret_info=secret_path.stat();assert secret_info.st_uid==definition['uid'] and secret_info.st_gid==definition['gid'] and not stat.S_IMODE(secret_info.st_mode)&0o077
   assert secret_path.read_bytes()==(p['expected_password']+'\n').encode()
   record={'owner_generation':plan['owner_generation'],'old_secret_path':prep['old_secret_path'],
    'new_secret_path':new_secret,'configuration_path':str(path),'before_configuration_sha256':hashlib.sha256(current).hexdigest(),
    'after_configuration_sha256':hashlib.sha256(updated).hexdigest(),'process_protection':protection,
    'manual_source_compatible_configuration':True,'original_docker_secret_untouched':True,'phase':'prepared'}
   record['nonroot_secret_read_verified']=True
   record['unrelated_user_secret_open_denied']=True
   recovery.write_json('rotation.json',record)
   runtime_zero();publish(path,updated,info)
   definition=next(v for v in plan['settings']['containers'] if v['role']=='maintenance')
   mount=next(v for v in definition['mounts'] if v['destination']=='/run/secrets/qb_password')
   assert mount['source']==prep['old_secret_path'];mount['source']=new_secret
   manifest=store.read_json('candidate-inactive.json')
   deployment=next(v for v in manifest['items'] if v['kind']=='Deployment')
   container=next(v for v in deployment['spec']['template']['spec']['containers'] if v['name']=='maintenance')
   volume_name=next(v['name'] for v in container['volumeMounts'] if v['mountPath']=='/run/secrets/qb_password')
   volume=next(v for v in deployment['spec']['template']['spec']['volumes'] if v['name']==volume_name)
   assert volume['hostPath']['path']==prep['old_secret_path'];volume['hostPath']['path']=new_secret
   store.write_json('migration-plan.json',plan);store.write_json('candidate-inactive.json',manifest)
   record['phase']='configuration-published';recovery.write_json('rotation.json',record)
  elif p['action']=='rollback':
   try:record=recovery.read_json('rotation.json')
   except FileNotFoundError:
    print(json.dumps({'new_secret_path':prep['old_secret_path'],'old_secret_path':prep['old_secret_path'],
     'configuration_published':False,'rolled_back':True,'no_change_to_rollback':True}));raise SystemExit(0)
   original=recovery.read_bytes('configuration-before.bin',max_bytes=2*1024*1024)
   assert hashlib.sha256(current).hexdigest() in {record['before_configuration_sha256'],record['after_configuration_sha256']}
   runtime_zero();publish(path,original,info)
   store.write_json('migration-plan.json',recovery.read_json('plan-before.json'))
   store.write_json('candidate-inactive.json',recovery.read_json('manifest-before.json'))
   record['phase']='rolled-back';recovery.write_json('rotation.json',record)
  else:raise ValueError('Unknown stopped-owner action')
  store.write_json('password-rotation-current.json',record)
  print(json.dumps({'new_secret_path':record['new_secret_path'],'old_secret_path':record['old_secret_path'],
   'configuration_published':p['action']=='apply','rolled_back':p['action']=='rollback'}))
'''


RUN_WORKER = r'''
import json,subprocess,sys,uuid
p=json.load(sys.stdin)
r=subprocess.run(['systemd-run','--pipe','--quiet','--wait','--collect','--unit=qbittorrent-password-config-'+uuid.uuid4().hex[:12],
 '--property=MemorySwapMax=0','--property=MemoryMax=512M','--property=LimitCORE=0','--property=RuntimeMaxSec=90s',
 'python3','-c',p['worker']],input=json.dumps(p['payload']),capture_output=True,text=True,timeout=105)
sys.stdout.write(r.stdout);sys.stderr.write(r.stderr);raise SystemExit(r.returncode)
'''


PREFLIGHT = r'''
import json,os,pathlib,stat,sys,types
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from qbittorrent_state import protect_backup_process
protect_backup_process()
p=json.load(sys.stdin);path=pathlib.Path(p['configuration_path'])
assert path.resolve(strict=True)==path
fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
with os.fdopen(fd,'rb') as stream:
 info=os.fstat(stream.fileno());assert stat.S_ISREG(info.st_mode) and info.st_size<=2*1024*1024
 data=stream.read(2*1024*1024+1);assert len(data)<=2*1024*1024
module=types.ModuleType('password_configuration');exec(p['helper'],module.__dict__)
updated=module.rotate_password_ini(data,p['expected_password'])
assert isinstance(updated,bytes) and updated!=data
print(json.dumps({'configuration_format_verified':True,'configuration_changed':False}))
'''


PREPARE_SECRET = r'''
import json,sys,types
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from qbittorrent_state import protect_backup_process
protect_backup_process()
p=json.load(sys.stdin)
from service_state import NASStore
with NASStore(p['nas_root'],'review/infrastructure/qbittorrent') as store:
 prep=store.read_json('password-rotation-preparation.json');plan=store.read_json('migration-plan.json')
mount=types.ModuleType('credential_nas_mount');sys.modules[mount.__name__]=mount;exec(p['mount_helper'],mount.__dict__)
secret=types.ModuleType('qbittorrent_secret_storage');sys.modules[secret.__name__]=secret;exec(p['secret_helper'],secret.__dict__)
result=secret.prepare_secret(p['nas_root'],prep,plan,p['expected_password'],mount)
print(json.dumps({'secret_prepared':True,'nas_only':result['nas_only'],
 'nonroot_secret_read_verified':result['nonroot_secret_read_verified'],
 'unrelated_user_secret_open_denied':result['unrelated_user_secret_open_denied']}))
'''


CLUSTER = r'''
import json,subprocess,sys
p=json.load(sys.stdin)
def run(*args,input=None,timeout=45):return subprocess.run(['k3s','kubectl',*args],input=input,capture_output=True,text=True,check=True,timeout=timeout).stdout
deployment=json.loads(run('get','deployment','qbittorrent','-n','homelab-downloads','-o','json'))
assert deployment['metadata']['uid']==p['deployment_uid'] and deployment['spec']['replicas']==0
if p['action']=='patch':
 pod=deployment['spec']['template']['spec'];container=next(v for v in pod['containers'] if v['name']=='maintenance')
 volume_name=next(v['name'] for v in container['volumeMounts'] if v['mountPath']=='/run/secrets/qb_password' and v['readOnly'])
 index=next(i for i,v in enumerate(pod['volumes']) if v['name']==volume_name)
 target='/spec/template/spec/volumes/'+str(index)+'/hostPath/path'
 current=pod['volumes'][index]['hostPath']['path']
 if current==p['new_path']:
  print(json.dumps({'completed':True,'already_configured':True}));raise SystemExit(0)
 assert current==p['old_path']
 patch=[{'op':'test','path':'/metadata/uid','value':p['deployment_uid']},
  {'op':'test','path':'/spec/replicas','value':0},{'op':'test','path':target,'value':p['old_path']},
  {'op':'replace','path':target,'value':p['new_path']}]
 run('patch','deployment','qbittorrent','-n','homelab-downloads','--type=json','--dry-run=server','-p',json.dumps(patch))
 run('patch','deployment','qbittorrent','-n','homelab-downloads','--type=json','-p',json.dumps(patch))
elif p['action']=='start':
 run('scale','deployment/qbittorrent','-n','homelab-downloads','--replicas=1')
 run('rollout','status','deployment/qbittorrent','-n','homelab-downloads','--timeout=180s',timeout=195)
else:raise ValueError('Unknown same-owner action')
print(json.dumps({'completed':True}))
'''


FINISH = r'''
import json,subprocess,sys,time
p=json.load(sys.stdin);sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
with NASStore(p['nas_root'],'review/infrastructure/qbittorrent') as store:
 prep=store.read_json('password-rotation-preparation.json')
 if p.get('accepted'):
  record=store.read_json('password-rotation-current.json');record.update(accepted=True,
   fresh_password_login_proven=True,completed_at=time.time())
  store.write_json('password-rotation-current.json',record)
 if prep['backup_timer_was_active']:
  subprocess.run(['systemctl','start','homelab-qbittorrent-backup.timer'],capture_output=True,check=True,timeout=30)
print(json.dumps({'backup_timer_restored':True}))
'''


FORMAT = r'''
import base64,json,pathlib,sys
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from qbittorrent_state import protect_backup_process
protect_backup_process()
p=json.load(sys.stdin)
from service_state import NASStore
with NASStore(p['nas_root'],'review/infrastructure/qbittorrent') as store:
 prep=store.read_json('password-rotation-preparation.json')
 path=pathlib.Path(prep['configuration_path']);assert path.resolve(strict=True)==path and path.stat().st_size<=2*1024*1024
 section=b'';lines=[]
 for line in path.read_bytes().splitlines():
  stripped=line.strip()
  if stripped.startswith(b'[') and stripped.endswith(b']'):section=stripped[1:-1]
  if b'=' in line and line.split(b'=',1)[0].strip().lower().endswith(b'password_pbkdf2'):
   key,value=line.split(b'=',1);lines.append((section,key.strip(),value.strip()))
 if len(lines)!=1:
  print(json.dumps({'password_key_count':len(lines)}));raise SystemExit(0)
 section,key,value=lines[0];quoted=value.startswith(b'"') and value.endswith(b'"')
 if quoted:value=value[1:-1]
 wrapper=value.startswith(b'@ByteArray(') and value.endswith(b')')
 if wrapper:value=value[11:-1]
 parts=value.split(b':');lengths=[]
 for part in parts:
  try:lengths.append(len(base64.b64decode(part,validate=True)))
  except Exception:lengths.append(-1)
 result={'password_key_count':1,'section_preferences':section==b'Preferences','section_webui':section==b'WebUI',
  'key_has_webui_prefix':key.startswith(b'WebUI'),'key_unqualified':key==b'Password_PBKDF2',
  'key_backslashes':key.count(bytes([92])),'quoted':quoted,'byte_array_wrapper':wrapper,'contains_escape':b'\\' in value,
  'parts':len(parts),'decoded_lengths':lengths}
 store.write_json('password-format-diagnostic.json',result)
 print(json.dumps(result))
'''


PERMISSIONS = r'''
import ctypes,json,os,pathlib,pwd,sys
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from qbittorrent_state import protect_backup_process
protect_backup_process();p=json.load(sys.stdin)
from service_state import NASStore
with NASStore(p['nas_root'],'review/infrastructure/qbittorrent') as store:
 prep=store.read_json('password-rotation-preparation.json');plan=store.read_json('migration-plan.json')
 definition=next(v for v in plan['settings']['containers'] if v['role']=='maintenance')
 path=pathlib.Path(p['nas_root'])/'review/infrastructure/qbittorrent'/prep['run_name']/'qb-password'
 results=[]
 for uid,gid in [(definition['uid'],definition['gid']),(65534,65534)]:
  child=os.fork()
  if child==0:
   try:
    os.setgroups([]);os.setgid(gid);os.setuid(uid);assert ctypes.CDLL(None).prctl(4,0,0,0,0)==0
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW);os.close(fd);os._exit(0)
   except PermissionError:os._exit(1)
   except BaseException:os._exit(2)
  _,status=os.waitpid(child,0);results.append(os.waitstatus_to_exitcode(status))
 record={'maintenance_can_open':results[0]==0,'other_user_denied':results[1]==1,'other_user_can_open':results[1]==0,
  'credential_contents_read':False}
 store.write_json('password-secret-effective-permissions.json',record)
 print(json.dumps(record))
'''


def main():
    request=read_request();tools=Path(__file__).parent
    if request['host']!='agent.home.arpa':raise ValueError('Use the current inspected owner')
    base={key:request[key] for key in ('nas_root','expected_username','expected_password')}
    def host(program,payload,phase,timeout=300,target=None):
        target=target or request['host']
        result=ssh_admin.run(target,program,payload,password=request.get('ssh_password') if target==request['host'] else None,timeout=timeout)
        transport.archive(target,'password-rotation-'+phase,result)
        if result['returncode']:raise RuntimeError('Password configuration operation failed; NAS receipt retained')
        return json.loads(result['stdout'])
    if request.get('inspect_format'):
        print(json.dumps(host(RUN_WORKER,{'worker':FORMAT,'payload':{'nas_root':request['nas_root']}},'format')))
        return
    if request.get('inspect_permissions'):
        print(json.dumps(host(RUN_WORKER,{'worker':PERMISSIONS,'payload':{'nas_root':request['nas_root']}},'effective-permissions')))
        return
    prep=host(PREPARE,{**base,'probe':(tools/'qbittorrent_authentication.py').read_text()},'prepare')
    stopped=False;stop_attempted=False;written=False;patched=False;verified=False
    def stop():
        return host((tools/'qbittorrent_cluster_action.py').read_text(),
            {'action':'stop-candidate','expected_deployment_uid':prep['deployment_uid']},'stop',timeout=1900,target='k3s-cp-01.home.arpa')['api_zero_proof']
    def worker(action,proof):
        proof=host((tools/'qbittorrent_cluster_action.py').read_text(),
            {'action':'assert-zero','expected_deployment_uid':prep['deployment_uid'],'known_pod_uids':proof['known_pod_uids']},
            action+'-zero',target='k3s-cp-01.home.arpa')['api_zero_proof']
        return host(RUN_WORKER,{'worker':WORKER,'payload':{**base,'action':action,'zero_proof':proof,
            'helper':(tools/'qbittorrent_password_config.py').read_text(),
            'mount_helper':(tools/'credential_nas_mount.py').read_text()}},action)
    def cluster(action,**extra):
        return host(CLUSTER,{'action':action,'deployment_uid':prep['deployment_uid'],**extra},action,target='k3s-cp-01.home.arpa')
    try:
        host(RUN_WORKER,{'worker':PREFLIGHT,'payload':{'configuration_path':prep['configuration_path'],
            'expected_password':request['expected_password'],'helper':(tools/'qbittorrent_password_config.py').read_text()}},'configuration-preflight')
        host(RUN_WORKER,{'worker':PREPARE_SECRET,'payload':{**base,
            'mount_helper':(tools/'credential_nas_mount.py').read_text(),
            'secret_helper':(tools/'qbittorrent_secret_storage.py').read_text()}},'secret-preflight')
        stop_attempted=True
        zero=stop();stopped=True
        # Rollback can recover even an interrupted publication using its NAS record.
        written=True;changed=worker('apply',zero)
        cluster('patch',old_path=changed['old_secret_path'],new_path=changed['new_secret_path']);patched=True
        stopped=False;cluster('start')
        # Fresh local denial/login is proved before enabling normal publication.
        checked=host(harden.PROGRAM,{**base,'inspect_only':True,'probe_source':(tools/'qbittorrent_authentication.py').read_text()},'verify')
        if not checked.get('fresh_password_login_proven'):raise RuntimeError('Requested password not proven')
        verified=True
        host(FINISH,{**base,'accepted':True},'finish')
    except BaseException:
        if not stop_attempted:
            host(FINISH,{**base,'accepted':False},'preflight-finish')
            raise
        if not verified:
            if not stopped:zero=stop();stopped=True
            if written:
                restored=worker('rollback',zero)
                cluster('patch',old_path=restored['new_secret_path'],new_path=restored['old_secret_path'])
            cluster('start');stopped=False
            host(FINISH,{**base,'accepted':False},'rollback-finish')
        raise
    harden.read_request=lambda:request
    harden.main(application_restarted=True)


if __name__=='__main__':main()
