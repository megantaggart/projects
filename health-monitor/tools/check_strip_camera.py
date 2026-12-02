"""Inspect UVC capabilities without taking pictures; all details stay on NAS."""
import json
from pathlib import Path
import shlex
import subprocess

REMOTE=r'''
import json,pathlib,sys
payload=json.load(sys.stdin);namespace={'__name__':'bootstrap'}
exec(payload['storage.py'],namespace);root=namespace['data_root']();guard=namespace['require_nas_path']
package=guard(root/'devices'/'strip-camera'/'preparation-code'/'healthdb');package.mkdir(parents=True,exist_ok=True)
for name,source in payload.items():
    assert pathlib.Path(name).name==name and name.endswith('.py')
    compile(source,name,'exec');guard(package/name).write_text(source)
sys.dont_write_bytecode=True;sys.path.insert(0,str(package.parent))
from healthdb.strip_camera import inspect_camera
print(json.dumps(inspect_camera()))
'''

if __name__=='__main__':
    root=Path(__file__).resolve().parents[1]
    files={name:(root/'healthdb'/name).read_text(encoding='utf-8-sig') for name in ['__init__.py','storage.py','strip_camera.py']}
    result=subprocess.run(['wsl','-d','Ubuntu-24.04','--','ssh','-T','-o','BatchMode=yes','megan@agent.home.arpa','python3 -c '+shlex.quote(REMOTE)],input=json.dumps(files).encode(),timeout=80)
    raise SystemExit(result.returncode)
