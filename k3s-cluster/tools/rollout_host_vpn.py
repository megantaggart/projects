"""Controller for one inspected host; private JSON request on stdin only.

Run under WSL or Windows with its authorised WSL SSH key. Required inputs:
host, ssh_password, phase (install/verify/accept). No arguments carry secrets.
Detailed results go to pinned NAS descriptors, stdout contains only outcomes.
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time

from ssh_admin import run

TOOLS = Path(__file__).resolve().parent


def ssh_python(host, program, payload=None, timeout=45):
    command = ['ssh', '-4', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
               '-o', 'ControlMaster=no', '-o', 'ControlPath=none',
               '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=2',
               'megan@' + host, 'python3 -c ' + shlex.quote(program)]
    if os.name == 'nt':
        command = ['wsl', '-d', 'Ubuntu-24.04', '--', *command]
    result = subprocess.run(command, input=json.dumps(payload or {}), text=True,
                            capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError('Private SSH source/archive operation failed')
    return json.loads(result.stdout) if result.stdout.strip() else None


def archive(host, phase, result):
    helper = (TOOLS / 'backup_k3s.py').read_text()
    program = '''
import json,sys,os
ns={'__name__':'nas_archive_helper'}
exec(HELPER,ns)
p=json.load(sys.stdin)
fd=ns['open_destination']('/mnt/nas/Health/health-monitor',
    ['review','infrastructure','vpn',p['node']])
try: ns['atomic_write'](fd,p['filename'],[json.dumps(p['record'],indent=2).encode()])
finally: os.close(fd)
'''.replace('HELPER', repr(helper))
    now = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    ssh_python('agent.home.arpa', program, {'node': host.split('.')[0],
               'filename': phase + '-' + now + '.json', 'record': result})


VERIFY = r'''
import json,sys,subprocess,socket
sys.path.insert(0,'/usr/local/libexec/homelab-vpn')
import vpn_runtime
c=vpn_runtime.config()
receipt=vpn_runtime.check_status(c)
out={'vpn':receipt}
for name,args in {
 'updates':['ip','netns','exec',c['update_namespace'],'curl','-4','--silent','--show-error','--fail','--max-time','12','https://api.ipify.org'],
 'lan_dns':['getent','hosts','agent.home.arpa'],
 'local_service':['systemctl','is-active','k3s.service' if socket.gethostname().startswith('k3s-cp-') else 'k3s-agent.service'],
}.items():
 p=subprocess.run(args,capture_output=True,text=True,timeout=20)
 out[name]={'code':p.returncode,'stdout':p.stdout,'stderr':p.stderr}
print(json.dumps(out))
'''


def main():
    request = json.load(sys.stdin)
    host = request['host']
    if not re.fullmatch(r'(?:agent|k3s-[a-z0-9-]+)\.home\.arpa', host):
        raise ValueError('Use an inspected cluster DNS name')
    phase = request['phase']
    password = request.get('ssh_password')
    if phase == 'install':
        source = r'''
import json,sys,pathlib,subprocess,os
sys.dont_write_bytecode=True
root=pathlib.Path('/mnt/nas/Health/health-monitor')
receipt=json.loads((root/'devices/device-arrival-readiness.json').read_text())
sys.path.insert(0,receipt['bundle'])
from healthdb.storage import data_root,require_nas_path
assert data_root()==root
request=json.load(sys.stdin)
plan=json.loads(require_nas_path(root/'review/infrastructure/vpn/host-plan.json').read_text())[request['host']]
x=json.loads(subprocess.run(['docker','inspect','torrent-desk-vpn'],capture_output=True,text=True,check=True).stdout)[0]
env=dict(s.split('=',1) for s in x['Config']['Env'] if '=' in s)
for name,key in [('username','OPENVPN_USER_SECRETFILE'),('password','OPENVPN_PASSWORD_SECRETFILE')]:
 plan[name]=subprocess.run(['docker','exec','torrent-desk-vpn','cat',env[key]],capture_output=True,text=True,check=True).stdout.strip()
if plan['expected_hostname']=='k3s-cp-02':plan['policy']['allow_lan_discovery']=True
print(json.dumps(plan))
'''
        payload = ssh_python('agent.home.arpa', source, {'host': host})
        payload['sources'] = {name: (TOOLS / name).read_text()
                              for name in ['vpn_policy.py', 'vpn_runtime.py', 'vpn_profiles.py']}
        result = run(host, (TOOLS / 'install_host_vpn.py').read_text(), payload,
                     password=password, timeout=400)
        # The return record contains commands/results, never the input secrets.
        archive(host, phase, result)
        if result['returncode']:
            raise RuntimeError('Remote installer did not return a result')
        report = json.loads(result['stdout'])
        print(json.dumps({'host': host.split('.')[0], 'status': report['status']}))
    elif phase == 'verify':
        result = run(host, VERIFY, password=password, timeout=90)
        archive(host, phase, result)
        if result['returncode']:
            raise RuntimeError('Remote verification failed')
        report = json.loads(result['stdout'])
        print(json.dumps({'host': host.split('.')[0], 'vpn': report['vpn'],
                          'updates_work': report['updates']['code'] == 0,
                          'lan_dns_work': report['lan_dns']['code'] == 0,
                          'cluster_service_active': report['local_service']['code'] == 0}))
    elif phase == 'accept':
        # Only after independent network-loss/boot tests. Recheck before removing
        # the safety rollback; this is not an automated approval of those tests.
        result = run(host, VERIFY, password=password, timeout=90)
        report = json.loads(result['stdout'])
        assert report['vpn']['healthy'] and report['vpn']['guard_enforced']
        assert all(report[name]['code'] == 0 for name in ['updates', 'lan_dns', 'local_service'])
        accept = r'''
import subprocess,json
p=subprocess.run(['systemctl','disable','--now','homelab-vpn-bootstrap-rollback.timer'],capture_output=True,text=True)
print(json.dumps({'bootstrap_timer_disabled':p.returncode==0}))
'''
        accepted = run(host, accept, password=password)
        archive(host, phase, {'verification': result, 'acceptance': accepted})
        success = accepted['returncode'] == 0 and json.loads(accepted['stdout']).get('bootstrap_timer_disabled') is True
        print(json.dumps({'host': host.split('.')[0], 'accepted': success}))
    else:
        raise ValueError('Unknown rollout phase')


if __name__ == '__main__':
    main()
