"""Private stdin-only SSH administration transport; never logs remote output.

Callers must retain sensitive results on guarded NAS storage. Passwords and
payloads travel on stdin, not command arguments or files. This helper does not
grant additional authorisation to the programs its caller supplies.
"""

import json
import os
import re
import shlex
import subprocess


WRAPPER = r'''
import json, subprocess, sys
request = json.load(sys.stdin)
password = request.pop('password', None)
probe = subprocess.run(['sudo', '-n', 'true'], capture_output=True)
if probe.returncode:
    if password is None:
        raise SystemExit(71)
    auth = subprocess.run(['sudo', '-S', '-p', '', '-v'],
                          input=password + '\n', capture_output=True, text=True)
    if auth.returncode:
        raise SystemExit(72)
password = None
result = subprocess.run(['sudo', '-n', 'python3', '-c', request['program']],
                        input=json.dumps(request['payload']), text=True,
                        capture_output=True, timeout=request['timeout'])
sys.stdout.write(json.dumps({'returncode': result.returncode,
                            'stdout': result.stdout, 'stderr': result.stderr}))
'''


def run(host, program, payload=None, *, password=None, timeout=120):
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]*', host):
        raise ValueError('Invalid SSH host')
    command = ['ssh', '-4', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
               '-o', 'ControlMaster=no', '-o', 'ControlPath=none',
               '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=2',
               'megan@' + host, 'python3 -c ' + shlex.quote(WRAPPER)]
    if os.name == 'nt':
        command = ['wsl', '-d', 'Ubuntu-24.04', '--', *command]
    request = {'program': program, 'payload': payload or {},
               'password': password, 'timeout': timeout}
    result = subprocess.run(command, input=json.dumps(request), text=True,
                            capture_output=True, timeout=timeout + 25)
    if result.returncode:
        # Error text can contain remote private material. Never interpolate it.
        raise RuntimeError('SSH administration transport failed: ' + str(result.returncode))
    return json.loads(result.stdout)
