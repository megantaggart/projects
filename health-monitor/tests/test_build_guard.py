"""Synthetic compiler core-policy validation; real confinement is Linux-probed."""
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from healthdb import build_guard


class DescendantCoreTests(unittest.TestCase):
    def test_exec_safe_policy_requires_both_zero_hard_limit_and_accepted_handler(self):
        for pattern in ('core', '/tmp/core.%e.%p'):
            self.assertEqual(build_guard.core_policy_mode(pattern, (0, 0)), 'ordinary_file_zero_limit')
        self.assertEqual(build_guard.core_policy_mode('|/bin/false', (0, 0)), 'discarding_pipe')
        for pattern, limits in (('|/usr/bin/other-handler', (0, 0)), ('core', (0, -1)),
                                ('core', (1, 1)), ('', (0, 0)), ('core\n', (0, 0)),
                                ('x' * 129, (0, 0))):
            with self.subTest(pattern=pattern, limits=limits), self.assertRaises(RuntimeError):
                build_guard.core_policy_mode(pattern, limits)


@unittest.skipUnless(sys.platform.startswith('linux') and hasattr(os, 'geteuid') and os.geteuid() != 0,
                     'An ordinary Linux process is required for Landlock verification')
class WriteConfinementTests(unittest.TestCase):
    def test_public_tool_writes_become_read_only_under_private_compile_restriction(self):
        worker = r'''
import json,pathlib,sys
n={'__name__':'synthetic_guard'};exec(sys.stdin.read(),n)
inside,tools=map(pathlib.Path,sys.argv[1:])
try:n['confine_build_writes'](inside,public_tools_directory=tools)
except RuntimeError as e:
    if str(e)=='Required Landlock ABI is unavailable':raise SystemExit(77)
    raise
(tools/'public-package').write_text('public synthetic source')
try:n['confine_build_writes'](inside,block_tcp=True,public_tools_directory=tools)
except ValueError:rejected=True
else:rejected=False
try:n['confine_build_writes'](inside,block_tcp=True)
except RuntimeError as e:
    if str(e)=='Required Landlock ABI is unavailable':raise SystemExit(77)
    raise
try:(tools/'public-package').write_text('modified')
except PermissionError:readonly=True
else:readonly=False
(inside/'build-output').write_text('synthetic')
print(json.dumps({'private_extra_tree_rejected':rejected,'public_tools_now_readonly':readonly,
 'build_tree_still_writable':(inside/'build-output').read_text()=='synthetic'}))
'''
        with tempfile.TemporaryDirectory(prefix='synthetic-public-tool-boundary-') as temporary:
            root = Path(temporary).resolve()
            inside, tools = root / 'build', root / 'public-tools'
            inside.mkdir(); tools.mkdir()
            result = subprocess.run([sys.executable, '-B', '-I', '-c', worker, str(inside), str(tools)],
                                    input=Path(build_guard.__file__).read_text(), capture_output=True,
                                    text=True, timeout=15)
            if result.returncode == 77: self.skipTest('Required Landlock ABI unavailable')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(all(json.loads(result.stdout).values()))
            self.assertEqual((tools / 'public-package').read_text(), 'public synthetic source')

    def test_create_truncate_symlink_and_exec_inheritance_cannot_escape_allowed_tree(self):
        worker = r'''
import errno,json,os,pathlib,socket,subprocess,sys
n={'__name__':'synthetic_guard'};exec(sys.stdin.read(),n)
inside,outside=map(pathlib.Path,sys.argv[1:])
try:n['confine_build_writes'](inside,block_tcp=True)
except RuntimeError as e:
    if str(e)=='Required Landlock ABI is unavailable':print('UNAVAILABLE');raise SystemExit(77)
    raise
def denied(function):
    try:function()
    except PermissionError:return True
    return False
(inside/'allowed').write_text('synthetic')
created=denied(lambda:(outside.parent/'new-escape').write_text('synthetic'))
truncated=denied(lambda:outside.write_text('synthetic'))
(inside/'redirect').symlink_to(outside)
redirected=denied(lambda:(inside/'redirect').write_text('synthetic'))
child="""import pathlib,sys
try:pathlib.Path(sys.argv[1]).write_text('synthetic')
except PermissionError:raise SystemExit(0)
raise SystemExit(1)
"""
inherited=subprocess.run([sys.executable,'-B','-I','-c',child,str(outside)],check=False).returncode==0
s=socket.socket()
try:s.connect(('127.0.0.1',9));network=False
except OSError as e:network=e.errno in (errno.EACCES,errno.EPERM)
finally:s.close()
print(json.dumps({'inside_write':(inside/'allowed').read_text()=='synthetic','create_denied':created,
 'truncate_denied':truncated,'symlink_escape_denied':redirected,'exec_inherits_denial':inherited,'tcp_denied':network}))
'''
        with tempfile.TemporaryDirectory(prefix='synthetic-build-boundary-') as temporary:
            root = Path(temporary).resolve()
            inside = root / 'allowed'; inside.mkdir()
            outside = root / 'outside'; outside.write_text('public-synthetic-original')
            result = subprocess.run([sys.executable, '-B', '-I', '-c', worker, str(inside), str(outside)],
                                    input=Path(build_guard.__file__).read_text(), capture_output=True,
                                    text=True, timeout=15)
            if result.returncode == 77: self.skipTest('Required Landlock ABI unavailable')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(all(json.loads(result.stdout).values()))
            self.assertEqual(outside.read_text(), 'public-synthetic-original')
            self.assertFalse((root / 'new-escape').exists())


if __name__ == '__main__': unittest.main()
