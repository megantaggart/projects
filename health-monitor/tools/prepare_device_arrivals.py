"""Stage a hash-verified readiness bundle on NAS; no sensor or service changes."""
import hashlib
import io
import json
from pathlib import Path
import shlex
import subprocess
import tarfile

REMOTE=r'''
import hashlib,json,pathlib,sys,tarfile,datetime,os
header=json.loads(sys.stdin.buffer.readline())
namespace={'__name__':'bootstrap'};exec(header['storage'],namespace)
root=namespace['data_root']();guard=namespace['require_nas_path']
destination=guard(root/'preparations'/header['version']);destination.mkdir(parents=True,exist_ok=True)
with tarfile.open(fileobj=sys.stdin.buffer,mode='r|') as archive:
    for member in archive:
        relative=pathlib.PurePosixPath(member.name)
        assert member.isfile() and not relative.is_absolute() and '..' not in relative.parts
        assert member.name in header['manifest']
        data=archive.extractfile(member).read();assert hashlib.sha256(data).hexdigest()==header['manifest'][member.name]
        path=guard(destination.joinpath(*relative.parts));path.parent.mkdir(parents=True,exist_ok=True)
        if path.exists():assert path.read_bytes()==data
        else:path.write_bytes(data)
for name,digest in header['manifest'].items():assert hashlib.sha256(guard(destination/name).read_bytes()).hexdigest()==digest
receipt={'prepared_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'version':header['version'],'bundle':str(destination),
         'manifest':header['manifest'],'models':['Bangle.js 2','A&D UA-651BLE','TP-Link UB500 Plus','MR60BHA2','urine-strip optical bench'],
         'status':'prepared_awaiting_physical_acceptance','device_connections_attempted':False,'new_services_enabled':False,
         'real_data_storage':'NAS only','strip_brand_dimensions_and_reusable_camera':'awaiting_confirmation'}
guard(root/'devices'/'device-arrival-readiness.json').write_text(json.dumps(receipt,indent=2))
print(json.dumps({'status':receipt['status'],'files_verified':len(header['manifest']),'devices_connected':False,'new_services_enabled':False,'details_saved_on_nas':True}))
'''


def main():
    project=Path(__file__).resolve().parents[1]
    files=[]
    for directory,suffixes in [('healthdb',{'.py','.js','.css','.html'}),('tools',{'.py'}),('tests',{'.py','.cjs'}),('docs',{'.md'}),('devices/bangle2',{'.js','.cjs'}),('hardware/strip-reader',{'.scad','.stl','.png','.json'})]:
        files.extend(path for path in (project/directory).rglob('*') if path.is_file() and path.suffix in suffixes and '__pycache__' not in path.parts)
    files += [project/name for name in ['AGENTS.md','README.md','DESIGN.md','Dockerfile','compose.yaml','.dockerignore',
                                       'examples/laboratory.json','hardware/strip-reader/Dockerfile.tools']]
    payloads={path.relative_to(project).as_posix():path.read_bytes() for path in sorted(set(files))}
    manifest={name:hashlib.sha256(data).hexdigest() for name,data in payloads.items()}
    version=hashlib.sha256(json.dumps(manifest,sort_keys=True).encode()).hexdigest()[:16]
    header={'manifest':manifest,'version':version,'storage':payloads['healthdb/storage.py'].decode('utf-8-sig')}
    child=subprocess.Popen(['wsl','-d','Ubuntu-24.04','--','ssh','-T','-o','BatchMode=yes','megan@agent.home.arpa','python3 -c '+shlex.quote(REMOTE)],stdin=subprocess.PIPE)
    try:
        child.stdin.write(json.dumps(header).encode()+b'\n');child.stdin.flush()
        with tarfile.open(fileobj=child.stdin,mode='w|') as archive:
            for name,data in payloads.items():
                info=tarfile.TarInfo(name);info.size=len(data);archive.addfile(info,io.BytesIO(data))
        child.stdin.close();code=child.wait(timeout=120)
    except BaseException:
        child.kill();child.wait();raise
    raise SystemExit(code)


if __name__=='__main__':main()
