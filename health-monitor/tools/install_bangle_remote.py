"""Prepare or explicitly run the NAS-only watch installer on ShackUbu.

Default stages code and an install plan without radio access. --pair/--install
require the physical and security confirmations described in bangle2-install.md.
No address, passkey, health payload or clock value is supplied on this CLI.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shlex
import subprocess

STATUSES={'install_plan_prepared','already_authenticated','authenticated_pairing_saved_on_nas',
          'already_installed_verified','installed_verified_not_started','install_check_failed'}
REMOTE=r'''
import hashlib,json,os,pathlib,subprocess,sys
payload=json.load(sys.stdin);namespace={'__name__':'bootstrap'}
exec(payload['files']['healthdb/storage.py'],namespace);root=namespace['data_root']();guard=namespace['require_nas_path']
assert payload['mode'] in ('plan','pair','install')
version=hashlib.sha256(json.dumps(payload['files'],sort_keys=True).encode()).hexdigest()[:16]
directory=guard(root/'devices'/'bangle2'/'installer-code'/version);directory.mkdir(parents=True,exist_ok=True)
allowed={'healthdb/__init__.py','healthdb/storage.py','healthdb/bluetooth_adapter.py','healthdb/bangle.py',
         'healthdb/bangle_transport.py','healthdb/bangle_capture.py','tools/install_bangle.py','devices/bangle2/healthmon.boot.js'}
assert set(payload['files'])==allowed
for name,source in payload['files'].items():
    if name.endswith('.py'):compile(source,name,'exec')
    destination=guard(directory/name);destination.parent.mkdir(parents=True,exist_ok=True)
    if destination.exists():assert destination.read_text()==source
    else:destination.write_text(source)
arguments=[] if payload['mode']=='plan' else ['--'+payload['mode']]
environment=dict(os.environ,PYTHONPATH=str(directory),PYTHONDONTWRITEBYTECODE='1')
result=subprocess.run(['/home/megan/projects/health-monitor-reader/.venv/bin/python',str(directory/'tools/install_bangle.py'),*arguments],
                      capture_output=True,env=environment,timeout=210)
logs=guard(root/'devices'/'bangle2');logs.mkdir(parents=True,exist_ok=True)
guard(logs/'last-installer.stdout.log').write_bytes(result.stdout)
guard(logs/'last-installer.stderr.log').write_bytes(result.stderr)
try:
    summary=json.loads(result.stdout)
    assert set(summary)=={'status','details_saved_on_nas'}
    assert summary['status'] in ('install_plan_prepared','already_authenticated','authenticated_pairing_saved_on_nas',
                                 'already_installed_verified','installed_verified_not_started','install_check_failed')
    assert isinstance(summary['details_saved_on_nas'],bool)
except Exception:summary={'status':'install_check_failed','details_saved_on_nas':True}
print(json.dumps(summary));raise SystemExit(result.returncode if result.returncode else (1 if summary['status']=='install_check_failed' else 0))
'''


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument('--plan',action='store_true',help='Stage a NAS install plan without radio access (default)')
    modes.add_argument('--pair',action='store_true')
    modes.add_argument('--install',action='store_true')
    args=parser.parse_args(argv)
    project=Path(__file__).resolve().parents[1]
    names=['healthdb/'+name+'.py' for name in ['__init__','storage','bluetooth_adapter','bangle','bangle_transport','bangle_capture']]
    names+=['tools/install_bangle.py','devices/bangle2/healthmon.boot.js']
    files={name:(project/name).read_text(encoding='utf-8-sig') for name in names}
    mode='pair' if args.pair else 'install' if args.install else 'plan'
    try:
        result=subprocess.run(['wsl','-d','Ubuntu-24.04','--','ssh','-T','-o','BatchMode=yes','megan@shackubu.home.arpa','python3 -c '+shlex.quote(REMOTE)],
                              input=json.dumps({'files':files,'mode':mode}).encode(),capture_output=True,timeout=250)
        summary=json.loads(result.stdout)
        if set(summary)!={'status','details_saved_on_nas'} or summary['status'] not in STATUSES or not isinstance(summary['details_saved_on_nas'],bool):
            raise ValueError('Invalid private installer summary')
        print(json.dumps(summary));return result.returncode
    except Exception:
        print(json.dumps({'status':'install_check_failed','details_saved_on_nas':False}));return 1


if __name__=='__main__':raise SystemExit(main())
