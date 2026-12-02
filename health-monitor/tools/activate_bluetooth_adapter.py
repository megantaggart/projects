"""Activate an explicitly staged, physically confirmed UB500 Plus; or roll back.

Run only after delivery. Stops scale capture for physical pairing on the new
radio. Never copies pairing keys, pairs automatically, changes controller modes,
or stops unrelated Bluetooth services. All profiles/receipts stay on NAS.
"""
import argparse
import json
from pathlib import Path
import shlex
import subprocess

REMOTE=r'''
import asyncio,datetime,json,os,pathlib,subprocess,sys,uuid
payload=json.load(sys.stdin);bootstrap={'__name__':'bootstrap'}
exec(payload['files']['storage.py'],bootstrap);root=bootstrap['data_root']();guard=bootstrap['require_nas_path']
package=guard(root/'devices'/'adapter-activation-code'/'healthdb');package.mkdir(parents=True,exist_ok=True)
for name,source in payload['files'].items():
    assert pathlib.Path(name).name==name and name.endswith('.py')
    compile(source,name,'exec');guard(package/name).write_text(source)
sys.dont_write_bytecode=True;sys.path.insert(0,str(package.parent))
from healthdb.bluetooth_adapter import list_adapters,resolve_identity,require_identity
from healthdb.withings_agent import require_pairing_storage
require_pairing_storage(root)
profile_path=guard(root/'devices'/'withings-scale.json')
receipt_path=guard(root/'devices'/'withings-adapter-activation.json')
def save(path,value):
    path=guard(path);pending=guard(path.with_suffix('.pending'))
    with pending.open('w') as output:json.dump(value,output,indent=2);output.flush();os.fsync(output.fileno())
    os.replace(pending,path)
def service(action):
    result=subprocess.run(['systemctl',action,'health-monitor-withings.service'],capture_output=True,text=True,timeout=30)
    if result.returncode:raise RuntimeError('Collector service operation failed')
if payload['rollback']:
    receipt=json.loads(receipt_path.read_text())
    assert json.loads(profile_path.read_text())==receipt['new_profile'],'Active profile changed since this switch'
    asyncio.run(resolve_identity(receipt['previous_profile']))
    service('stop');save(profile_path,receipt['previous_profile']);service('start')
    receipt.update(status='rolled_back',rolled_back_at=datetime.datetime.now(datetime.timezone.utc).isoformat());save(receipt_path,receipt)
    print(json.dumps({'status':'rolled_back','details_saved_on_nas':True}));raise SystemExit(0)
staged=json.loads(guard(root/'devices'/'withings-adapter-staged.json').read_text())
assert staged.get('physical_model_confirmed')=='UB500 Plus'
candidate=asyncio.run(resolve_identity(staged['profile']))
assert candidate.get('usb_vendor')=='2357' and candidate.get('usb_product')==staged['adapter'].get('usb_product')
previous=json.loads(profile_path.read_text())
if receipt_path.exists():
    existing=json.loads(receipt_path.read_text())
    if existing.get('new_profile')==previous and previous==staged['profile'] and existing.get('status')!='rolled_back':
        print(json.dumps({'status':'adapter_already_selected','details_saved_on_nas':True}));raise SystemExit(0)
assert {k:v for k,v in staged['profile'].items() if k!='adapter_controller_address'}=={k:v for k,v in previous.items() if k!='adapter_controller_address'},'Staged profile is stale'
original_controller=asyncio.run(resolve_identity(previous))
rollback_profile=dict(previous,adapter_controller_address=original_controller['address'])
receipt={'status':'preparing','original_profile':previous,'previous_profile':rollback_profile,'new_profile':staged['profile'],'started_at':datetime.datetime.now(datetime.timezone.utc).isoformat()}
save(guard(root/'devices'/('withings-adapter-before-'+uuid.uuid4().hex+'.json')),receipt)
service('stop')
try:
    asyncio.run(require_identity(candidate['name'],candidate['address']))
    save(profile_path,staged['profile'])
    receipt.update(status='awaiting_physical_pairing',collector_stopped_for_pairing=True,
                   key_copy_performed=False,controller_modes_changed=False)
    save(receipt_path,receipt)
except BaseException:
    save(profile_path,rollback_profile);service('start');raise
print(json.dumps({'status':receipt['status'],'collector_stopped_for_pairing':True,'details_saved_on_nas':True}))
'''

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rollback',action='store_true');args=parser.parse_args()
    project=Path(__file__).resolve().parents[1]
    files={name:(project/'healthdb'/name).read_text(encoding='utf-8-sig') for name in ('__init__.py','storage.py','bluetooth_adapter.py','withings_agent.py')}
    command='sudo -n /home/megan/projects/health-monitor-reader/.venv/bin/python -c '+shlex.quote(REMOTE)
    result=subprocess.run(['wsl','-d','Ubuntu-24.04','--','ssh','-T','-o','BatchMode=yes','megan@shackubu.home.arpa',command],input=json.dumps({'files':files,'rollback':args.rollback}).encode(),timeout=100)
    raise SystemExit(result.returncode)
