"""Bounded synthetic USB/Samba acceptance, without changing backup success state."""
import json
from pathlib import Path

from private_admin_input import read_request
import rollout_host_vpn as transport
from usb_backup_mounts_private import private_ssh, protect


WORKER = r"""
def load_nas_modules(modules):
 assert modules=={}

def diagnostic(p,name,document):
 import os,pathlib,sys
 sys.path.insert(0,'/usr/local/libexec/homelab-usb-backup')
 import usb_backup as b
 config=b.load_config('/etc/homelab-usb-backup/'+p['config_names'][0])
 fd=b.open_absolute(config['evidence_root'])
 try:
  guard=lambda descriptor:b.verify_network(descriptor,readonly=False,identity=config['evidence_identity'])
  guard(fd);b.write_json_at(fd,name,document,guard)
 finally:os.close(fd)

def _worker(p):
 import errno,hashlib,json,os,pathlib,shutil,subprocess,sys,time
 sys.path.insert(0,'/usr/local/libexec/homelab-usb-backup')
 import usb_backup as b
 configs=[b.load_config(str(path)) for path in sorted(pathlib.Path('/etc/homelab-usb-backup').glob('*.json'))
          if path.name in p['config_names']]
 assert len(configs)==2
 if p['action']=='copy':
  for config in configs:
   identifier=config['disk_id'];payload=('Synthetic USB backup acceptance '+identifier+'\n').encode()
   evidence=b.open_absolute(config['evidence_root'])
   try:
    b.verify_network(evidence,readonly=False,identity=config['evidence_identity'])
    fixture=b.open_child(evidence,'acceptance',create=True)
    try:directory=b.open_child(fixture,identifier,create=True)
    finally:os.close(fixture)
    try:
     file=os.open('probe.txt',os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600,dir_fd=directory)
     with os.fdopen(file,'wb') as out:out.write(payload);out.flush();os.fsync(out.fileno())
    finally:os.close(directory)
   finally:os.close(evidence)
   relative='Health/health-monitor/review/infrastructure/nas-backup/acceptance/'+identifier
   with b.checked_drive(config,create=True) as drive:
    history=b.open_child(drive['history'],'acceptance-'+identifier,create=True)
    try:
     for attempt in range(12):
      try:
       context=b.assignment(drive,config,relative,history);opened=context.__enter__();break
      except FileNotFoundError:
       if attempt==11:raise
       time.sleep(.5)
     try:
      source,target,older,name=opened;assert name is None
      args=b.rsync_arguments(source,target,older)
      result=subprocess.run(args,stdin=subprocess.DEVNULL,capture_output=True,pass_fds=(source,target,older),timeout=30)
      assert result.returncode==0
      fd=os.open('probe.txt',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=target)
      with os.fdopen(fd,'rb') as data:assert data.read()==payload
     finally:context.__exit__(None,None,None)
    finally:os.close(history)
  return {'synthetic_disk_copies_verified':2,'production_success_state_changed':False}
 if p['action']=='smb':
  if not shutil.which('smbclient'):
   result=subprocess.run(['apt-get','-y','--no-install-recommends','install','smbclient'],capture_output=True,timeout=120)
   assert result.returncode==0
  fd=os.memfd_create('usb-backup-smb-auth',os.MFD_CLOEXEC)
  try:
   os.write(fd,('username=megan\npassword='+p['share_password']+'\n').encode());os.lseek(fd,0,0)
   auth='/proc/self/fd/'+str(fd)
   base=['smbclient','--quiet','--authentication-file='+auth,'//k3s-cp-01.home.arpa/NASBackup']
   count=0
   for identifier in p['disk_ids']:
    relative='Health/health-monitor/review/infrastructure/nas-backup/acceptance/'+identifier+'/probe.txt'
    expected=('Synthetic USB backup acceptance '+identifier+'\n').encode()
    for attempt in range(8):
     result=subprocess.run(base+['-c','get '+relative+' -'],capture_output=True,pass_fds=(fd,),timeout=20)
     if result.returncode==0 and result.stdout==expected:break
     if attempt==7:
      diagnostic(p,'acceptance-smb-last-result.json',{'returncode':result.returncode,'stdout_hex':result.stdout.hex(),'stderr_hex':result.stderr.hex()})
      raise RuntimeError('Synthetic SMB read did not match')
     time.sleep(.5)
    count+=1
   forbidden='__usb_backup_readonly_probe'
   result=subprocess.run(base+['-c','mkdir '+forbidden],capture_output=True,pass_fds=(fd,),timeout=20)
   denied=b'ACCESS_DENIED' in result.stdout+result.stderr or b'MEDIA_WRITE_PROTECTED' in result.stdout+result.stderr
   if not denied and result.returncode==0:
    subprocess.run(base+['-c','rmdir '+forbidden],capture_output=True,pass_fds=(fd,),timeout=20)
    raise RuntimeError('SMB share unexpectedly writable')
   assert denied
   guest=subprocess.run(['smbclient','--quiet','-N','-U','guest','//k3s-cp-01.home.arpa/NASBackup','-c','quit'],capture_output=True,timeout=20)
   assert guest.returncode!=0
  finally:os.close(fd)
  return {'combined_share_files_verified':count,'smb_write_denied':True,'unauthenticated_share_denied':True}
 if p['action']=='cleanup':
  for config in configs:
   identifier=config['disk_id']
   for root in [pathlib.Path(config['destination_root'])/'Current',pathlib.Path(config['source_root'])]:
    if root==pathlib.Path(config['source_root']):continue
    leaf=root/'Health/health-monitor/review/infrastructure/nas-backup/acceptance'/identifier
    file=leaf/'probe.txt';expected=('Synthetic USB backup acceptance '+identifier+'\n').encode()
    if not file.exists():continue
    assert file.read_bytes()==expected;file.unlink()
    current=leaf
    while current!=root:
     try:current.rmdir()
     except OSError as error:
      if error.errno==errno.ENOTEMPTY:break
      raise
     current=current.parent
   evidence=pathlib.Path(config['evidence_root'])/'acceptance'/identifier
   file=evidence/'probe.txt'
   if file.exists():
    assert file.read_bytes()==('Synthetic USB backup acceptance '+identifier+'\n').encode()
    file.unlink();evidence.rmdir()
   history=pathlib.Path(config['destination_root'])/'History'/('acceptance-'+identifier)
   current=history/'Health/health-monitor/review/infrastructure/nas-backup/acceptance'/identifier
   while current.is_relative_to(history) and current.exists():
    try:current.rmdir()
    except OSError as error:
     if error.errno==errno.ENOTEMPTY:break
     raise
    if current==history:break
    current=current.parent
  return {'synthetic_fixtures_removed':2,'production_success_state_changed':False}
 raise ValueError('Unknown acceptance phase')

def worker(p):
 try:return _worker(p)
 except BaseException as error:
  import json,pathlib,traceback
  diagnostic(p,'acceptance-error-current.json',{'phase':p['action'],'error_type':type(error).__name__,'traceback':traceback.format_exc()})
  return {'accepted':False,'error_type':type(error).__name__,'phase':p['action']}
"""


def main():
    compile(WORKER, 'synthetic_usb_acceptance_worker', 'exec')
    protect()
    request = read_request()
    hosts = {'k3s-cp-01.home.arpa': ['cp01-4tb.json', 'cp01-8tb.json'],
             'k3s-worker-01.home.arpa': ['worker01-4tb.json', 'worker01-10tb.json']}
    outcomes = []
    def invoke(host, action, **extra):
        result = private_ssh(host, {'module': WORKER, 'nas_modules': {}, 'action': action,
                                   'config_names': hosts[host], **extra},
                             password=request.get('ssh_password') if host.startswith('k3s-worker') else None)
        transport.archive(host, 'usb-backup-acceptance-' + action, result)
        if result.get('accepted') is False:
            raise RuntimeError('USB acceptance phase failed; private evidence retained on NAS')
        return result
    try:
        for host in hosts: outcomes.append(invoke(host, 'copy'))
        outcomes.append(invoke('k3s-worker-01.home.arpa', 'smb', share_password=request['share_password'],
                               disk_ids=['cp01-4tb', 'cp01-8tb', 'worker01-4tb', 'worker01-10tb']))
    finally:
        for host in hosts: invoke(host, 'cleanup')
    transport.ssh_python('agent.home.arpa', r'''
import datetime,json,sys
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
p=json.load(sys.stdin)
assert sum(r.get('synthetic_disk_copies_verified',0) for r in p['results'])==4
assert any(r.get('combined_share_files_verified')==4 and r.get('smb_write_denied') is True
 and r.get('unauthenticated_share_denied') is True for r in p['results'])
with NASStore('/mnt/nas/Health/health-monitor','review/infrastructure/nas-backup') as store:
 store.write_json('usb-acceptance-current.json',{'accepted':True,'results':p['results'],
  'synthetic_fixtures_cleaned':True,'production_success_state_changed':False,
  'observed_at':datetime.datetime.now(datetime.timezone.utc).isoformat()})
print(json.dumps({'acceptance_recorded':True}))
''', {'results': outcomes})
    print(json.dumps({'acceptance': outcomes, 'synthetic_fixtures_cleaned': True}), flush=True)


if __name__ == '__main__': main()
