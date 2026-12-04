"""Prepare public WSL tooling only; never enumerate, attach or open USB devices.

Default checks the isolated public environment. --prepare may create it/install
the pinned public tools. This helper has no device/read/flash command options.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import uuid

try:
    from .bangle_remote import GUARD
except ImportError:
    from bangle_remote import GUARD

SUMMARY = {'tooling_ready', 'core_swap_guarded', 'public_dependencies_failed', 'hardware_touched'}
FAILURE = {'tooling_ready': False, 'core_swap_guarded': False,
           'public_dependencies_failed': False, 'hardware_touched': False}

WORKER = GUARD + r'''
import importlib.metadata,inspect,json,subprocess,sys
request=json.load(sys.stdin)
assert set(request)=={'prepare'} and type(request['prepare']) is bool
directory=pathlib.Path.home()/'.venvs'/'mr60bha2-flash-tools'
summary={'tooling_ready':False,'core_swap_guarded':True,'public_dependencies_failed':False,'hardware_touched':False}
try:
    if request['prepare']:
        directory.parent.mkdir(parents=True,mode=0o700,exist_ok=True)
        if directory.parent.resolve()!=directory.parent or directory.parent.stat().st_uid!=os.geteuid():
            raise ValueError('Public environment parent requires review')
        environment=dict(os.environ,PIP_CONFIG_FILE='/dev/null',PIP_NO_CACHE_DIR='1',PIP_EXTRA_INDEX_URL='',
                         PYTHONDONTWRITEBYTECODE='1',PYTHONNOUSERSITE='1')
        for key in ('PYTHONPATH','PIP_TARGET','PIP_PREFIX','PIP_ROOT','PIP_DRY_RUN'):
            environment.pop(key,None)
        if not directory.exists():
            result=subprocess.run(['/usr/bin/python3','-m','venv',str(directory)],env=environment,
                                  capture_output=True,timeout=45)
            if result.returncode:raise RuntimeError('Public venv preparation failed')
        if directory.resolve()!=directory or directory.stat().st_uid!=os.geteuid():
            raise ValueError('Public environment path requires review')
        result=subprocess.run([str(directory/'bin/python'),'-m','pip','install','--disable-pip-version-check',
            '--no-cache-dir','--index-url','https://pypi.org/simple','esptool==5.7.0','asyncssh==2.24.2'],
            env=environment,capture_output=True,timeout=240)
        if result.returncode:raise RuntimeError('Pinned public dependency installation failed')
    probe="""
import importlib.metadata,inspect,json
import asyncssh
from esptool import cmds
from esptool.logger import TemplateLogger
assert importlib.metadata.version('esptool')=='5.7.0'
assert importlib.metadata.version('asyncssh')=='2.24.2'
assert inspect.signature(cmds.read_flash).parameters['output'].default is None
assert 'no_progress' in inspect.signature(cmds.read_flash).parameters
assert 'connect_mode' in inspect.signature(cmds.detect_chip).parameters
assert callable(asyncssh.connect) and callable(TemplateLogger)
print('{"public_interfaces_ready":true}')
"""
    result=subprocess.run([str(directory/'bin/python'),'-B','-I','-c',probe],capture_output=True,timeout=20)
    summary['tooling_ready']=result.returncode==0 and json.loads(result.stdout)=={'public_interfaces_ready':True}
except BaseException:
    summary['public_dependencies_failed']=True
print(json.dumps(summary))
raise SystemExit(0 if summary['tooling_ready'] else 1)
'''


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare',action='store_true')
    args=parser.parse_args(argv)
    if os.name!='nt':
        print(json.dumps(FAILURE));return 1
    try:
        command=['wsl','-d','Ubuntu-24.04','--','systemd-run','--user','--quiet','--wait','--pipe','--collect',
                 '--unit=health-public-flash-tools-'+uuid.uuid4().hex,'--property=MemorySwapMax=0',
                 '--property=MemoryMax=512M','--property=LimitCORE=0','--property=NoNewPrivileges=yes',
                 '--property=RuntimeMaxSec=330','/usr/bin/python3','-B','-I','-c',WORKER]
        result=subprocess.run(command,input=json.dumps({'prepare':args.prepare}).encode(),capture_output=True,timeout=345)
        summary=json.loads(result.stdout)
        if (set(summary)!=SUMMARY or any(type(value) is not bool for value in summary.values())
                or summary['hardware_touched'] is not False):
            raise ValueError('Unexpected public preparation result')
        print(json.dumps(summary))
        return 1 if result.returncode or not summary['tooling_ready'] else 0
    except BaseException:
        print(json.dumps(FAILURE));return 1


if __name__=='__main__':raise SystemExit(main())
