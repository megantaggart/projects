"""Run a reviewed local administration program using private PTY JSON stdin.

The program must emit only sanitised JSON. Full SSH results are kept on NAS.
No password is put in argv, terminal echo, source files or local records.
"""
import json
import os
from pathlib import Path
import sys
import termios

import rollout_host_vpn
import ssh_admin


def read_request():
    fd = sys.stdin.fileno()
    original = None
    if os.isatty(fd):
        original = termios.tcgetattr(fd)
        private = original.copy()
        private[3] &= ~termios.ECHO
        termios.tcsetattr(fd, termios.TCSANOW, private)
    try:
        print('Ready for private administration request', flush=True)
        return json.loads(sys.stdin.readline(1_000_000))
    finally:
        if original is not None:
            termios.tcsetattr(fd, termios.TCSANOW, original)


def main():
    if len(sys.argv) != 2:
        raise SystemExit('Expected a reviewed tools program filename')
    path = (Path(__file__).parent / sys.argv[1]).resolve()
    if path.parent != Path(__file__).resolve().parent or path.suffix != '.py':
        raise ValueError('Program must be a local tools Python source')
    request = read_request()
    result = ssh_admin.run(request['host'], path.read_text(), request.get('payload'),
                            password=request.get('ssh_password'),
                            timeout=request.get('timeout', 120))
    rollout_host_vpn.archive(request['host'], path.stem.replace('_', '-'), result)
    if result['returncode']:
        raise RuntimeError('Administration program failed; NAS receipt retained')
    print(json.dumps(json.loads(result['stdout'])), flush=True)


if __name__ == '__main__':
    main()
