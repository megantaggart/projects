"""Save the exact original nonroot process invocation privately on NAS.

No application state, credential file or process environment is opened. HOME is
the already inspected configured value, explicitly distinguished from runtime.
"""
import ctypes
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys

resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
assert ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) == 0
sys.dont_write_bytecode = True
sys.path.insert(0, '/usr/local/libexec/homelab-downloader')
from service_state import NASStore


def command(args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise RuntimeError('Original process invocation inspection failed')
    return result.stdout.strip()


p = json.load(sys.stdin)
with NASStore(p['nas_root'], 'review/infrastructure/qbittorrent') as store:
    plan = store.read_json('migration-plan.json')
    source = next(item for item in plan['source_containers'] if item['role'] == 'qbittorrent')
    definition = next(item for item in plan['settings']['containers'] if item['role'] == 'qbittorrent')
    pid = int(command(['docker', 'inspect', '--format', '{{.State.Pid}}', source['id']]))
    assert pid > 1
    namespace = os.stat('/proc/' + str(pid) + '/ns/pid').st_ino
    found = []
    for process in Path('/proc').iterdir():
        if not process.name.isdigit():
            continue
        try:
            if os.stat(process / 'ns/pid').st_ino != namespace or 'qbittorrent' not in (process / 'comm').read_text():
                continue
            arguments = (process / 'cmdline').read_bytes().split(b'\0')
            if arguments and arguments[-1] == b'':
                arguments.pop()  # Drop the terminator, preserving empty arguments.
            argv = [value.decode() for value in arguments]
            assert argv and all(not re.search(r'(?i)password|token|secret|authorization|cookie|credential|://', value) for value in argv)
            executable = os.readlink(process / 'exe')
            assert executable.startswith('/') and 'qbittorrent' in Path(executable).name
            fields = dict(line.split(':', 1) for line in (process / 'status').read_text().splitlines() if ':' in line)
            uid = int(fields['Uid'].split()[1]); gid = int(fields['Gid'].split()[1])
            assert uid == definition['uid'] > 0 and gid == definition['gid'] > 0
            mask = fields['Umask'].strip()
            assert re.fullmatch('[0-7]{4}', mask)
            found.append({'executable': executable, 'argv': argv, 'uid': uid, 'gid': gid, 'umask': mask,
                          'configured_home': definition.get('environment', {}).get('HOME'),
                          'runtime_home_verified': False, 'process_environment_opened': False})
        except (FileNotFoundError, ProcessLookupError):
            pass
    assert len(found) == 1
    store.write_json('original-qbittorrent-binary-reference.json', {'process': found[0], 'image': definition['image'],
                     'source_container_id': source['id'], 'credentials_or_app_state_read': False})
print(json.dumps({'binary_reference_saved': True, 'one_matching_nonroot_process': True,
                  'secret_or_url_arguments_rejected': True, 'umask_observed': True,
                  'home_is_configured_value_only': True, 'credentials_or_app_state_read': False}))
