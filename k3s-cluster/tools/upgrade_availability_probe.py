"""Update observer code without replacing configuration or restarting exporters.

Private PTY stdin supplies an existing observer and sudo authentication. Exact
before/after records go directly to NAS; stdout contains only fixed outcomes.
"""
import json
from pathlib import Path

from private_admin_input import read_request
import rollout_host_vpn as transport
import ssh_admin


INSPECT = r'''
import hashlib,json,pathlib,subprocess
paths=['/usr/local/libexec/homelab-availability-probe.py',
 '/etc/homelab-monitoring/availability.json','/etc/homelab-monitoring/exporter.json']
values={p:pathlib.Path(p).read_text() for p in paths}
print(json.dumps({'files':values,'hashes':{p:hashlib.sha256(v.encode()).hexdigest() for p,v in values.items()}}))
'''

UPGRADE = r'''
import hashlib,json,os,pathlib,subprocess,sys,time,uuid
p=json.load(sys.stdin)
paths=['/usr/local/libexec/homelab-availability-probe.py',
 '/etc/homelab-monitoring/availability.json','/etc/homelab-monitoring/exporter.json']
def digest(path):return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()
assert {path:digest(path) for path in paths}==p['expected_hashes']
source=paths[0];old=pathlib.Path(source).read_bytes();info=pathlib.Path(source).stat()
module={'__name__':'upgrade_validation'}
exec(compile(p['source'],'availability_probe.py','exec'),module)
config=json.loads(pathlib.Path(paths[1]).read_text());module['validate'](config)
def run(*args,check=True):
 return subprocess.run(args,capture_output=True,text=True,check=check,timeout=50)
timer='homelab-availability-probe.timer';job='homelab-availability-probe.service'
exporter='homelab-status-exporter.service'
pid=run('systemctl','show',exporter,'-p','MainPID','--value').stdout.strip();assert pid!='0'
active=run('systemctl','is-active','--quiet',timer,check=False).returncode==0
def publish(data):
 path=pathlib.Path(source);pending=path.with_name('.availability-upgrade-'+uuid.uuid4().hex)
 fd=os.open(pending,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,info.st_mode&0o777)
 try:
  with os.fdopen(fd,'wb') as stream:
   os.fchown(stream.fileno(),info.st_uid,info.st_gid);os.fchmod(stream.fileno(),info.st_mode&0o777)
   stream.write(data);stream.flush();os.fsync(stream.fileno())
  os.replace(pending,path)
  parent=os.open(path.parent,os.O_DIRECTORY|os.O_NOFOLLOW)
  try:os.fsync(parent)
  finally:os.close(parent)
 finally:
  if pending.exists():pending.unlink()
run('systemctl','stop',timer);changed=False
try:
 deadline=time.monotonic()+50
 while run('systemctl','show',job,'-p','ActiveState','--value').stdout.strip() in {'active','activating','reloading','deactivating'}:
  if time.monotonic()>deadline:raise RuntimeError('Previous observer job did not finish')
  time.sleep(.25)
 assert {path:digest(path) for path in paths}==p['expected_hashes']
 publish(p['source'].encode());changed=True
 run('systemctl','start',job)
 names=['cluster_api','cluster_nodes','cluster_quorum','cluster_voters',*config['frontends']]
 receipts={name:json.loads((pathlib.Path('/run/homelab-status')/(name+'.json')).read_text()) for name in names}
 assert all(type(v.get('healthy')) is bool and -30<=time.time()-v['timestamp']<=60 for v in receipts.values())
 assert all(digest(path)==p['expected_hashes'][path] for path in paths[1:])
 assert run('systemctl','show',exporter,'-p','MainPID','--value').stdout.strip()==pid
except BaseException:
 if changed:
  publish(old);run('systemctl','start',job,check=False)
 raise
finally:
 if active:run('systemctl','start',timer)
print(json.dumps({'source_sha256':digest(source),'configuration_unchanged':True,
 'exporter_unchanged':True,'exporter_not_restarted':True,'fresh_receipts':len(receipts),
 'timer_restored':not active or run('systemctl','is-active','--quiet',timer,check=False).returncode==0}))
'''


def main():
    request = read_request()
    host = request['host']
    if host not in {'k3s-cp-01.home.arpa', 'k3s-cp-02.home.arpa'}:
        raise ValueError('Use an enrolled voting observer')
    before = ssh_admin.run(host, INSPECT, password=request.get('ssh_password'))
    transport.archive(host, 'availability-code-before-root-check', before)
    if before['returncode']:
        raise RuntimeError('Observer inspection failed; NAS record retained')
    metadata = json.loads(before['stdout'])
    result = ssh_admin.run(host, UPGRADE,
        {'source': (Path(__file__).parent / 'availability_probe.py').read_text(),
         'expected_hashes': metadata['hashes']},
        password=request.get('ssh_password'), timeout=150)
    transport.archive(host, 'availability-code-root-check-upgrade', result)
    if result['returncode']:
        raise RuntimeError('Observer upgrade failed; NAS record retained')
    print(json.dumps(json.loads(result['stdout'])), flush=True)


if __name__ == '__main__':
    main()
