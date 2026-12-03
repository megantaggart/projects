"""Persist workload boot ordering without restarting workloads.

Private stdin supplies inspected hosts, sudo authentication and explicit units.
The original drop-ins and process identities are archived on NAS before writes.
Only K3s and Docker may receive this required-VPN boot dependency.
"""
import json

from private_admin_input import read_request
from rollout_host_vpn import archive
import ssh_admin


PROGRAM = r'''
import json,os,pathlib,subprocess,sys,uuid
p=json.load(sys.stdin)
allowed={'k3s.service','k3s-agent.service','docker.service'}
units=p['units']
assert units and len(set(units))==len(units) and set(units)<=allowed
content='[Unit]\nRequires=homelab-vpn-guard.service\nAfter=homelab-vpn-guard.service\n'
def run(args):
 r=subprocess.run(args,capture_output=True,text=True,timeout=30)
 if r.returncode:raise RuntimeError('Workload VPN gate operation failed')
 return r.stdout.strip()
def state(unit):
 values=run(['systemctl','show',unit,'-p','LoadState','-p','ActiveState','-p','MainPID','-p','ExecMainStartTimestampMonotonic','-p','Requires','-p','After'])
 result=dict(line.split('=',1) for line in values.splitlines() if '=' in line)
 assert result['LoadState']=='loaded' and result['ActiveState']=='active'
 return result
assert run(['systemctl','is-active','homelab-vpn-guard.service'])=='active'
assert run(['systemctl','is-enabled','homelab-vpn-guard.service'])=='enabled'
root=pathlib.Path('/etc/systemd/system')
assert root.resolve()==root
before={}
for unit in units:
 path=root/(unit+'.d')/'95-homelab-vpn-guard.conf'
 assert not path.parent.is_symlink() and not path.is_symlink()
 if path.parent.exists():assert path.parent.resolve()==path.parent
 before[unit]={'state':state(unit),'dropin':path.read_text() if path.exists() else None}
if p['phase']=='inspect':
 print(json.dumps(before));raise SystemExit
assert p['phase']=='apply' and before==p['before']
for unit in units:
 path=root/(unit+'.d')/'95-homelab-vpn-guard.conf'
 path.parent.mkdir(mode=0o755,exist_ok=True)
 temporary=path.parent/('.vpn-guard-'+uuid.uuid4().hex)
 fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644)
 with os.fdopen(fd,'w') as output:output.write(content);output.flush();os.fsync(output.fileno())
 os.replace(temporary,path)
 directory=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
 try:os.fsync(directory)
 finally:os.close(directory)
run(['systemd-analyze','verify',*units])
run(['systemctl','daemon-reload'])
after={unit:state(unit) for unit in units}
for unit,values in after.items():
 assert 'homelab-vpn-guard.service' in values['Requires'].split()
 assert 'homelab-vpn-guard.service' in values['After'].split()
 assert all(values[key]==before[unit]['state'][key] for key in ('MainPID','ExecMainStartTimestampMonotonic'))
print(json.dumps({'units':after,'required_and_ordered':True,'processes_unchanged':True,'services_restarted':False}))
'''


def main():
    request = read_request()
    total = 0
    for item in request['hosts']:
        def remote(payload):
            result = ssh_admin.run(item['host'], PROGRAM, payload,
                                   password=item.get('ssh_password'), timeout=90)
            if result['returncode']:
                archive(item['host'], 'workload-vpn-gate-error', result)
                raise RuntimeError('Workload gate failed; private NAS receipt retained')
            return json.loads(result['stdout'])
        before = remote({'phase': 'inspect', 'units': item['units']})
        archive(item['host'], 'workload-vpn-gate-before', before)
        after = remote({'phase': 'apply', 'units': item['units'], 'before': before})
        archive(item['host'], 'workload-vpn-gate-acceptance', after)
        total += len(item['units'])
    print(json.dumps({'hosts_updated': len(request['hosts']), 'units_gated': total,
                      'services_restarted': False, 'before_and_after_on_nas': True}))


if __name__ == '__main__':
    main()
