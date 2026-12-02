"""Stream a user-supplied source straight to NAS without a local working copy.

The source is read-only. Payload bytes use SSH stdin, never command arguments or
console output. This preserves evidence; it does not import observations.
"""

import base64
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys


REMOTE = r'''
import base64, hashlib, json, pathlib, subprocess, sys
config = json.loads(base64.b64decode(sys.argv[1]))
root = pathlib.Path('/mnt/nas/Health')
mounted = json.loads(subprocess.check_output(['findmnt','--json','-T',str(root),'-o','SOURCE,FSTYPE'],text=True))
def rows(items):
    for item in items:
        yield item
        yield from rows(item.get('children',[]))
assert root.resolve() == root and any(row.get('fstype') in ('cifs','smb3') and row.get('source') in ('//10.10.10.130/public','//tnas.home.arpa/public') for row in rows(mounted['filesystems'])), 'Expected NAS unavailable'
payload = sys.stdin.buffer.read()
assert hashlib.sha256(payload).hexdigest() == config['sha256']
directory = root / 'health-monitor' / 'inputs' / 'history' / 'workbooks' / config['sha256']
assert directory.resolve().is_relative_to(root / 'health-monitor')
directory.mkdir(parents=True, exist_ok=True)
name = pathlib.PurePath(config['name']).name
assert name == config['name'] and '/' not in name and '\\' not in name
destination = directory / name
if destination.exists():
    assert destination.read_bytes() == payload
else:
    with destination.open('xb') as output:
        output.write(payload)
assert hashlib.sha256(destination.read_bytes()).hexdigest() == config['sha256']
metadata = directory / 'source.json'
if not metadata.exists():
    metadata.write_text(json.dumps(config, indent=2)+'\n',encoding='utf-8')
print(json.dumps({'status':'preserved_on_nas','source_name':name,'bytes':len(payload),'sha256':config['sha256']}))
'''


def main():
    if len(sys.argv) < 2:
        raise SystemExit("Supply a source path")
    for argument in sys.argv[1:]:
        source = Path(argument)
        payload = source.read_bytes()
        metadata = {"name": source.name, "original_path": str(source),
                    "sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload),
                    "source_mtime": source.stat().st_mtime, "status": "preserved_not_imported"}
        encoded = base64.b64encode(json.dumps(metadata).encode()).decode("ascii")
        program = "import base64;exec(base64.b64decode(" + repr(base64.b64encode(REMOTE.encode()).decode("ascii")) + "))"
        command = "python3 -c " + shlex.quote(program) + " " + encoded
        child = subprocess.run(["wsl", "-d", "Ubuntu-24.04", "--", "ssh", "-T", "-S", "/tmp/codex-agent-%C",
                                "-o", "BatchMode=yes", "megan@agent.home.arpa", command], input=payload)
        if child.returncode:
            raise SystemExit(child.returncode)


if __name__ == "__main__":
    main()
