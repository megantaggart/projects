"""Disable host crash dumps before private compiler subprocesses can execute.

Run through the stdin-only administration transport. Preserve the former policy
on verified NAS storage; emit fixed booleans only. Does not restart workloads.
"""
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import resource
import subprocess
import uuid


def main():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    libc = ctypes.CDLL(None)
    if os.geteuid() != 0 or libc.prctl(4, 0, 0, 0, 0) or libc.prctl(3, 0, 0, 0, 0):
        raise RuntimeError('Protected administrator runtime required')
    root = Path('/mnt/nas/Health/health-monitor')
    if root.resolve(strict=True) != root:
        raise RuntimeError('Expected NAS directory is redirected')
    mounted = subprocess.run(['findmnt', '-n', '-T', str(root), '-o', 'FSTYPE'],
                             capture_output=True, text=True, check=True, timeout=10)
    filesystems = mounted.stdout.split()
    network = {'cifs', 'nfs', 'nfs4', 'smb3'}
    filesystem = ctypes.create_string_buffer(256)
    actual_network = (libc.statfs(os.fsencode(root), filesystem) == 0
                      and ctypes.c_long.from_buffer(filesystem).value & 0xFFFFFFFF
                      in {0xFF534D42, 0xFE534D42, 0x6969})
    if (not filesystems or not any(item in network for item in filesystems)
            or any(item not in network | {'autofs'} for item in filesystems)
            or not actual_network):
        raise RuntimeError('Network storage is required before policy changes')
    target = Path('/etc/sysctl.d/99-zz-homelab-private-core.conf')
    content = b'# Keep private runtime and compiler memory out of crash dumps.\nkernel.core_pattern=|/bin/false\n'
    if target.is_symlink() or target.exists() and target.read_bytes() != content:
        raise RuntimeError('Existing administrator policy needs review')
    evidence = root / 'review/infrastructure/private-core-policy' / uuid.uuid4().hex
    evidence.mkdir(parents=True, exist_ok=False)

    def save(name, value):
        encoded = json.dumps(value, allow_nan=False, indent=2).encode()
        path = evidence / name
        with path.open('xb') as output:
            output.write(encoded)
            output.flush()
            os.fsync(output.fileno())
        if path.read_bytes() != encoded:
            raise OSError('NAS policy receipt differs')

    kernel = Path('/proc/sys/kernel/core_pattern')
    save('before.json', {'at': datetime.now(timezone.utc).isoformat(),
                        'core_pattern': kernel.read_text().strip(),
                        'policy_preexisted': target.exists(),
                        'policy_path': str(target)})
    if not target.exists():
        with target.open('xb') as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        target.chmod(0o644)
    kernel.write_text('|/bin/false\n')
    verified = target.read_bytes() == content and kernel.read_text().strip() == '|/bin/false'
    save('after.json', {'core_output_disabled': verified, 'persistent_policy_verified': verified,
                       'services_restarted': False})
    if not verified:
        raise RuntimeError('Private core policy did not verify')
    print(json.dumps({'core_output_disabled': True, 'persistent_policy_verified': True,
                      'services_restarted': False}))


if __name__ == '__main__':
    main()
