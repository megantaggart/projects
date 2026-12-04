"""Code-only system-unit plan for the explicitly reviewed stored-LTK policy.

This module never installs/enables a unit or changes a private profile. The
administrative transition must preserve the old unit/profile/source on NAS,
disable the old user reader, verify this candidate, and only then start it.
"""
try:
    from . import deploy_bangle_sync as deploy
except ImportError:
    import deploy_bangle_sync as deploy


SERVICE = 'health-monitor-bangle-stored-key.service'
UNIT_PATH = '/etc/systemd/system/' + SERVICE
LEGACY_USER_SERVICE = 'health-monitor-bangle.service'
HEADER = '# Managed by health-monitor bangle_stored_service.py\n'
SERVICE_APP = deploy.GUARD + deploy.NAS_CODE_GUARD + r'''
import runpy,sys
directory=require_network_code(os.environ['PYTHONPATH'])
sys.path.insert(0,str(directory))
sys.argv=['healthdb.bangle_sync','--stored-key-proof']
runpy.run_module('healthdb.bangle_sync',run_name='__main__')
'''


def render_service(interpreter,gateway,directory,data_root,runtime_directory='/run/user/1000'):
    from pathlib import PurePosixPath
    import re
    root=PurePosixPath(data_root);code=PurePosixPath(directory)
    if (not root.is_absolute() or root==PurePosixPath('/') or '..' in root.parts or not code.is_relative_to(root)
            or any(value in str(root)+str(code) for value in ('\0','\n','\r'))
            or not re.fullmatch(r'/run/user/[1-9][0-9]{0,6}',runtime_directory)):
        raise ValueError('Verified NAS root and private runtime directory are required')
    namespace={}
    exec(deploy.FUNCTIONS+deploy.REMOTE_FUNCTIONS,namespace)
    text=namespace['render_service'](interpreter,gateway,directory,SERVICE_APP)
    text=text.replace('# Managed by health-monitor deploy_bangle_sync.py\n',HEADER,1)
    text=text.replace('[Service]\n','[Service]\nUser=megan\nGroup=megan\n'
        'AmbientCapabilities=CAP_NET_RAW\nCapabilityBoundingSet=CAP_NET_RAW\n'
        'PrivateTmp=no\nInaccessiblePaths=/tmp /var/tmp\nProtectSystem=strict\nProtectHome=read-only\n'
        'ProtectKernelTunables=yes\nProtectKernelModules=yes\nProtectControlGroups=yes\n'
        'RestrictSUIDSGID=yes\nLockPersonality=yes\n',1)
    text=text.replace('WantedBy=default.target','WantedBy=multi-user.target')
    quote=namespace['systemd_quote']
    text=text.replace('User=megan\n','User=megan\nReadWritePaths='+quote(str(root))+' '+quote(runtime_directory)+'\nReadOnlyPaths='+quote(str(code))+'\n',1)
    return text


def verify_service(properties,directory,gateway):
    namespace={}
    exec(deploy.FUNCTIONS+deploy.REMOTE_FUNCTIONS,namespace)
    # Reuse the baseline runtime/environment/resource checks, supplying this
    # explicit system-unit path rather than silently accepting a user unit.
    expected=namespace['SERVICE'];namespace['SERVICE']=SERVICE
    try:
        copied=dict(properties)
        if copied.get('FragmentPath')!=UNIT_PATH:
            raise ValueError('Stored-key reader is not the reviewed system unit')
        for key,value in {'User':'megan','Group':'megan','AmbientCapabilities':'cap_net_raw','CapabilityBoundingSet':'cap_net_raw'}.items():
            if copied.get(key)!=value:
                raise ValueError('Stored-key reader privilege boundary differs')
        # The legacy verifier assumes a user-unit fragment. All its other
        # environment, resource and output checks remain applicable.
        copied['FragmentPath']=str(namespace['pathlib'].Path.home()/'.config/systemd/user'/SERVICE)
        namespace['verify_service'](copied,directory,gateway)
    finally:
        namespace['SERVICE']=expected


def verify_dropped_process_status(text,uid):
    fields=dict(line.split(':',1) for line in text.splitlines() if ':' in line)
    if fields.get('Uid','').split()!=[str(uid)]*4 or fields.get('NoNewPrivs','').strip()!='1':
        raise ValueError('Stored-key reader is not the protected ordinary account')
    if any(int(fields.get(name,'-1').strip(),16)!=0 for name in ('CapEff','CapPrm','CapInh','CapAmb')):
        raise ValueError('Stored-key reader retained startup capabilities')
    return True
