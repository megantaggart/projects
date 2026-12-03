"""Private-stdin Kodi VPN/reboot acceptance with real idle and peer guards."""
import io
import json
from pathlib import Path
import subprocess
import sys
import time

from private_admin_input import read_request
import rollout_host_vpn as ctl
import ssh_admin


COMMON = r'''
import sys,json,importlib.util,subprocess,socket,time,signal,os,ipaddress
from pathlib import Path
p=json.load(sys.stdin)
sys.path.insert(0,'/usr/local/libexec/homelab-vpn');import vpn_runtime as v
spec=importlib.util.spec_from_file_location('kodi_guard','/usr/local/libexec/kodi-reboot-guard.py')
guard=importlib.util.module_from_spec(spec);spec.loader.exec_module(guard)
g=guard.validate_config(json.loads(guard.private_regular(guard.CONFIG,private=True)))
scope={'__name__':'kodi_media_probe'};exec(compile(p['media_source'],'<media-probe>','exec'),scope)
def media_ready():return scope['media_ready'](json.loads(Path('/etc/kodi-tv/media-mounts.json').read_text()))
def updates(c):return v.run(['ip','netns','exec',c['update_namespace'],'curl','-4','-sSf','--max-time','8','https://api.ipify.org'],check=False,timeout=12).returncode==0
def tcp(host,port):
 try:
  with socket.create_connection((host,port),timeout=4):return True
 except OSError:return False
def gps():
 addresses={x[4][0] for x in socket.getaddrinfo('pi-gps.home.arpa',123)}
 return any(line.split()[0]=='^*' and line.split()[1] in addresses for line in v.run(['chronyc','-n','sources']).stdout.splitlines() if len(line.split())>1)
'''

PREPARE = COMMON + r'''
c=v.config();before,code=guard.attempt(g,apply=False,requested=lambda:True)
report={'reboot_guard':before,'clock_synchronized':guard.clock_synchronized(subprocess.run),'gps_selected':gps(),'media_ready':media_ready(),'discovery_enabled':c['allow_lan_discovery']}
if before['status']!='ready':print(json.dumps(report));raise SystemExit
assert report['media_ready'] and report['gps_selected'] and report['discovery_enabled']
v.run(['systemctl','restart','homelab-vpn-bootstrap-rollback.timer'])
v.run(['systemctl','stop','homelab-vpn-client.service'])
try:
 report['vpn_stopped']=v.check_status(c)
 report['ordinary_internet_blocked']=not tcp('1.1.1.1',443)
 report['updates_direct_vpn_down']=updates(c)
 report['media_ready_vpn_down']=media_ready()
 report['kodi_idle_vpn_down']=guard.kodi_idle(g)
 report['peers_ready_vpn_down']=guard.peers_ready(g,subprocess.run)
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
report['automatic_rotation_passed']=status['healthy'] and after!=index
report['recovered']=status
report['boot_id']=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
report['reboot_guard_after_tests']=guard.attempt(g,apply=False,requested=lambda:True)[0]
print(json.dumps(report))
'''

REBOOT = COMMON + r'''
v.run(['systemctl','restart','homelab-vpn-bootstrap-rollback.timer'])
# The existing guarded apply function checks idle twice and two distinct other
# voters immediately before systemctl reboot. No persistent request marker.
state,code=guard.attempt(g,apply=True,requested=lambda:True,before_reboot=guard.write_state)
print(json.dumps({'reboot_action':state,'code':code}))
'''

VERIFY = COMMON + r'''
c=v.config();nodes=json.loads(v.run(['k3s','kubectl','--request-timeout=5s','get','nodes','-o','json']).stdout)['items']
own=json.loads(Path('/etc/rancher/k3s/config.yaml').read_text())['node-ip']
report={'boot_changed':Path('/proc/sys/kernel/random/boot_id').read_text().strip()!=p['old_boot'],
 'vpn':v.check_status(c),'updates_direct':updates(c),'media_ready':media_ready(),
 'kodi_service_active':v.run(['systemctl','is-active','kodi-tv.service'],check=False).returncode==0,
 'kodi_api_available':guard.kodi_idle(g),'kodi_lan_api_tcp':tcp(own,8080),
 'gps_selected':gps(),'clock_synchronized':guard.clock_synchronized(subprocess.run),
 'ready_count':sum(any(x['type']=='Ready' and x['status']=='True' for x in n['status']['conditions']) for n in nodes),
 'voter_count':sum(any(x['type']=='EtcdIsVoter' and x['status']=='True' for x in n['status']['conditions']) for n in nodes)}
print(json.dumps(report))
'''


def main():
    request = read_request()
    host, password = request['host'], request.get('ssh_password')
    payload = {'media_source':(Path(__file__).parent/'kodi_runtime.py').read_text()}
    before = ssh_admin.run(host,PREPARE,payload,password=password,timeout=240)
    ctl.archive(host,'kodi-vpn-pre-reboot',before)
    if before['returncode']:
        raise RuntimeError('Kodi preflight failed; NAS receipt retained')
    pre = json.loads(before['stdout'])
    if (pre.get('reboot_guard',{}).get('status')!='ready'
            or pre.get('reboot_guard_after_tests',{}).get('status')!='ready'):
        print(json.dumps({'deferred':True,'guard':pre.get('reboot_guard_after_tests',pre.get('reboot_guard'))}))
        return
    checks=['ordinary_internet_blocked','updates_direct_vpn_down','media_ready_vpn_down',
            'kodi_idle_vpn_down','peers_ready_vpn_down','automatic_rotation_passed']
    if not all(pre.get(key) for key in checks):
        raise RuntimeError('Kodi VPN acceptance incomplete; no reboot requested')
    try:
        reboot = ssh_admin.run(host,REBOOT,payload,password=password,timeout=45)
    except RuntimeError:
        # SSH can close during an otherwise successful systemctl reboot. The
        # changed boot identity and post-boot guards remain mandatory below.
        reboot = {'returncode':255,'stdout':'','stderr':'SSH closed during guarded reboot request'}
    ctl.archive(host,'kodi-vpn-reboot-request',reboot)
    if reboot['returncode']==0:
        action=json.loads(reboot['stdout'])
        if action['reboot_action']['status']=='deferred':
            print(json.dumps({'deferred':True,'guard':action['reboot_action']}))
            return
    print('Guarded Kodi reboot requested; checking recovery',flush=True)
    time.sleep(15)
    final = {}
    for _ in range(22):
        try:
            result=ssh_admin.run(host,VERIFY,{**payload,'old_boot':pre['boot_id']},password=password,timeout=45)
            if result['returncode']==0:
                final=json.loads(result['stdout'])
                flags=['boot_changed','updates_direct','media_ready','kodi_service_active',
                       'kodi_api_available','kodi_lan_api_tcp','gps_selected','clock_synchronized']
                if (all(final.get(key) for key in flags) and final['vpn']['healthy']
                        and final['ready_count']==5 and final['voter_count']==3):
                    break
        except Exception:
            pass
        time.sleep(8)
    else:
        final['acceptance_pending']=True
    ctl.archive(host,'kodi-vpn-post-reboot',final)
    print(json.dumps(final),flush=True)
    if not final.get('acceptance_pending'):
        sys.stdin=io.StringIO(json.dumps({'host':host,'ssh_password':password,'phase':'accept'}))
        ctl.main()


if __name__ == '__main__':
    main()
