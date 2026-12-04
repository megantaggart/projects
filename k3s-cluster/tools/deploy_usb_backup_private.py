"""Install one inspected USB backup host from its NAS-only deployment plan.

Private PTY stdin supplies host, ssh_password, share_password and start_copy.
Passwords never enter argv, rendered files, ordinary output or this repository.
Disk formatting and mount/credential bootstrap are deliberately separate steps.
"""

import json
from pathlib import Path
import shlex
import subprocess
import uuid

from private_admin_input import read_request
import render_usb_backup
import rollout_host_vpn as transport
from usb_backup_mounts_private import AUTH_WRAPPER


def protect_controller():
    """Require the caller's protected WSL unit before private input or NAS data."""
    import ctypes
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    libc = ctypes.CDLL(None)
    if libc.prctl(4, 0, 0, 0, 0) != 0 or libc.prctl(3, 0, 0, 0, 0) != 0:
        raise RuntimeError('Controller process protection failed')
    relative = next(line.split(':', 2)[2] for line in Path('/proc/self/cgroup').read_text().splitlines()
                    if line.startswith('0::'))
    group = Path('/sys/fs/cgroup') / relative.lstrip('/')
    if (not group.resolve().is_relative_to(Path('/sys/fs/cgroup'))
            or (group / 'memory.swap.max').read_text().strip() != '0'
            or (group / 'memory.swap.current').read_text().strip() != '0'):
        raise RuntimeError('Run the controller inside a zero-swap WSL service')


INSTALL = r"""
import base64,ctypes,datetime,hashlib,json,os,pathlib,pwd,re,resource,shutil,socket,stat,subprocess,sys,time,uuid
resource.setrlimit(resource.RLIMIT_CORE,(0,0));libc=ctypes.CDLL(None)
assert libc.prctl(4,0,0,0,0)==0 and libc.prctl(3,0,0,0,0)==0
relative=next(v.split(':',2)[2] for v in pathlib.Path('/proc/self/cgroup').read_text().splitlines() if v.startswith('0::'))
group=pathlib.Path('/sys/fs/cgroup')/relative.lstrip('/')
assert (group/'memory.swap.max').read_text().strip()=='0' and (group/'memory.swap.current').read_text().strip()=='0'
assert pathlib.Path('/proc/sys/kernel/core_pattern').read_text().strip()=='|/bin/false'
p=json.load(sys.stdin);assert socket.gethostname().split('.')[0]==p['node']
assert p['node'] in {'k3s-cp-01','k3s-worker-01'}
record={'started_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'node':p['node'],'operations':[]}
runtime={'__name__':'usb_backup_install_validation'};exec(compile(p['code']['usb_backup.py'],'usb_backup.py','exec'),runtime)
evidence_roots={d['evidence_root'] for d in p['config']['drives']};assert len(evidence_roots)==1
evidence=runtime['open_absolute'](next(iter(evidence_roots)));runtime['verify_network'](evidence,readonly=False)
identifier='deployment-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'-'+uuid.uuid4().hex[:12]
os.mkdir(identifier,mode=0o700,dir_fd=evidence)
recovery=os.open(identifier,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=evidence)
def evidence_json(name,value):
 runtime['verify_network'](recovery,readonly=False)
 namepart='.'+uuid.uuid4().hex
 fd=os.open(namepart,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600,dir_fd=recovery)
 try:
  with os.fdopen(fd,'w') as output:json.dump(value,output,indent=2);output.flush();os.fsync(output.fileno())
  os.replace(namepart,name,src_dir_fd=recovery,dst_dir_fd=recovery);os.fsync(recovery)
 finally:
  try:os.unlink(namepart,dir_fd=recovery)
  except FileNotFoundError:pass
def run(args,*,timeout=45,check=True,input=None):
 result=subprocess.run(args,input=input,capture_output=True,text=True,timeout=timeout)
 record['operations'].append({'argv':args,'returncode':result.returncode,'stdout':result.stdout,'stderr':result.stderr})
 if check and result.returncode:raise RuntimeError('host_operation_failed')
 return result
def write(path,body,mode,*,owner=0,group=0):
 path=pathlib.Path(path);parent=path.parent
 parent.mkdir(mode=0o755,parents=True,exist_ok=True)
 assert parent.resolve(strict=True)==parent and not path.is_symlink()
 info=parent.stat();assert info.st_uid==0 and not stat.S_IMODE(info.st_mode)&0o022
 temp=parent/('.usb-backup-install-'+uuid.uuid4().hex)
 fd=os.open(temp,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,mode)
 try:
  with os.fdopen(fd,'wb') as output:
   os.fchmod(output.fileno(),mode);os.fchown(output.fileno(),owner,group)
   output.write(body if isinstance(body,bytes) else body.encode());output.flush();os.fsync(output.fileno())
  os.replace(temp,path)
  directory=os.open(parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
  try:os.fsync(directory)
  finally:os.close(directory)
 finally:temp.unlink(missing_ok=True)
allowed_prefixes=('/etc/homelab-usb-backup/','/etc/systemd/system/homelab-usb-backup-',
 '/etc/exports.d/homelab-usb-backup.exports','/etc/samba/smb-usb-backup.conf')
files=p['rendered']['files'];assert all(any(name.startswith(prefix) for prefix in allowed_prefixes) or
 (name.startswith('/etc/systemd/system/') and name.endswith('.mount')) for name in files)
assert all(pathlib.Path(name).is_absolute() and '..' not in pathlib.Path(name).parts for name in files)
for name,source in p['code'].items():
 assert name in {'usb_backup.py','render_usb_backup.py'};compile(source,name,'exec')
 files['/usr/local/libexec/homelab-usb-backup/'+name]=source
smb_unit='homelab-usb-backup-smb.service'
files['/etc/systemd/system/'+smb_unit]='''[Unit]
Description=Authenticated read-only USB backup browsing
Wants=network-online.target
After=network-online.target
[Service]
Type=simple
User=root
Group=root
UMask=0077
RuntimeDirectory=samba
RuntimeDirectoryMode=0755
RuntimeDirectoryPreserve=yes
ExecStart=/usr/sbin/smbd --foreground --no-process-group --configfile=/etc/samba/smb-usb-backup.conf
Restart=always
RestartSec=5
LimitCORE=0
MemorySwapMax=0
MemoryMax=512M
PrivateTmp=true
NoNewPrivileges=true
StandardOutput=null
StandardError=null
KillMode=control-group
[Install]
WantedBy=multi-user.target
'''
before={};written=[];activated=False
try:
 assert shutil.which('testparm') and shutil.which('smbpasswd') and pathlib.Path('/usr/sbin/smbd').is_file()
 help_text=run(['/usr/sbin/smbd','--help']).stdout
 assert all(flag in help_text for flag in ['--foreground','--no-process-group','--configfile'])
 account=pwd.getpwnam(p['config']['share_user']);assert account.pw_uid==1000 and account.pw_gid==1000
 for drive in p['config']['drives']:
  assert 'source_paths' not in drive and 'exclude_paths' not in drive,'private_assignments_must_remain_on_nas'
  runtime['validate_config'](drive)
 defaults=pathlib.Path('/etc/samba/smb.conf')
 if defaults.exists():
  parsed=run(['testparm','-s',str(defaults)])
  sections=set(re.findall(r'^\[([^\]]+)\]',parsed.stdout,re.M))
  assert sections <= {'global','printers','print$'},'existing_nonbackup_samba_shares'
 if p['config'].get('nfs_clients'):
  other_exports=[pathlib.Path('/etc/exports'),*pathlib.Path('/etc/exports.d').glob('*.exports')]
  for export in other_exports:
   if not export.exists() or export.name=='homelab-usb-backup.exports':continue
   assert not any(line.strip() and not line.lstrip().startswith('#') for line in export.read_text().splitlines()),'existing_nonbackup_nfs_exports'
 for filename in files:
  target=pathlib.Path(filename);assert not target.is_symlink()
  if target.exists():
   info=target.stat();assert stat.S_ISREG(info.st_mode) and info.st_uid==0
   data=target.read_bytes();assert len(data)<=16*1024*1024
   before[filename]={'exists':True,'mode':stat.S_IMODE(info.st_mode),'uid':info.st_uid,'gid':info.st_gid,
    'sha256':hashlib.sha256(data).hexdigest(),'bytes_b64':base64.b64encode(data).decode()}
  else:before[filename]={'exists':False}
 evidence_json('owned-files-before.json',before)
 for filename,body in files.items():
  mode=0o755 if filename.startswith('/usr/local/libexec/') else 0o644 if filename.startswith('/etc/systemd/system/') else 0o600
  write(filename,body,mode);written.append(filename)
 for filename in files:
  if filename.startswith('/etc/systemd/system/'):
   run(['systemd-analyze','verify',filename])
 run(['testparm','-s','/etc/samba/smb-usb-backup.conf'])
 for drive in p['config']['drives']:
  run(['python3','/usr/local/libexec/homelab-usb-backup/usb_backup.py','--config',
   '/etc/homelab-usb-backup/'+drive['disk_id']+'.json','--check'],timeout=75)
  assignments=runtime['resolve_assignments'](drive,evidence)
  with runtime['checked_drive'](drive) as checked:
   for relative in assignments['source_paths']:
    parts=runtime['relative_path'](relative);parent=os.dup(checked['source'])
    try:
     for component in parts[:-1]:
      child=runtime['open_child'](parent,component);os.close(parent);parent=child
      runtime['verify_network'](parent,readonly=True,identity=drive.get('source_identity'))
     leaf=os.open(parts[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
     try:
      runtime['verify_network'](leaf,readonly=True,identity=drive.get('source_identity'))
      info=os.fstat(leaf);assert stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)
     finally:os.close(leaf)
    finally:os.close(parent)
 gateway=p['config'].get('gateway')
 if gateway:
  point=pathlib.Path(gateway['mountpoint']);point.mkdir(mode=0o000,parents=True,exist_ok=True)
  assert point.resolve(strict=True)==point
  if not os.path.ismount(point):point.chmod(0o000)
  for branch in gateway.get('remote_branches',[]):
   point=pathlib.Path(branch['path']);point.mkdir(mode=0o700,parents=True,exist_ok=True)
   assert point.resolve(strict=True)==point
   if not os.path.ismount(point):point.chmod(0o700)
 run(['systemctl','daemon-reload']);activated=True
 for unit in ['smbd.service','nmbd.service']:
  run(['systemctl','disable','--now',unit],check=False)
 password=p.pop('share_password');assert isinstance(password,str) and password and '\n' not in password and '\r' not in password
 run(['smbpasswd','-s','-a',account.pw_name],input=password+'\n'+password+'\n');del password
 if '/etc/exports.d/homelab-usb-backup.exports' in files:
  run(['systemctl','enable','--now','nfs-server.service']);run(['exportfs','-ra'])
 for unit in p['rendered']['start_mounts']:
  run(['systemctl','start',unit],timeout=75)
 for unit in p['rendered']['enable_units']:
  copy_timer=unit.startswith('homelab-usb-backup-') and unit.endswith('.timer') and not unit.startswith(('homelab-usb-backup-status-','homelab-usb-backup-view-'))
  if copy_timer and not p['start_copy']:continue
  run(['systemctl','enable','--now',unit],timeout=75)
 for drive in p['config']['drives']:
  run(['systemctl','start','homelab-usb-backup-status-'+drive['disk_id']+'.service'],timeout=75)
 if gateway:
  run(['systemctl','start','homelab-usb-backup-view-status-check.service'],timeout=75)
 run(['systemctl','enable','--now',smb_unit]);run(['systemctl','restart',smb_unit])
 assert run(['systemctl','is-active','--quiet',smb_unit],check=False).returncode==0
 firewall=shutil.which('ufw')
 if firewall and 'Status: active' in run(['ufw','status'],check=False).stdout:
  for subnet in p['config']['client_cidrs']:
   for address in p['config']['listen_addresses']:run(['ufw','allow','from',subnet,'to',address,'port','445','proto','tcp'])
  for peer in p['config'].get('nfs_clients',[]):
   for address in p['config']['listen_addresses']:run(['ufw','allow','from',peer,'to',address,'port','2049','proto','tcp'])
 exporter_unit='homelab-status-exporter.service'
 executable=run(['systemctl','show',exporter_unit,'-p','ExecStart','--value']).stdout
 matches=re.findall(r'--config(?:=|\s+)(/[A-Za-z0-9_./-]+)',executable)
 exporter_path=pathlib.Path(matches[0] if len(matches)==1 else '/etc/homelab-monitoring/exporter.json')
 assert exporter_path.is_relative_to('/etc/homelab-monitoring') and exporter_path.resolve(strict=True)==exporter_path
 info=exporter_path.stat();exporter=json.loads(exporter_path.read_text());original_sources=exporter['sources'].copy()
 evidence_json('exporter-sources-before.json',original_sources)
 for drive in p['config']['drives']:
  source='usb_backup_'+drive['disk_id'].replace('-','_')
  exporter['sources'][source]={'path':'/run/homelab-status/'+source+'.json','max_age_seconds':180}
 if gateway:exporter['sources']['usb_backup_view']={'path':'/run/homelab-status/usb-backup-view.json','max_age_seconds':180}
 validation={'__name__':'usb_backup_exporter_validation'}
 exec(pathlib.Path('/usr/local/libexec/homelab-status-exporter.py').read_text(),validation);validation['validate_config'](exporter)
 write(exporter_path,json.dumps(exporter,indent=2)+'\n',stat.S_IMODE(info.st_mode),owner=info.st_uid,group=info.st_gid)
 run(['systemctl','restart',exporter_unit]);assert run(['systemctl','is-active','--quiet',exporter_unit],check=False).returncode==0
 if p['start_copy']:
  for drive in p['config']['drives']:
   run(['systemctl','start','--no-block','homelab-usb-backup-'+drive['disk_id']+'.service'])
 record.update(accepted=True,code_and_config_installed=True,source_assignments_verified=True,
  smb_active=True,exporter_updated=True,copy_jobs_started=p['start_copy'],password_values_recorded=False)
except BaseException as error:
 record.update(accepted=False,error_type=type(error).__name__,error=str(error))
 if not activated:
  for filename in reversed(written):
   previous=before[filename]
   if previous['exists']:write(filename,base64.b64decode(previous['bytes_b64']),previous['mode'],owner=previous['uid'],group=previous['gid'])
   else:pathlib.Path(filename).unlink(missing_ok=True)
  record['owned_files_restored_before_activation']=True
finally:
 try:evidence_json('deployment-result.json',record)
 finally:os.close(recovery);os.close(evidence)
print(json.dumps({k:record.get(k) for k in ['accepted','code_and_config_installed','source_assignments_verified',
 'smb_active','exporter_updated','copy_jobs_started','password_values_recorded','error_type']}))
raise SystemExit(0 if record.get('accepted') else 1)
"""


def private_ssh(host, payload, *, password=None):
    """Stream private JSON unchanged into the protected installer, after sudo auth."""
    if host not in {'k3s-cp-01.home.arpa', 'k3s-worker-01.home.arpa'}:
        raise ValueError('Use an inspected USB backup host')
    remote = ['sudo', '-n', 'systemd-run', '--quiet', '--wait', '--pipe', '--collect',
              '--unit=homelab-usb-backup-deploy-' + uuid.uuid4().hex[:12],
              '--property=MemorySwapMax=0', '--property=MemoryMax=512M',
              '--property=LimitCORE=0', '--property=RuntimeMaxSec=480s',
              'python3', '-B', '-c', INSTALL]
    if password is not None:
        if (host != 'k3s-worker-01.home.arpa' or not isinstance(password, str)
                or not password or any(char in password for char in '\r\n\x00')
                or len(password.encode()) > 65536):
            raise ValueError('Invalid private sudo input')
        launcher = AUTH_WRAPPER.replace('COMMAND_LITERAL', repr(remote))
        remote = ['python3', '-B', '-c', launcher]
    command = ['ssh', '-4', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
               '-o', 'ControlMaster=no', '-o', 'ControlPath=none', 'megan@' + host,
               shlex.join(remote)]
    incoming = ((password + '\n') if password is not None else '') + json.dumps(payload)
    result = subprocess.run(command, input=incoming, capture_output=True, text=True, timeout=540)
    if len(result.stdout) > 65536:
        raise RuntimeError('Unexpected installer output size')
    return {'returncode': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr}


def main():
    protect_controller()
    request = read_request()
    host = request['host']
    if host not in {'k3s-cp-01.home.arpa', 'k3s-worker-01.home.arpa'}:
        raise ValueError('Use an inspected USB backup host')
    node = host.split('.')[0]
    config = transport.ssh_python('agent.home.arpa', r'''
import json,sys
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
p=json.load(sys.stdin)
with NASStore('/mnt/nas/Health/health-monitor','review/infrastructure/nas-backup') as store:
 print(json.dumps(store.read_json('deployment-plan.json')['hosts'][p['node']]))
''', {'node': node})
    if any('source_paths' in drive or 'exclude_paths' in drive for drive in config['drives']):
        raise ValueError('Private source assignments must remain in the NAS manifest')
    rendered = render_usb_backup.render(config)
    sources = {name: (Path(__file__).parent / name).read_text()
               for name in ('usb_backup.py', 'render_usb_backup.py')}
    payload = {'node': node, 'config': config, 'rendered': rendered, 'code': sources,
               'share_password': request['share_password'], 'start_copy': request.get('start_copy') is True}
    result = private_ssh(host, payload,
                         password=request.get('ssh_password') if node == 'k3s-worker-01' else None)
    transport.archive(host, 'usb-backup-deployment', result)
    if result['returncode']:
        raise RuntimeError('USB backup deployment failed; private diagnostics retained on NAS')
    outcome = json.loads(result['stdout'])
    if outcome.get('accepted') is not True:
        raise RuntimeError('USB backup deployment was not accepted')
    print(json.dumps(outcome), flush=True)


if __name__ == '__main__':
    main()
