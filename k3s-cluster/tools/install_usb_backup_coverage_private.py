"""Install a payload-free coverage probe; its private manifest stays on NAS."""
import json
from pathlib import Path

import rollout_host_vpn as transport
import ssh_admin


INSTALL = r"""
import grp,json,os,pathlib,pwd,re,subprocess,sys,uuid
p=json.load(sys.stdin)
def write(path,text,mode,group=0):
 path=pathlib.Path(path);temp=path.with_name('.usb-backup-coverage-'+uuid.uuid4().hex)
 fd=os.open(temp,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,mode)
 try:
  with os.fdopen(fd,'w') as out:
   os.fchown(out.fileno(),0,group);out.write(text);out.flush();os.fsync(out.fileno())
  os.replace(temp,path)
 finally:temp.unlink(missing_ok=True)
for name,source in p['sources'].items():
 assert name in {'usb_backup_coverage.py','status_probe.py'};compile(source,name,'exec')
 write('/usr/local/libexec/homelab-usb-backup/'+name,source,0o755)
write('/etc/homelab-usb-backup/coverage.json',json.dumps(p['config'],indent=2)+'\n',0o600)
unit='''[Unit]
Description=Detect NAS folders missing a USB backup assignment
After=network-online.target
RequiresMountsFor=/mnt/nas-backup-source /mnt/nas-backup-evidence
[Service]
Type=oneshot
User=root
Group=root
UMask=0077
LimitCORE=0
MemorySwapMax=0
MemoryMax=128M
TimeoutStartSec=90s
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/run/homelab-status /mnt/nas-backup-evidence
StandardOutput=null
StandardError=null
ExecStart=/usr/bin/python3 /usr/local/libexec/homelab-usb-backup/usb_backup_coverage.py --config /etc/homelab-usb-backup/coverage.json
'''
timer='''[Unit]
Description=Watch for newly unassigned NAS folders
[Timer]
OnBootSec=2min
OnUnitActiveSec=5min
AccuracySec=15s
Unit=homelab-usb-backup-coverage.service
[Install]
WantedBy=timers.target
'''
for suffix,text in [('service',unit),('timer',timer)]:
 write('/etc/systemd/system/homelab-usb-backup-coverage.'+suffix,text,0o644)
def run(args):
 result=subprocess.run(args,capture_output=True,text=True,timeout=105)
 if result.returncode:raise RuntimeError('Coverage installation command failed')
 return result.stdout
run(['systemd-analyze','verify','/etc/systemd/system/homelab-usb-backup-coverage.service','/etc/systemd/system/homelab-usb-backup-coverage.timer'])
run(['systemctl','daemon-reload']);run(['systemctl','enable','--now','homelab-usb-backup-coverage.timer']);run(['systemctl','start','homelab-usb-backup-coverage.service'])
receipt=json.loads(pathlib.Path('/run/homelab-status/usb_backup_coverage.json').read_text())
exporter='homelab-status-exporter.service'
command=run(['systemctl','show',exporter,'-p','ExecStart','--value'])
names=re.findall(r'--config(?:=|\s+)(/[A-Za-z0-9_./-]+)',command)
path=pathlib.Path(names[0] if len(names)==1 else '/etc/homelab-monitoring/exporter.json')
assert path.is_relative_to('/etc/homelab-monitoring') and path.resolve(strict=True)==path
info=path.stat();settings=json.loads(path.read_text())
settings['sources']['usb_backup_coverage']={'path':'/run/homelab-status/usb_backup_coverage.json','max_age_seconds':360}
identity=dict(line.split('=',1) for line in run(['systemctl','show',exporter,'-p','User','-p','Group']).splitlines() if '=' in line)
group=grp.getgrnam(identity['Group']).gr_gid if identity.get('Group') else pwd.getpwnam(identity['User']).pw_gid
write(path,json.dumps(settings,indent=2)+'\n',info.st_mode & 0o777,group=group)
run(['systemctl','restart',exporter])
assert run(['systemctl','is-active',exporter]).strip()=='active'
print(json.dumps({'coverage_service_installed':True,'coverage_healthy':receipt['healthy'],
 'unassigned_entries':receipt.get('unassigned_entries'),'coverage_check_failed':receipt.get('coverage_check_failed',False)}))
"""


def main():
    config = transport.ssh_python('agent.home.arpa', r'''
import json,sys
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
from service_state import NASStore
with NASStore('/mnt/nas/Health/health-monitor','review/infrastructure/nas-backup') as store:
 print(json.dumps(store.read_json('coverage-config.json')))
''')
    sources = {name: (Path(__file__).parent / name).read_text()
               for name in ('usb_backup_coverage.py', 'status_probe.py')}
    result = ssh_admin.run('k3s-cp-01.home.arpa', INSTALL, {'config': config, 'sources': sources}, timeout=200)
    transport.archive('k3s-cp-01.home.arpa', 'usb-backup-coverage-installed', result)
    if result['returncode']:
        raise RuntimeError('Coverage installation failed; private diagnostics retained on NAS')
    print(json.dumps(json.loads(result['stdout'])))


if __name__ == '__main__': main()
