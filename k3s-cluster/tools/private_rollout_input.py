"""Read one private rollout request without terminal echo or argv secrets.

Launch in a PTY, wait for the ready message, then send one JSON line on stdin.
With --loop, subsequent requests are accepted until a literal quit line. No
request fields are printed and nothing is saved locally.
"""
import io
import os
import sys
import termios

import rollout_host_vpn


def main():
    fd = sys.stdin.fileno()
    original = None
    if os.isatty(fd):
        original = termios.tcgetattr(fd)
        private = original.copy()
        private[3] &= ~termios.ECHO
        termios.tcsetattr(fd, termios.TCSANOW, private)
    source = sys.stdin
    try:
        while True:
            print('Ready for private rollout request', flush=True)
            line = source.readline(1_000_000)
            if not line or line.strip() == 'quit':
                break
            if not line.endswith('\n'):
                raise RuntimeError('Expected a complete private JSON line')
            sys.stdin = io.StringIO(line)
            try:
                rollout_host_vpn.main()
            finally:
                sys.stdin = source
            if '--loop' not in sys.argv[1:]:
                break
    finally:
        if original is not None:
            termios.tcsetattr(fd, termios.TCSANOW, original)


if __name__ == '__main__':
    main()
