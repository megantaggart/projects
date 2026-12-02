"""One-use memory-only input bridge to NAS over authorized WSL SSH.

No clinical payload is written locally or included in process arguments.
"""

import json
import secrets
import shlex
import socket
import subprocess

REMOTE = """
import hashlib,json,pathlib,sys,uuid,secrets,base64,urllib.request,urllib.error
sys.dont_write_bytecode=True
root=pathlib.Path('/mnt/nas/Health/health-monitor')
versions=sorted((root/'code').iterdir(),key=lambda p:p.stat().st_mtime,reverse=True)
sys.path.insert(0,str(next(p for p in versions if (p/'healthdb'/'store.py').is_file())))
from healthdb.storage import data_root,require_nas_path
from healthdb.store import connect,parse_json,import_parsed,backup,read_only
assert data_root()==root
raw=sys.stdin.buffer.read()
document=json.loads(raw)
if document.get('kind')=='dashboard_credentials':
    salt=secrets.token_bytes(24)
    credentials={'username':document['username'],'salt':salt.hex(),'iterations':300000,'password_hash':hashlib.pbkdf2_hmac('sha256',document['password'].encode(),salt,300000).hex()}
    path=require_nas_path(root/'dashboard-auth.json')
    temporary=path.with_name(path.name+'.pending')
    temporary.write_text(json.dumps(credentials))
    temporary.replace(path)
    print(json.dumps({'status':'dashboard_credentials_configured_on_nas'}))
    raise SystemExit(0)
if document.get('kind')=='dashboard_check':
    token=base64.b64encode((document['username']+':'+document['password']).encode()).decode()
    request=urllib.request.Request('http://10.10.10.133:8074/api/data',headers={'Authorization':'Basic '+token})
    with urllib.request.urlopen(request,timeout=10) as response:
        data=json.load(response)
        assert len({item['id'] for item in data['records']})==len(data['records'])
        print(json.dumps({'status':'authenticated_dashboard_verified','observations':len(data['records']),'laboratory':data['summary']['laboratory'],'devices':len(data['devices']),'cache_control':response.headers['Cache-Control']}))
    raise SystemExit(0)
parsed=parse_json(raw)
assert parsed['observations'] and all(item['source_kind']=='laboratory' for item in parsed['observations'])
digest=hashlib.sha256(raw).hexdigest()
source=require_nas_path(root/'inputs'/'lab'/('mycare-'+digest+'.json'))
source.parent.mkdir(parents=True,exist_ok=True)
if source.exists():
    assert source.read_bytes()==raw
else:
    with source.open('xb') as handle:handle.write(raw)
connection=connect(root/'health.sqlite3')
try:
    receipt=import_parsed(connection,source,raw,'laboratory/MyCare','browser-transcription-v1',parsed)
    assert connection.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
    assert not connection.execute('PRAGMA foreign_key_check').fetchall()
    receipt['batch_observations']=len(parsed['observations'])
    receipt['laboratory_observations']=connection.execute("SELECT count(*) FROM observations WHERE source_kind='laboratory'").fetchone()[0]
finally:connection.close()
destination=root/'backups'/('lab-batch-'+uuid.uuid4().hex+'.sqlite3')
backup(root/'health.sqlite3',destination)
receipt['backup_verified']=True
(root/'review'/('lab-import-'+digest+'.json')).write_text(json.dumps(receipt,indent=2)+'\\n')
print(json.dumps(receipt))
"""


def main():
    token = secrets.token_hex(24)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(180)
        print(json.dumps({"port": listener.getsockname()[1], "token": token}), flush=True)
        with listener.accept()[0] as client:
            client.settimeout(30)
            with client.makefile("rb") as stream:
                supplied = stream.readline(256).decode().strip()
                if not secrets.compare_digest(supplied, token):
                    raise ValueError("Input authentication failed")
                payload = stream.read(5_000_001)
                if len(payload) > 5_000_000:
                    raise ValueError("Batch too large")
    command = "python3 -c " + shlex.quote(REMOTE)
    result = subprocess.run(["wsl", "-d", "Ubuntu-24.04", "--", "ssh", "-T", "-S", "/tmp/codex-agent-%C", "-o", "BatchMode=yes", "megan@agent.home.arpa", command], input=payload)
    raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
