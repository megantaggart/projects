"""Inspect/stage an arriving USB radio; never changes the active scale profile.

All controller identities, USB IDs and candidate configuration stay on NAS.
The explicit label-confirmation flag attests the attached adapter is UB500 Plus;
USB vendor alone is never treated as model identification.
"""

import argparse
import hashlib
import json
from pathlib import Path
import shlex
import subprocess

REMOTE = r'''
import asyncio,json,pathlib,os,sys,datetime
payload=json.load(sys.stdin)
bootstrap={'__name__':'bootstrap'};exec(payload['files']['storage.py'],bootstrap)
root=bootstrap['data_root']();guard=bootstrap['require_nas_path']
package=guard(root/'devices'/'adapter-preparation-code'/'healthdb');package.mkdir(parents=True,exist_ok=True)
for name,source in payload['files'].items():
    assert pathlib.Path(name).name==name and name.endswith('.py')
    compile(source,name,'exec');guard(package/name).write_text(source)
sys.dont_write_bytecode=True;sys.path.insert(0,str(package.parent))
from healthdb.bluetooth_adapter import list_adapters,choose_adapter
from healthdb.bluetooth_inventory import inspect_bluetooth,save_inventory,safe_summary
adapters=asyncio.run(list_adapters())
report=inspect_bluetooth(adapters)
if payload['stage']:
    profile=json.loads(guard(root/'devices'/'withings-scale.json').read_text())
    if not payload['confirmed_label']:raise ValueError('Confirm the physical UB500 Plus label before staging')
    candidates=[item for item in adapters if item.get('usb_vendor')=='2357']
    if len(candidates)!=1:raise ValueError('Exactly one attached TP-Link USB radio is required; no selection guessed')
    candidate=candidates[0]
    staged=dict(profile,adapter_controller_address=candidate['address'])
    choose_adapter(adapters,staged)
    destination=guard(root/'devices'/'withings-adapter-staged.json')
    pending=guard(destination.with_suffix('.pending'))
    document={'profile':staged,'adapter':candidate,'physical_model_confirmed':'UB500 Plus','activation':'not_applied','staged_at':report['checked_at']}
    with pending.open('w') as output:json.dump(document,output,indent=2);output.flush();os.fsync(output.fileno())
    os.replace(pending,destination)
    report['status']='candidate_staged_not_activated'
save_inventory(report)
print(json.dumps(safe_summary(report)))
'''


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage-tplink',action='store_true')
    parser.add_argument('--confirm-label-ub500-plus',action='store_true')
    args=parser.parse_args()
    if args.stage_tplink and not args.confirm_label_ub500_plus:
        parser.error('Staging requires confirmation of the physical model label')
    project=Path(__file__).resolve().parents[1]
    files={name:(project/'healthdb'/name).read_text(encoding='utf-8-sig') for name in ('__init__.py','storage.py','bluetooth_adapter.py','bluetooth_inventory.py')}
    command='/home/megan/projects/health-monitor-reader/.venv/bin/python -c '+shlex.quote(REMOTE)
    result=subprocess.run(['wsl','-d','Ubuntu-24.04','--','ssh','-T','-o','BatchMode=yes','megan@shackubu.home.arpa',command],input=json.dumps({'files':files,'stage':args.stage_tplink,'confirmed_label':args.confirm_label_ub500_plus}).encode(),timeout=180)
    raise SystemExit(result.returncode)


if __name__=='__main__':main()
