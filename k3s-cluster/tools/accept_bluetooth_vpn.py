"""Private-stdin Bluetooth voter acceptance; never reads health measurements."""
import io
import json
import sys
import time

from private_admin_input import read_request
import rollout_host_vpn as ctl
import ssh_admin


COMMON = r'''
import json,sys,subprocess,socket,time,os,signal,ipaddress
from pathlib import Path
p=json.load(sys.stdin)
sys.path.insert(0,'/usr/local/libexec/homelab-vpn');import vpn_runtime as v
def tcp(host,port):
 try:
  with socket.create_connection((host,port),timeout=4):return True
 except OSError:return False
def updates(c):return v.run(['ip','netns','exec',c['update_namespace'],'curl','-4','-sSf','--max-time','8','https://api.ipify.org'],check=False,timeout=12).returncode==0
def clock():return 'Normal' in v.run(['chronyc','tracking']).stdout
def gps():
 addresses={x[4][0] for x in socket.getaddrinfo('pi-gps.home.arpa',123)}
 return any(line.split()[0]=='^*' and line.split()[1] in addresses for line in v.run(['chronyc','-n','sources']).stdout.splitlines() if len(line.split())>1)
def network_mounts_ready():
 r=v.run(['findmnt','--json','--real','-t','cifs,nfs,nfs4','-o','TARGET,FSTYPE,SOURCE'],check=False)
 if r.returncode:return False
 mounts=json.loads(r.stdout).get('filesystems',[])
 if not mounts:return False
 for m in mounts:
  source=m['source']
  if m['fstype']=='cifs' and source.startswith('//'):host=source[2:].split('/')[0];port=445
  elif m['fstype'].startswith('nfs'):host=source.rsplit(':',1)[0].strip('[]');port=2049
  else:return False
  if not tcp(host,port):return False
 return True
def bluetooth_ready():
 active=v.run(['systemctl','is-active','bluetooth.service'],check=False).returncode==0
 powered=False
 for adapter in Path('/sys/class/bluetooth').glob('hci[0-9]*'):
  r=v.run(['busctl','--system','get-property','org.bluez','/org/bluez/'+adapter.name,'org.bluez.Adapter1','Powered'],check=False)
  powered=powered or r.returncode==0 and r.stdout.strip()=='b true'
 return active and powered
def collector_active():return v.run(['systemctl','is-active','health-monitor-withings.service'],check=False).returncode==0
def cluster():
 return json.loads(v.run(['k3s','kubectl','--request-timeout=5s','get','nodes','-o','json'],timeout=8).stdout)['items']
def peers_ready():
 nodes=cluster();local=socket.gethostname().split('.')[0]
 voters=[n for n in nodes if any(c['type']=='EtcdIsVoter' and c['status']=='True' for c in n['status']['conditions'])]
 if len(voters)!=3:return False
 peers=[n for n in voters if n['metadata']['name']!=local]
 if len(peers)!=2:return False
 ips=[]
 for n in peers:
  choices=[a['address'] for a in n['status']['addresses'] if a['type']=='InternalIP' and ipaddress.ip_address(a['address']).version==4]
  if len(choices)!=1:return False
  ips.append(choices[0])
  r=v.run(['k3s','kubectl','--server=https://'+choices[0]+':6443','--request-timeout=5s','get','--raw=/readyz'],check=False,timeout=8)
  if r.returncode or r.stdout.strip()!='ok':return False
 return len(set(ips))==2
'''

PREPARE = COMMON + r'''
c=v.config();report={'clock_synchronized':clock(),'gps_selected':gps(),'other_voters_ready':peers_ready(),'bluetooth_ready':bluetooth_ready(),'collector_active':collector_active(),'nas_transport_ready':network_mounts_ready()}
assert all(report.values())
v.run(['systemctl','restart','homelab-vpn-bootstrap-rollback.timer'])
v.run(['systemctl','stop','homelab-vpn-client.service'])
try:
 report['vpn_stopped']=v.check_status(c)
 report['ordinary_internet_blocked']=not tcp('1.1.1.1',443)
 report['updates_direct_vpn_down']=updates(c)
 report['nas_transport_vpn_down']=network_mounts_ready()
 report['other_voters_vpn_down']=peers_ready()
 report['collector_active_vpn_down']=collector_active()
finally:v.run(['systemctl','start','homelab-vpn-client.service'])
for _ in range(35):
 time.sleep(2);status=v.check_status(c)
 if status['healthy']:break
assert status['healthy']
index=json.loads(v._private_text(v.STATE/'profile-state.json'))['profile_index']
pid=int(v.run(['systemctl','show','-p','MainPID','--value','homelab-vpn-client.service']).stdout.strip());assert pid>1;os.kill(pid,signal.SIGUSR1)
for _ in range(35):
 time.sleep(2);after=json.loads(v._private_text(v.STATE/'profile-state.json'))['profile_index'];status=v.check_status(c)
 if status['healthy'] and after!=index:break
report['automatic_rotation_passed']=status['healthy'] and after!=index;report['vpn_recovered']=status
report['boot_id']=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
print(json.dumps(report))
'''

REBOOT = COMMON + r'''
assert peers_ready() and clock() and gps()
v.run(['systemctl','restart','homelab-vpn-bootstrap-rollback.timer'])
v.run(['systemd-run','--unit=homelab-vpn-bluetooth-reboot','--on-active=3s','/usr/bin/systemctl','reboot'])
print(json.dumps({'reboot_scheduled':True,'two_other_voters_rechecked':True}))
'''

VERIFY = COMMON + r'''
c=v.config();nodes=cluster()
print(json.dumps({'boot_changed':Path('/proc/sys/kernel/random/boot_id').read_text().strip()!=p['old_boot'],
 'boot_epoch':time.time()-float(Path('/proc/uptime').read_text().split()[0]),
 'vpn':v.check_status(c),'updates_direct':updates(c),'clock_synchronized':clock(),'gps_selected':gps(),
 'bluetooth_ready':bluetooth_ready(),'collector_active':collector_active(),'nas_transport_ready':network_mounts_ready(),
 'ready_count':sum(any(x['type']=='Ready' and x['status']=='True' for x in n['status']['conditions']) for n in nodes),
 'voter_count':sum(any(x['type']=='EtcdIsVoter' and x['status']=='True' for x in n['status']['conditions']) for n in nodes)}))
'''

STATUS = r'''
import sys,json,time,pathlib
sys.dont_write_bytecode=True
p=json.load(sys.stdin);root=pathlib.Path('/mnt/nas/Health/health-monitor');receipt=json.loads((root/'devices/device-arrival-readiness.json').read_text());sys.path.insert(0,receipt['bundle'])
from healthdb.storage import data_root,require_nas_path
assert data_root()==root
path=require_nas_path(root/'devices/withings-collector-status.json')
# Operational status only; no database, captures, values or pairing-key reads.
status=json.loads(path.read_text());modified=path.stat().st_mtime
print(json.dumps({'health':status.get('health'),'activity':status.get('activity'),
 'fresh_after_boot':modified>=p['boot_epoch']-5,'recent':time.time()-modified<120}))
'''

WARNING_REVIEW = r'''
import sys,json,pathlib,time
sys.dont_write_bytecode=True
root=pathlib.Path('/mnt/nas/Health/health-monitor');receipt=json.loads((root/'devices/device-arrival-readiness.json').read_text());sys.path.insert(0,receipt['bundle'])
from healthdb.storage import data_root,require_nas_path
assert data_root()==root
folder=require_nas_path(root/'review/infrastructure/vpn/k3s-cp-03')
files=sorted(folder.glob('bluetooth-vpn-post-reboot-*.json'));assert files
post=json.loads(require_nas_path(files[-1]).read_text())
review=json.loads(require_nas_path(folder/'collector-operational-latch-review.json').read_text())
path=require_nas_path(root/'devices/withings-collector-status.json');current=json.loads(path.read_text())
flags=['boot_changed','updates_direct','clock_synchronized','gps_selected','bluetooth_ready','collector_active','nas_transport_ready']
passed=(all(post.get(k) for k in flags) and post['vpn']['healthy'] and post['ready_count']==5 and post['voter_count']==3
 and review.get('last_failure_type')=='worker_timeout' and review.get('failure_precedes_collector_restart') is True
 and current.get('last_failure_at')==review.get('last_failure_at') and current.get('started_at')==review.get('started_at')
 and current.get('health')=='needs_attention' and current.get('activity')=='discovering' and time.time()-path.stat().st_mtime<120)
record={'vpn_boot_infrastructure_accepted':passed,'collector_full_acceptance_pending':True,
 'reason':'preexisting_worker_timeout_latch','physical_weigh_in_pending':True,'warning_preserved':True}
require_nas_path(folder/'infrastructure-acceptance-with-collector-warning.json').write_text(json.dumps(record,indent=2)+'\n')
print(json.dumps(record))
'''

CURRENT = COMMON + r'''
c=v.config();nodes=cluster()
print(json.dumps({'vpn':v.check_status(c),'updates_direct':updates(c),'clock_synchronized':clock(),'gps_selected':gps(),
 'bluetooth_ready':bluetooth_ready(),'collector_active':collector_active(),'nas_transport_ready':network_mounts_ready(),
 'ready_count':sum(any(x['type']=='Ready' and x['status']=='True' for x in n['status']['conditions']) for n in nodes),
 'voter_count':sum(any(x['type']=='EtcdIsVoter' and x['status']=='True' for x in n['status']['conditions']) for n in nodes)}))
'''


def accept_and_cleanup(request):
    host=request['host'];password=request.get('ssh_password')
    sys.stdin=io.StringIO(json.dumps({'host':host,'ssh_password':password,'phase':'accept'}));ctl.main()
    cleanup="import subprocess,json;p=subprocess.run(['k3s','kubectl','delete','namespace','homelab-vpn-test','--ignore-not-found=true','--wait=true','--timeout=30s'],capture_output=True,text=True);print(json.dumps({'synthetic_namespace_removed':p.returncode==0}))"
    result=ssh_admin.run('k3s-cp-01.home.arpa',cleanup,password=request.get('peer_ssh_password'),timeout=45)
    ctl.archive(host,'vpn-synthetic-cleanup',result)
    if result['returncode']==0:
        print(result['stdout'],flush=True)


def main():
    request=read_request();host=request['host'];password=request.get('ssh_password')
    if '--accept-existing-warning' in sys.argv:
        assert host=='k3s-cp-03.home.arpa'
        review=ctl.ssh_python('agent.home.arpa',WARNING_REVIEW,timeout=30)
        if not review['vpn_boot_infrastructure_accepted']:
            print(json.dumps(review),flush=True)
            return
        result=ssh_admin.run(host,CURRENT,password=password,timeout=45)
        ctl.archive(host,'bluetooth-vpn-final-infrastructure',result)
        assert result['returncode']==0
        current=json.loads(result['stdout'])
        assert current['vpn']['healthy'] and current['ready_count']==5 and current['voter_count']==3
        assert all(current.get(k) for k in ['updates_direct','clock_synchronized','gps_selected','bluetooth_ready','collector_active','nas_transport_ready'])
        print(json.dumps({'infrastructure':current,'collector_warning':review}),flush=True)
        accept_and_cleanup(request)
        return
    before=ssh_admin.run(host,PREPARE,password=password,timeout=220)
    ctl.archive(host,'bluetooth-vpn-pre-reboot',before)
    if before['returncode']:
        raise RuntimeError('Bluetooth preflight failed; NAS receipt retained')
    pre=json.loads(before['stdout'])
    required=['ordinary_internet_blocked','updates_direct_vpn_down','nas_transport_vpn_down',
              'other_voters_vpn_down','collector_active_vpn_down','automatic_rotation_passed']
    assert all(pre.get(k) for k in required)
    reboot=ssh_admin.run(host,REBOOT,password=password,timeout=35)
    ctl.archive(host,'bluetooth-vpn-reboot-request',reboot)
    assert reboot['returncode']==0
    print('Bluetooth voter reboot requested; checking recovery',flush=True)
    time.sleep(15);final={}
    for _ in range(22):
        try:
            result=ssh_admin.run(host,VERIFY,{'old_boot':pre['boot_id']},password=password,timeout=45)
            if result['returncode']==0:
                final=json.loads(result['stdout'])
                flags=['boot_changed','updates_direct','clock_synchronized','gps_selected',
                       'bluetooth_ready','collector_active','nas_transport_ready']
                if (all(final.get(k) for k in flags) and final['vpn']['healthy']
                        and final['ready_count']==5 and final['voter_count']==3):
                    operational=ctl.ssh_python('agent.home.arpa',STATUS,{'boot_epoch':final['boot_epoch']},timeout=25)
                    final['collector_operational']=operational
                    if operational['health']=='ready' and operational['fresh_after_boot'] and operational['recent']:
                        break
        except Exception:
            pass
        time.sleep(8)
    else:
        final['acceptance_pending']=True
    ctl.archive(host,'bluetooth-vpn-post-reboot',final)
    final.pop('boot_epoch',None)
    print(json.dumps(final),flush=True)
    if not final.get('acceptance_pending'):
        accept_and_cleanup(request)


if __name__=='__main__':
    main()
