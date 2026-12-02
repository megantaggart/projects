"""Bootstrap a fresh Bluetooth host with scoped NAS mounts; never pairs devices.

Run from Linux/WSL with existing key SSH. The sudo password is read from stdin,
and existing NAS credentials travel only through encrypted SSH and memory.
"""
import argparse
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys


SOURCE = r'''
import json,pathlib,pwd
rows=[r.split() for r in pathlib.Path('/etc/fstab').read_text().splitlines() if r.strip() and not r.lstrip().startswith('#')]
e=next(r for r in rows if len(r)>3 and r[1]=='/mnt/nas' and r[2]=='cifs')
o=dict(v.split('=',1) if '=' in v else (v,'') for v in e[3].split(','))
p=pathlib.Path(o['credentials'])
assert p.is_file() and p.stat().st_uid in (0,pwd.getpwnam('megan').pw_uid) and p.stat().st_mode&0o077==0
assert not any(k in o for k in ('password','passwd','pass'))
print(json.dumps({'source':e[0],'version':o.get('vers','3.1.1'),'sec':o.get('sec'),'credentials':p.read_text()}))
'''

REMOTE = r"""
import ctypes,datetime,json,os,pathlib,pwd,re,subprocess,sys
p=json.load(sys.stdin);phase='initial'
gateway=p['gateway'];assert re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}',gateway)
root=pathlib.Path('/mnt/nas/Health/health-monitor')
record={'gateway':gateway,'started_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'collector_started':False,'pairing_attempted':False}
def run(*args,timeout=45):
    r=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
    record.setdefault('operations',[]).append({'command':list(args),'exit':r.returncode,'output':r.stdout+r.stderr})
    return r
try:
    phase='fresh_device_check'
    for kind in ('Paired','Connected'):
        r=run('bluetoothctl','devices',kind)
        assert r.returncode==0 and not any(x.startswith('Device ') for x in r.stdout.splitlines()),'Existing Bluetooth use requires review'
    assert run('systemctl','stop','bluetooth').returncode==0
    phase='credentials'
    cred=pathlib.Path('/etc/health-monitor/nas-credentials')
    cred.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    if cred.exists():
        assert cred.read_text()==p['credentials'],'Existing scoped mount credentials differ'
    else:
        fd=os.open(cred,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        with os.fdopen(fd,'w') as f:
            f.write(p['credentials']);f.flush();os.fsync(f.fileno())
    os.chmod(cred,0o600)
    assert not any(c in p['source']+p['version']+(p.get('sec') or '') for c in '\n\r,% ')
    who=pwd.getpwnam('megan')
    options=['rw','nosuid','nodev','noexec','credentials='+str(cred),'uid='+str(who.pw_uid),'gid='+str(who.pw_gid),'forceuid','forcegid','file_mode=0600','dir_mode=0700','nounix','cache=strict','soft','echo_interval=15','actimeo=1','vers='+p['version']]
    if p.get('sec'):options.append('sec='+p['sec'])
    def mount_unit(name,what,where,opts):
        path=pathlib.Path('/etc/systemd/system')/name
        content='[Unit]\nDescription=Scoped NAS storage for health Bluetooth gateway\nWants=network-online.target\nAfter=network-online.target\n\n[Mount]\nWhat='+what+'\nWhere='+where+'\nType=cifs\nOptions='+','.join(opts)+'\nTimeoutSec=20\n\n[Install]\nWantedBy=multi-user.target\n'
        if path.exists():assert path.read_text()==content,'Existing mount configuration differs'
        else:path.write_text(content)
        pathlib.Path(where).mkdir(mode=0o700,parents=True,exist_ok=True)
        assert run('systemctl','daemon-reload').returncode==0
        assert run('systemctl','enable','--now',name).returncode==0,'Scoped NAS mount failed'
    phase='health_mount'
    mount_unit('mnt-nas-Health.mount',p['source'].rstrip('/')+'/Health','/mnt/nas/Health',options)
    ns={'__name__':'bootstrap'};exec(p['storage'],ns)
    assert ns['data_root']()==root;guard=ns['require_nas_path']
    reportdir=guard(root/'devices'/'gateways'/gateway);reportdir.mkdir(parents=True,exist_ok=True)
    phase='dedicated_bluez_mount'
    bluez=guard(root/'bluetooth-gateways'/gateway);bluez.mkdir(parents=True,exist_ok=True)
    btoptions=[v for v in options if not v.startswith(('uid=','gid='))]+['uid=0','gid=0']
    mount_unit('mnt-healthbluetooth.mount',p['source'].rstrip('/')+'/Health/health-monitor/bluetooth-gateways/'+gateway,'/mnt/healthbluetooth',btoptions)
    guardcode=r'''import ctypes,os,pathlib,tempfile
source=pathlib.Path('/mnt/healthbluetooth');actual=pathlib.Path('/var/lib/bluetooth')
entries=[]
for line in pathlib.Path('/proc/self/mountinfo').read_text().splitlines():
    before,sep,after=line.partition(' - ')
    if sep and before.split()[4]==str(source):entries.append(after.split()[0])
assert entries and entries[-1] in ('cifs','smb3','nfs','nfs4'),'Network mount missing'
buffer=(ctypes.c_long*128)();libc=ctypes.CDLL(None,use_errno=True)
assert libc.statfs(os.fsencode(source),ctypes.byref(buffer))==0
assert buffer[0]&0xffffffff in (0xff534d42,0xfe534d42,0x6969),'Network filesystem missing'
assert (source.stat().st_dev,source.stat().st_ino)==(actual.stat().st_dev,actual.stat().st_ino),'Incorrect BlueZ bind'
assert not os.access('/mnt/nas',os.R_OK|os.X_OK),'Wider health storage must be hidden'
with tempfile.NamedTemporaryFile(prefix='.nas-write-check-',dir=actual) as f:
    f.write(b'NAS preflight');f.flush();os.fsync(f.fileno())
'''
    gp=pathlib.Path('/usr/local/libexec/health-monitor-bluetooth-nas-check.py');gp.parent.mkdir(parents=True,exist_ok=True)
    if gp.exists():assert gp.read_text()==guardcode,'Existing BlueZ guard differs'
    else:gp.write_text(guardcode)
    override=pathlib.Path('/etc/systemd/system/bluetooth.service.d/health-monitor-nas.conf');override.parent.mkdir(parents=True,exist_ok=True)
    override_text='[Unit]\nRequiresMountsFor=/mnt/healthbluetooth\nBindsTo=mnt-healthbluetooth.mount\nAfter=mnt-healthbluetooth.mount network-online.target\n\n[Service]\nBindPaths=/mnt/healthbluetooth:/var/lib/bluetooth\nReadWritePaths=/var/lib/bluetooth\nInaccessiblePaths=/mnt/nas\nExecStartPre=/usr/bin/python3 /usr/local/libexec/health-monitor-bluetooth-nas-check.py\n'
    if override.exists():assert override.read_text()==override_text,'Existing BlueZ override differs'
    else:override.write_text(override_text)
    guard(reportdir/'configuration.json').write_text(json.dumps({'health_mount_unit':pathlib.Path('/etc/systemd/system/mnt-nas-Health.mount').read_text(),'bluez_mount_unit':pathlib.Path('/etc/systemd/system/mnt-healthbluetooth.mount').read_text(),'bluez_override':override_text,'guard':guardcode},indent=2))
    phase='bluez_verification'
    assert run('systemctl','daemon-reload').returncode==0
    assert run('systemctl','start','bluetooth').returncode==0,'NAS-backed BlueZ failed'
    pid=int(run('systemctl','show','bluetooth','--property=MainPID','--value').stdout.strip());assert pid>0
    a=pathlib.Path('/proc')/str(pid)/'root/var/lib/bluetooth';b=pathlib.Path('/mnt/healthbluetooth')
    assert (a.stat().st_dev,a.stat().st_ino)==(b.stat().st_dev,b.stat().st_ino)
    record.update(status='nas_bluetooth_storage_active',service_pid=pid,write_preflight_passed=True,folder_only_mount=True,broader_nas_hidden=True,bluez_directory=str(bluez))
    guard(reportdir/'bluetooth-storage-setup.json').write_text(json.dumps(record,indent=2))
except BaseException as error:
    record.update(status='gateway_preparation_failed',failed_phase=phase,error_type=type(error).__name__,error=str(error))
    if 'guard' in locals():guard(reportdir/'preparation-failure.json').write_text(json.dumps(record,indent=2))
    print(json.dumps({'status':record['status'],'failed_phase':phase,'error_type':type(error).__name__,'details_saved_on_nas':'guard' in locals()}))
    raise SystemExit(1)
print(json.dumps({'status':record['status'],'folder_only_bluez_mount':True,'health_subtree_only':True,'write_preflight_passed':True,'collector_started':False,'pairing_attempted':False,'details_saved_on_nas':True}))
"""


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host',required=True)
    parser.add_argument('--gateway',required=True)
    parser.add_argument('--source-host',default='shackubu.home.arpa')
    args=parser.parse_args()
    for hostname in (args.host,args.source_host):
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}',hostname):parser.error('Invalid host')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}',args.gateway):parser.error('Invalid gateway name')
    if args.host==args.source_host:parser.error('Fresh gateway must differ from the existing credential source')
    password=sys.stdin.readline().rstrip('\n')
    if not password:parser.error('Read the authorised target sudo password from stdin')
    project=Path(__file__).resolve().parents[1]
    source=subprocess.run(['ssh','-T','-o','BatchMode=yes','megan@'+args.source_host,'sudo -n python3 -c '+shlex.quote(SOURCE)],capture_output=True,text=True,timeout=20)
    if source.returncode:
        print(json.dumps({'status':'credential_source_unavailable'}));return 1
    payload=json.loads(source.stdout)
    payload.update(storage=(project/'healthdb'/'storage.py').read_text(encoding='utf-8-sig'),gateway=args.gateway)
    command='sudo -k -S -p "" python3 -c '+shlex.quote(REMOTE)
    result=subprocess.run(['ssh','-T','-o','BatchMode=yes','megan@'+args.host,command],input=password+'\n'+json.dumps(payload),capture_output=True,text=True,timeout=180)
    if result.stdout:
        summary=json.loads(result.stdout)
        allowed={'status','folder_only_bluez_mount','health_subtree_only','write_preflight_passed','collector_started','pairing_attempted','details_saved_on_nas','failed_phase','error_type'}
        assert set(summary)<=allowed
        print(json.dumps(summary))
    else:print(json.dumps({'status':'bootstrap_transport_failed','exit_code':result.returncode}))
    return result.returncode


if __name__=='__main__':
    raise SystemExit(main())
