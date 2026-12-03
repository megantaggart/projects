"""Private-stdin VPN acceptance for a host retaining existing Docker services.

No credentials in argv or local files. Detailed results are archived on NAS;
stdout contains operational booleans/counts only. Does not reboot hosts or
restart application containers.
"""
import io
import json
import os
from pathlib import Path
import sys
import termios

import rollout_host_vpn
import ssh_admin


TEST = r'''
import json,sys,subprocess,socket,ipaddress,time,signal,os,urllib.request,urllib.error
sys.path.insert(0,'/usr/local/libexec/homelab-vpn')
import vpn_runtime as v
c=v.config();v.run(['systemctl','restart','homelab-vpn-bootstrap-rollback.timer'])

def docker():
 ids=v.run(['docker','ps','-q']).stdout.split()
 items=json.loads(v.run(['docker','inspect',*ids]).stdout)
 return items

def snapshot(items):
 return {x['Name'].lstrip('/'):{'id':x['Id'],'running':x['State']['Running'],
         'health':x['State'].get('Health',{}).get('Status')} for x in items}

def updates():
 r=v.run(['ip','netns','exec',c['update_namespace'],'curl','-4','-sSf','--max-time','8','https://api.ipify.org'],check=False,timeout=12)
 try:return r.returncode==0 and ipaddress.ip_address(r.stdout.strip()).is_global
 except ValueError:return False

def tcp(host,port):
 try:
  with socket.create_connection((host,port),timeout=4):return True
 except OSError:return False

def wait_vpn(wanted=None):
 for _ in range(35):
  time.sleep(2);s=v.check_status(c)
  state=json.loads(v._private_text(v.STATE/'profile-state.json'))
  if s['healthy'] and (wanted is None or state['profile_index']==wanted):return {'vpn':s,'index':state['profile_index']}
 return {'timeout':True,'vpn':s}

def app_http(items,kind):
 candidates=[x for x in items if kind in x['Config']['Image'].lower()]
 if kind=='qbittorrent':
  candidates=[x for x in candidates if 'maintenance' not in x['Name'].lower()]
 if len(candidates)!=1:return False
 x=candidates[0];mode=x['HostConfig']['NetworkMode']
 if mode.startswith('container:'):
  x=next((p for p in items if p['Id'].startswith(mode.split(':',1)[1]) or p['Name'].lstrip('/')==mode.split(':',1)[1]),x)
 for key,bindings in x['NetworkSettings'].get('Ports',{}).items():
  if not key.endswith('/tcp'):continue
  for binding in bindings or []:
   host=binding['HostIp']
   if host in ('0.0.0.0','::',''):host='127.0.0.1'
   if ':' in host:continue
   try:
    req=urllib.request.Request('http://'+host+':'+binding['HostPort']+'/',headers={'Host':'localhost'})
    with urllib.request.urlopen(req,timeout=3) as response:
     if 200<=response.status<400:return True
   except urllib.error.HTTPError as error:
    if error.code in (401,403):return True
   except Exception:pass
 return False

before_items=docker();before=snapshot(before_items)
abs_container=next(x['Id'] for x in before_items if 'audiobookshelf' in x['Config']['Image'].lower())
def abs_dns(name, *, want_error=False):
 code="require('dns').lookup("+json.dumps(name)+",(e)=>process.exit("+('e?0:1' if want_error else 'e?1:0')+"))"
 return v.run(['docker','exec',abs_container,'node','-e',code],check=False,timeout=15).returncode==0
report={'before':before,'initial_vpn':v.check_status(c)}
assert report['initial_vpn']['healthy']
report['initial_http']={'qbittorrent':app_http(before_items,'qbittorrent'),'audiobookshelf':app_http(before_items,'audiobookshelf')}
v.run(['systemctl','stop','homelab-vpn-client.service'])
try:
 report['vpn_stopped']=v.check_status(c)
 report['ordinary_internet_blocked']=not tcp('1.1.1.1',443)
 report['updates_direct_vpn_down']=updates()
 mount_rows=v.run(['findmnt','-n','-o','FSTYPE,SOURCE','-T','/mnt/nas/Health/health-monitor'],check=False).stdout.strip().splitlines()
 report['nas_available_vpn_down']=False
 for mount_row in mount_rows:
  mount=mount_row.split(None,1)
  if len(mount)!=2:continue
  filesystem,source=mount
  if filesystem=='cifs' and source.startswith('//'):
   report['nas_available_vpn_down']=tcp(source[2:].split('/')[0],445)
  elif filesystem.startswith('nfs'):
   report['nas_available_vpn_down']=tcp(source.rsplit(':',1)[0].strip('[]'),2049)
 report['landns_vpn_down']=bool(socket.getaddrinfo('k3s-cp-01.home.arpa',6443))
 if c.get('dns_redirect_ipv4'):
  pid=int(v.run(['systemctl','show','-p','MainPID','--value','homelab-vpn-dns.service']).stdout.strip());assert pid>1;os.kill(pid,signal.SIGHUP)
  report['container_public_dns_blocked_vpn_down']=abs_dns('example.com',want_error=True)
  report['container_local_dns_vpn_down']=abs_dns('agent.home.arpa')
finally:v.run(['systemctl','start','homelab-vpn-client.service'])
first=wait_vpn();report['vpn_recovered']=first
assert not first.get('timeout')
pid=int(v.run(['systemctl','show','-p','MainPID','--value','homelab-vpn-client.service']).stdout.strip());assert pid>1
os.kill(pid,signal.SIGUSR1)
second=wait_vpn((first['index']+1)%len(c['openvpn_profiles']))
report['automatic_rotation']=second
for _ in range(45):
 after_items=docker();after=snapshot(after_items)
 glue=[x for x in after_items if 'gluetun' in x['Config']['Image'].lower()]
 report['inner_vpn_healthy']=len(glue)==1 and glue[0]['State'].get('Health',{}).get('Status')=='healthy'
 report['final_http']={'qbittorrent':app_http(after_items,'qbittorrent'),'audiobookshelf':app_http(after_items,'audiobookshelf')}
 introduced=[name for name,state in after.items() if (not state['running'] or state['health']=='unhealthy') and name in before and before[name]['running'] and before[name]['health']!='unhealthy']
 report['new_unhealthy_services']=introduced
 if report['inner_vpn_healthy'] and all(report['final_http'].values()) and not introduced:break
 time.sleep(4)
report['after']=after
report['container_ids_unchanged']=set(before)==set(after) and all(before[name]['id']==after[name]['id'] for name in before)
report['container_public_dns_recovered']=abs_dns('example.com')
report['no_physical_reboot_performed']=True
report['accepted']=all([report['ordinary_internet_blocked'],report['updates_direct_vpn_down'],report['nas_available_vpn_down'],report['landns_vpn_down'],not second.get('timeout'),report['inner_vpn_healthy'],all(report['final_http'].values()),not report['new_unhealthy_services'],report['container_ids_unchanged']])
if c.get('dns_redirect_ipv4'):
 report['accepted']=report['accepted'] and all(report[k] for k in ['container_public_dns_blocked_vpn_down','container_local_dns_vpn_down','container_public_dns_recovered'])
print(json.dumps(report))
'''


DNS_REDIRECT = r'''
import json,sys,fcntl,importlib,ipaddress
from pathlib import Path
p=json.load(sys.stdin);sys.path.insert(0,'/usr/local/libexec/homelab-vpn');import vpn_runtime as v
c=v.config();cluster=json.loads(Path('/etc/rancher/k3s/config.yaml').read_text());own=str(ipaddress.IPv4Address(cluster['node-ip']))
dns=Path('/etc/homelab-vpn-dns.conf').read_text();assert any(line.startswith('listen-address=') and own in line.split('=',1)[1].split(',') for line in dns.splitlines())
c['lan_dns_allowed_forward_ipv4']=sorted(set(c.get('lan_dns_allowed_forward_ipv4',[])+[own]));c['dns_redirect_ipv4']=own
scope={'__name__':'policy_review'};exec(compile(p['source'],'<reviewed-policy>','exec'),scope);c=scope['validate_config'](c)
v.run(['nft','--check','-f','-'],input='delete table inet '+c['table_name']+'\n'+scope['render_nft'](c))
with (v.STATE/'runtime.lock').open('a') as lock:
 fcntl.flock(lock,fcntl.LOCK_EX)
 path=Path('/usr/local/libexec/homelab-vpn/vpn_policy.py');q=path.with_suffix('.pending');q.write_text(p['source']);q.chmod(0o644);q.replace(path)
 v.atomic(Path('/etc/homelab-vpn/policy.json'),json.dumps(c,indent=2)+'\n',0o600)
 import vpn_policy;importlib.reload(vpn_policy);importlib.reload(v);v.firewall(c)
print(json.dumps({'guarded_dns_redirect_applied':True,'vpn':v.check_status(c)}))
'''


def main():
    fd = sys.stdin.fileno()
    original = None
    if os.isatty(fd):
        original = termios.tcgetattr(fd)
        private = original.copy()
        private[3] &= ~termios.ECHO
        termios.tcsetattr(fd, termios.TCSANOW, private)
    try:
        print('Ready for private service-test request', flush=True)
        request = json.loads(sys.stdin.readline(1_000_000))
    finally:
        if original is not None:
            termios.tcsetattr(fd, termios.TCSANOW, original)
    if '--apply-dns-redirect' in sys.argv:
        before = ssh_admin.run(request['host'], "import json;from pathlib import Path;print(json.dumps({'policy':Path('/etc/homelab-vpn/policy.json').read_text()}))",
                               password=request.get('ssh_password'), timeout=30)
        rollout_host_vpn.archive(request['host'], 'docker-dns-before', before)
        if before['returncode']:
            raise RuntimeError('DNS change backup failed')
        applied = ssh_admin.run(request['host'], DNS_REDIRECT,
                                {'source': (Path(__file__).parent/'vpn_policy.py').read_text()},
                                password=request.get('ssh_password'), timeout=40)
        rollout_host_vpn.archive(request['host'], 'docker-dns-redirect', applied)
        if applied['returncode']:
            raise RuntimeError('DNS redirect validation/application failed')
    result = ssh_admin.run(request['host'], TEST, password=request.get('ssh_password'), timeout=420)
    rollout_host_vpn.archive(request['host'], 'docker-vpn-acceptance', result)
    if result['returncode']:
        raise RuntimeError('Service test failed; evidence archived and rollback remains armed')
    report = json.loads(result['stdout'])
    print(json.dumps({'accepted': report['accepted'], 'before_container_count':len(report['before']),
                      'after_container_count':len(report['after']),
                      'container_ids_unchanged':report['container_ids_unchanged'],
                      'ordinary_internet_blocked':report['ordinary_internet_blocked'],
                      'updates_direct_vpn_down':report['updates_direct_vpn_down'],
                      'inner_vpn_healthy':report['inner_vpn_healthy'],
                      'nas_available_vpn_down':report['nas_available_vpn_down'],
                      'container_public_dns_blocked_vpn_down':report.get('container_public_dns_blocked_vpn_down'),
                      'container_local_dns_vpn_down':report.get('container_local_dns_vpn_down'),
                      'container_public_dns_recovered':report['container_public_dns_recovered'],
                      'application_http':report['final_http'],
                      'automatic_rotation_passed':not report['automatic_rotation'].get('timeout'),
                      'new_unhealthy_count':len(report['new_unhealthy_services'])}),flush=True)
    if report['accepted']:
        sys.stdin = io.StringIO(json.dumps({'host':request['host'],
                         'ssh_password':request.get('ssh_password'),'phase':'accept'}))
        rollout_host_vpn.main()


if __name__ == '__main__':
    main()
