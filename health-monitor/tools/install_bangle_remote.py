"""Prepare or explicitly run the NAS-only watch installer on the active Pi.

Default stages code and an install plan without radio access. --pair/--install
require the physical and security confirmations described in bangle2-install.md.
No address, passkey, health payload or clock value is supplied on this CLI.
"""
import argparse
import json
from pathlib import Path
import subprocess

try:
    from .bangle_remote import (DEFAULT_HOST, INSTALL_TRANSPORT_TIMEOUT_SECONDS,
                                INSTALL_WORKER_TIMEOUT_SECONDS, run_remote, valid_host)
except ImportError:
    from bangle_remote import (DEFAULT_HOST, INSTALL_TRANSPORT_TIMEOUT_SECONDS,
                              INSTALL_WORKER_TIMEOUT_SECONDS, run_remote, valid_host)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host',type=valid_host,default=DEFAULT_HOST)
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument('--plan',action='store_true',help='Stage a NAS install plan without radio access (default)')
    modes.add_argument('--pair',action='store_true')
    modes.add_argument('--audit',action='store_true',help='Read authenticated app metadata and Health settings only')
    modes.add_argument('--install',action='store_true')
    parser.add_argument('--profile-variant',action='store_true',help='Use explicitly approved NAS profile buffering and clock settings')
    args=parser.parse_args(argv)
    if args.profile_variant and (args.pair or args.audit):
        parser.error('--profile-variant applies only to plan or install')
    project=Path(__file__).resolve().parents[1]
    names=['healthdb/'+name+'.py' for name in ['__init__','storage','gateway_paths','bluetooth_adapter','bangle','bangle_transport','bangle_capture','bangle_agent']]
    names+=['tools/install_bangle.py','devices/bangle2/healthmon.boot.js']
    files={name:(project/name).read_text(encoding='utf-8-sig') for name in names}
    mode='pair' if args.pair else 'audit' if args.audit else 'install' if args.install else 'plan'
    try:
        payload={'files':files,'mode':mode}
        if mode == 'install':
            payload['timeout'] = INSTALL_WORKER_TIMEOUT_SECONDS
        if args.profile_variant:
            payload['profile_variant']=True
        return run_remote(payload,'install',args.host,INSTALL_TRANSPORT_TIMEOUT_SECONDS if mode == 'install' else 270)
    except Exception:
        print(json.dumps({'status':'install_check_failed','details_saved_on_nas':False}));return 1


if __name__=='__main__':raise SystemExit(main())
