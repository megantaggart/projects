"""Build isolated camera inspection tools on the agent; no camera access."""
import json
from pathlib import Path
import shlex
import subprocess

REMOTE=r'''
import pathlib,json,subprocess,sys
payload=json.load(sys.stdin);namespace={'__name__':'bootstrap'};exec(payload['storage'],namespace)
root=namespace['data_root']();guard=namespace['require_nas_path']
guard(root/'review').mkdir(parents=True,exist_ok=True)
guard(root/'devices'/'strip-camera').mkdir(parents=True,exist_ok=True)
with guard(root/'review'/'camera-tools-image-build.log').open('wb') as log:
    built=subprocess.run(['docker','build','-t','health-monitor-camera-tools:local','-'],input=payload['dockerfile'].encode(),stdout=log,stderr=log,timeout=300)
if built.returncode:print(json.dumps({'status':'camera_tools_build_failed','details_saved_on_nas':True}));raise SystemExit(1)
with guard(root/'review'/'camera-tools-image-check.log').open('wb') as log:
    checked=subprocess.run(['docker','run','--rm','--network','none','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--log-driver','none','health-monitor-camera-tools:local'],stdout=log,stderr=log,timeout=20)
receipt={'status':'camera_tools_prepared' if checked.returncode==0 else 'camera_tools_check_failed','host_packages_changed':False,'camera_accessed':False,'details_saved_on_nas':True}
guard(root/'devices'/'strip-camera'/'tools-preparation.json').write_text(json.dumps(receipt,indent=2))
print(json.dumps(receipt));raise SystemExit(checked.returncode)
'''
if __name__=='__main__':
    root=Path(__file__).resolve().parents[1]
    payload={'storage':(root/'healthdb'/'storage.py').read_text(encoding='utf-8-sig'),'dockerfile':(root/'hardware'/'strip-reader'/'Dockerfile.tools').read_text()}
    result=subprocess.run(['wsl','-d','Ubuntu-24.04','--','ssh','-T','-o','BatchMode=yes','megan@agent.home.arpa','python3 -c '+shlex.quote(REMOTE)],input=json.dumps(payload).encode(),timeout=340)
    raise SystemExit(result.returncode)
