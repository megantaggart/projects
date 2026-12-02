"""Install bounded Pi gateway mount/service recovery; password arrives via stdin."""
import argparse
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys

REMOTE = r"""
import json,os,pathlib,subprocess,sys
p=json.load(sys.stdin);gateway=p['gateway']
namespace={'__name__':'bootstrap'};exec(p['files']['storage.py'],namespace)
root=namespace['data_root']();guard=namespace['require_nas_path']
assert (root/'devices/gateways'/gateway/'bluetooth-storage-setup.json').is_file()
package=pathlib.Path('/usr/local/lib/health-monitor-gateway/healthdb');package.mkdir(parents=True,exist_ok=True)
for name,source in p['files'].items():
    assert pathlib.Path(name).name==name and name.endswith('.py');compile(source,name,'exec');(package/name).write_text(source)
unit='''[Unit]
Description=Recover scoped health NAS mounts and Bluetooth gateway
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
Environment=PYTHONPATH=/usr/local/lib/health-monitor-gateway
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=HEALTHDB_GATEWAY='''+gateway+'''
ExecStart=/usr/bin/python3 -m healthdb.gateway_recovery
TimeoutStartSec=120
StandardOutput=null
StandardError=null
'''
timer='''[Unit]
Description=Retry health gateway after network or NAS interruption

[Timer]
OnBootSec=20
OnUnitInactiveSec=20
AccuracySec=2
Unit=health-monitor-gateway-reconcile.service

[Install]
WantedBy=timers.target
'''
system=pathlib.Path('/etc/systemd/system')
(system/'health-monitor-gateway-reconcile.service').write_text(unit)
(system/'health-monitor-gateway-reconcile.timer').write_text(timer)
for name,where in [('mnt-nas-Health','/mnt/nas/Health'),('mnt-healthbluetooth','/mnt/healthbluetooth')]:
    mount=system/(name+'.mount');text=mount.read_text().replace('TimeoutSec=30','TimeoutSec=20');mount.write_text(text)
    auto='[Unit]\nDescription=Automount scoped health NAS storage\n\n[Automount]\nWhere='+where+'\nTimeoutIdleSec=0\n\n[Install]\nWantedBy=multi-user.target\n'
    (system/(name+'.automount')).write_text(auto)
record={'gateway':gateway,'status':'recovery_installed_not_yet_outage_tested','collector_activation_required':True,'retry_interval_seconds':20,'unit':unit,'timer':timer}
guard(root/'devices/gateways'/gateway/'recovery-preparation.json').write_text(json.dumps(record,indent=2))
def run(*args):
    r=subprocess.run(args,capture_output=True,text=True,timeout=30);assert r.returncode==0
run('systemctl','daemon-reload')
run('systemctl','enable','health-monitor-gateway-reconcile.timer')
for name in ('mnt-nas-Health','mnt-healthbluetooth'):
    run('systemctl','disable',name+'.mount')
    run('systemctl','enable',name+'.automount')
print(json.dumps({'status':'recovery_units_prepared','outage_test_pending':True,'collector_activation_required':True,'details_saved_on_nas':True}))
"""


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host',required=True);parser.add_argument('--gateway',required=True)
    args=parser.parse_args()
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}',args.host):parser.error('Invalid host')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}',args.gateway):parser.error('Invalid gateway')
    password=sys.stdin.readline().rstrip('\n');assert password
    project=Path(__file__).resolve().parents[1]
    files={name:(project/'healthdb'/name).read_text(encoding='utf-8-sig') for name in ('__init__.py','storage.py','gateway_paths.py','gateway_recovery.py')}
    command='sudo -k -S -p "" python3 -c '+shlex.quote(REMOTE)
    result=subprocess.run(['ssh','-T','-o','BatchMode=yes','megan@'+args.host,command],input=password+'\n'+json.dumps({'gateway':args.gateway,'files':files}),capture_output=True,text=True,timeout=180)
    if result.returncode:
        print(json.dumps({'status':'recovery_preparation_failed','details_saved_on_nas':False}));return result.returncode
    print(json.dumps(json.loads(result.stdout)));return 0


if __name__=='__main__':raise SystemExit(main())
