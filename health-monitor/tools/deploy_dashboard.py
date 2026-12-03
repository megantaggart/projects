"""Explicit legacy Docker rollback only; normal dashboard deployment uses K3s."""

import argparse
import base64
import hashlib
import io
import json
from pathlib import Path
import shlex
import subprocess
import tarfile


REMOTE = r'''
import hashlib,json,os,pathlib,subprocess,sys,tarfile,time,urllib.request,urllib.error
root=pathlib.Path('/mnt/nas/Health/health-monitor')
mount=json.loads(subprocess.check_output(['findmnt','--json','-T',str(root),'-o','FSTYPE,SOURCE'],text=True))
def rows(items):
    for item in items:
        yield item
        yield from rows(item.get('children',[]))
assert root.resolve()==root and any(item.get('fstype') in ('cifs','smb3') and item.get('source') in ('//10.10.10.130/public','//tnas.home.arpa/public') for item in rows(mount['filesystems'])), 'Expected NAS unavailable'
assert subprocess.run(['systemctl','is-active','--quiet','homelab-health-view.service']).returncode != 0, 'Stop the primary K3s relay through a reviewed rollback before starting legacy Docker'
destination=root/'dashboard'
assert destination.resolve().is_relative_to(root)
destination.mkdir(exist_ok=True)
with tarfile.open(fileobj=sys.stdin.buffer,mode='r|') as archive:
    for member in archive:
        relative=pathlib.PurePosixPath(member.name)
        assert member.isfile() and not relative.is_absolute() and '..' not in relative.parts
        path=destination.joinpath(*relative.parts)
        assert path.resolve().is_relative_to(destination)
        payload=archive.extractfile(member).read()
        path.parent.mkdir(parents=True,exist_ok=True)
        temporary=path.with_name(path.name+'.deploy-pending')
        temporary.write_bytes(payload)
        temporary.replace(path)
env=os.environ.copy()
env['PYTHONDONTWRITEBYTECODE']='1'
subprocess.run(['python3','-m','unittest','discover','-s','tests','-q'],cwd=destination,env=env,check=True)
subprocess.run(['docker','compose','-p','health-monitor','up','-d','--build'],cwd=destination,check=True)
for attempt in range(30):
    try:
        with urllib.request.urlopen('http://10.10.10.133:8074/healthz',timeout=3) as response:
            assert json.load(response)['status']=='ok'
        break
    except Exception:
        if attempt==29:raise
        time.sleep(1)
try:
    urllib.request.urlopen('http://10.10.10.133:8074/api/data',timeout=5)
    raise AssertionError('Unauthenticated data access was allowed')
except urllib.error.HTTPError as error:
    assert error.code==401
inspection=json.loads(subprocess.check_output(['docker','inspect','health-monitor-dashboard'],text=True))[0]
assert inspection['HostConfig']['ReadonlyRootfs']
assert inspection['HostConfig']['LogConfig']['Type']=='none'
assert inspection['HostConfig']['RestartPolicy']['Name']=='unless-stopped'
assert any(mount['Source']=='/mnt/nas/Health' and not mount['RW'] for mount in inspection['Mounts'])
receipt={'url':'http://agent.home.arpa:8074','nas_database_read_only':True,'restart_policy':'unless-stopped','persistent_data':'NAS only','authentication':'required','status':'running'}
(root/'review'/'dashboard-deployment.json').write_text(json.dumps(receipt,indent=2)+'\n')
print(json.dumps(receipt))
'''


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--legacy-docker-rollback',action='store_true',help='Restore the old Docker deployment only after a coordinated K3s relay rollback')
    arguments=parser.parse_args(argv)
    if not arguments.legacy_docker_rollback:
        parser.error('The primary dashboard is K3s-owned; this tool requires --legacy-docker-rollback and a reviewed relay rollback')
    project=Path(__file__).resolve().parents[1]
    paths=sorted((project/'healthdb').glob('*.py'))+sorted((project/'tests').glob('*.py'))
    paths += sorted((project/'devices'/'bangle2').glob('*.js'))+sorted((project/'devices'/'bangle2').glob('*.cjs'))
    paths += sorted((project/'tools').glob('*.py'))
    paths += [project/'healthdb'/'web'/name for name in ('index.html','style.css','app.js')]
    paths += [project/name for name in ('Dockerfile','compose.yaml','.dockerignore','README.md','DESIGN.md','AGENTS.md')]
    encoded=base64.b64encode(REMOTE.encode()).decode('ascii')
    command='python3 -c '+shlex.quote('import base64;exec(base64.b64decode('+repr(encoded)+'))')
    child=subprocess.Popen(['wsl','-d','Ubuntu-24.04','--','ssh','-T','-S','/tmp/codex-agent-%C','-o','BatchMode=yes','megan@agent.home.arpa',command],stdin=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=child.stdin,mode='w|') as archive:
            for path in paths:
                payload=path.read_bytes()
                member=tarfile.TarInfo(path.relative_to(project).as_posix())
                member.size=len(payload)
                archive.addfile(member,io.BytesIO(payload))
        child.stdin.close()
        status=child.wait()
    except BaseException:
        child.kill()
        child.wait()
        raise
    raise SystemExit(status)


if __name__=='__main__':
    main()
