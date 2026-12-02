"""Workstation entry point for NAS-profiled radar preflight/capture on the agent.

Default creates/checks the private NAS profile without opening UART. Capture is
explicit; serial identity, firmware and physical confirmations are read on NAS.
"""
import argparse
import json
import math
from pathlib import Path
import shlex
import subprocess

REMOTE = r'''
import hashlib,json,os,pathlib,subprocess,sys
payload=json.load(sys.stdin);namespace={'__name__':'bootstrap'}
exec(payload['files']['storage.py'],namespace);root=namespace['data_root']();guard=namespace['require_nas_path']
version=hashlib.sha256(json.dumps(payload['files'],sort_keys=True).encode()).hexdigest()[:16]
directory=guard(root/'devices'/'mr60bha2'/'code'/version);package=guard(directory/'healthdb');package.mkdir(parents=True,exist_ok=True)
for name,source in payload['files'].items():
    assert name in ('__init__.py','storage.py','radar_mr60bha2.py','check_radar.py')
    compile(source,name,'exec')
    destination=guard((directory if name=='check_radar.py' else package)/name)
    if destination.exists():assert destination.read_text()==source
    else:destination.write_text(source)
arguments=[]
if payload['capture']:arguments.append('--capture')
if payload['seconds'] is not None:
    import math
    assert isinstance(payload['seconds'],(int,float)) and math.isfinite(payload['seconds']) and 1<=payload['seconds']<=3600
    arguments+=['--seconds',str(payload['seconds'])]
environment=dict(os.environ,PYTHONPATH=str(directory),PYTHONDONTWRITEBYTECODE='1')
result=subprocess.run([sys.executable,str(directory/'check_radar.py'),*arguments],capture_output=True,env=environment,timeout=3700)
logs=guard(root/'devices'/'mr60bha2');logs.mkdir(parents=True,exist_ok=True)
guard(logs/'last-check.stderr.log').write_bytes(result.stderr)
guard(logs/'last-check.stdout.log').write_bytes(result.stdout)
try:
    summary=json.loads(result.stdout)
    status=summary.get('status')
    assert status in ('profile_created_on_nas','preflight_incomplete','preflight_ready','capture_saved_on_nas')
    public={'status':status,'details_saved_on_nas':True,'uart_opened':bool(payload['capture'])}
    if not payload['capture']:public['capture_ready']=summary.get('capture_ready') is True
except Exception:public={'status':'radar_check_failed','details_saved_on_nas':True}
print(json.dumps(public));raise SystemExit(result.returncode if result.returncode else (0 if public['status']!='radar_check_failed' else 1))
'''


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture',action='store_true')
    parser.add_argument('--seconds',type=float)
    args=parser.parse_args(argv)
    if args.seconds is not None and (not math.isfinite(args.seconds) or not 1<=args.seconds<=3600):
        parser.error('seconds must be between 1 and 3600')
    if args.seconds is not None and not args.capture:parser.error('--seconds requires --capture')
    project=Path(__file__).resolve().parents[1]
    files={name:(project/'healthdb'/name).read_text(encoding='utf-8-sig') for name in ['__init__.py','storage.py','radar_mr60bha2.py']}
    files['check_radar.py']=(project/'tools'/'check_radar.py').read_text(encoding='utf-8-sig')
    try:
        result=subprocess.run(['wsl','-d','Ubuntu-24.04','--','ssh','-T','-o','BatchMode=yes','megan@agent.home.arpa','python3 -c '+shlex.quote(REMOTE)],
                              input=json.dumps({'files':files,'capture':args.capture,'seconds':args.seconds}).encode(),capture_output=True,timeout=3750)
        summary=json.loads(result.stdout)
        if summary.get('status') not in ['profile_created_on_nas','preflight_incomplete','preflight_ready','capture_saved_on_nas','radar_check_failed']:
            raise ValueError('Invalid private checker status')
        allowed={'status','details_saved_on_nas','uart_opened','capture_ready'}
        if not set(summary)<=allowed:raise ValueError('Unexpected checker fields')
        print(json.dumps(summary));return result.returncode
    except Exception:
        print(json.dumps({'status':'radar_check_failed','details_saved_on_nas':False}));return 1


if __name__=='__main__':raise SystemExit(main())
