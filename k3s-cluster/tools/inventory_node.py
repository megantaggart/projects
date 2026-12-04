"""Read-only inspected-node inventory; caller must archive stdout only on NAS."""
import ctypes
import datetime
import json
import os
from pathlib import Path
import socket
import subprocess


def root_disks(blockdevices):
    """Select only physical ancestors of the mounted root, deduplicating LVM."""
    selected = {}

    def visit(device, parents):
        parents = [*parents, device] if device.get('type') == 'disk' else parents
        if '/' in (device.get('mountpoints') or []):
            for disk in parents:
                selected[disk['path']] = disk
        for child in device.get('children', []):
            visit(child, parents)

    for device in blockdevices:
        visit(device, [])
    return list(selected.values())


def main():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    libc = ctypes.CDLL(None)
    assert libc.prctl(4, 0, 0, 0, 0) == 0 and libc.prctl(3, 0, 0, 0, 0) == 0
    relative = next(line.split(':', 2)[2] for line in Path('/proc/self/cgroup').read_text().splitlines()
                    if line.startswith('0::'))
    group = Path('/sys/fs/cgroup') / relative.lstrip('/')
    assert (group / 'memory.swap.max').read_text().strip() == '0'
    assert (group / 'memory.swap.current').read_text().strip() == '0'
    record = {'checked_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'hostname': socket.gethostname(), 'commands': {}}
    commands = {
        'cpu': ['lscpu', '-J'],
        'disks': ['lsblk', '--json', '-b', '-o', 'NAME,TYPE,SIZE,MODEL,SERIAL,TRAN,MOUNTPOINTS,RO'],
        'rootfs': ['findmnt', '--json', '-T', '/', '-o', 'SOURCE,TARGET,FSTYPE,OPTIONS'],
        'network': ['ip', '-j', 'addr'], 'routes': ['ip', '-j', 'route'],
        'routes6': ['ip', '-j', '-6', 'route'],
        'connections': ['nmcli', '-t', '-f', 'NAME,UUID,TYPE,DEVICE', 'connection', 'show'],
        'services': ['systemctl', 'list-units', '--state=running', '--type=service', '--no-pager', '--no-legend'],
        'default_target': ['systemctl', 'get-default'], 'swap': ['swapon', '--show', '--json'],
        'failed': ['systemctl', '--failed', '--no-pager', '--no-legend'],
        'packages': ['dpkg-query', '-W', '-f=${binary:Package}\n'],
    }
    for name, arguments in commands.items():
        try:
            result = subprocess.run(arguments, capture_output=True, text=True, timeout=15)
            record['commands'][name] = {'returncode': result.returncode,
                                         'stdout': result.stdout, 'stderr': result.stderr}
        except FileNotFoundError:
            record['commands'][name] = {'unavailable': True}
    for name, filename in {'release': '/etc/os-release', 'memory': '/proc/meminfo',
                           'cgroup_controllers': '/sys/fs/cgroup/cgroup.controllers',
                           'chrony_before': '/etc/chrony/chrony.conf'}.items():
        path = Path(filename)
        record[name] = path.read_text() if path.exists() else None
    record['avx2'] = ' avx2 ' in (' ' + Path('/proc/cpuinfo').read_text().replace('\n', ' ') + ' ')
    print(json.dumps(record))


if __name__ == '__main__':
    main()
