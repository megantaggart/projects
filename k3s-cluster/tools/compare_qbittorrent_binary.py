"""Compare original executable bytes with the cached immutable image privately.

The image probe has no mounts, credentials or network and runs only sha256sum.
No application state or process environment is opened.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, '/usr/local/libexec/homelab-downloader')
from service_state import NASStore


def run(args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError('Executable comparison failed')
    return result.stdout.strip()


p = json.load(sys.stdin)
with NASStore(p['nas_root'], 'review/infrastructure/qbittorrent') as store:
    record = store.read_json('original-qbittorrent-binary-reference.json')
    reference = record['process']
    executable = reference['executable']
    assert re.fullmatch('/[A-Za-z0-9_./-]+', executable)
    pid = int(run(['docker', 'inspect', '--format', '{{.State.Pid}}', record['source_container_id']]))
    assert pid > 1
    namespace = os.stat('/proc/' + str(pid) + '/ns/pid').st_ino
    hashes = []
    for process in Path('/proc').iterdir():
        if not process.name.isdigit():
            continue
        try:
            if os.stat(process / 'ns/pid').st_ino != namespace or 'qbittorrent' not in (process / 'comm').read_text():
                continue
            assert os.readlink(process / 'exe') == executable
            with (process / 'exe').open('rb') as source:
                hashes.append(hashlib.file_digest(source, 'sha256').hexdigest())
        except (FileNotFoundError, ProcessLookupError):
            pass
    assert len(hashes) == 1
    output = run(['docker', 'run', '--rm', '--pull=never', '--network=none', '--read-only',
                  '--user', str(reference['uid']) + ':' + str(reference['gid']),
                  '--cap-drop=ALL', '--security-opt=no-new-privileges', '--memory=128m', '--memory-swap=128m',
                  '--pids-limit=32', '--entrypoint=/bin/sh', record['image'],
                  '-ec', 'sha256sum "$1"', 'binary-comparison', executable])
    image_hash = output.split()[0]
    assert re.fullmatch('[a-f0-9]{64}', image_hash)
    equal = image_hash == hashes[0]
    store.write_json('original-image-binary-comparison.json', {'same_binary': equal,
                     'original_sha256': hashes[0], 'image_sha256': image_hash,
                     'image': record['image'], 'no_credentials_state_or_network': True})
print(json.dumps({'same_binary': equal, 'no_credentials_state_or_network': True}))
