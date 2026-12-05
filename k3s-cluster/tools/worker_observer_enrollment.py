"""Enroll an accepted worker in an observer's exact roster without other edits.

Run in a protected root maintenance context. Original/private configuration is
saved through a pinned NAS descriptor before changing the one roster field.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import uuid


def enroll(configuration, worker):
    if not re.fullmatch(r'k3s-(?:worker|gpu)-[0-9]{2}', worker):
        raise ValueError('Expected a planned worker name')
    result = copy.deepcopy(configuration)
    nodes, voters = result.get('expected_nodes'), result.get('expected_voters')
    if (not isinstance(nodes, list) or not isinstance(voters, list)
            or len(set(nodes)) != len(nodes) or len(voters) != 3
            or not set(voters) <= set(nodes) or worker in voters):
        raise ValueError('Existing observer membership needs review')
    if worker not in nodes:
        nodes.append(worker)
    return result


def main():
    assert os.geteuid() == 0
    settings = json.load(sys.stdin)
    host = socket.gethostname().split('.')[0]
    assert host in ('k3s-cp-01', 'k3s-cp-02')
    path = Path('/etc/homelab-monitoring/availability.json')
    assert not path.is_symlink()
    before = path.read_bytes()
    original = json.loads(before)
    updated = enroll(original, settings['worker'])
    validation = {'__name__': 'observer_configuration_validation'}
    exec(compile(Path('/usr/local/libexec/homelab-availability-probe.py').read_text(),
                 'availability_probe.py', 'exec'), validation)
    validation['validate'](updated)
    helper = {'__name__': 'pinned_nas_backup'}
    exec(settings['nas_helper'], helper)
    backup_root = settings.get('backup_root', '/mnt/nas/Health/health-monitor')
    backup_parts = settings.get('backup_parts', ['review', 'infrastructure', 'vpn', settings['worker']])
    assert Path(backup_root).is_absolute() and '..' not in Path(backup_root).parts
    assert all(isinstance(part, str) and part not in ('', '.', '..')
               and '/' not in part and '\\' not in part for part in backup_parts)
    fd = helper['open_destination'](backup_root, backup_parts)
    run_id = host + '-' + uuid.uuid4().hex
    helper['atomic_write'](fd, 'observer-before-' + run_id + '.json', [before])

    def run(arguments, check=True):
        return subprocess.run(arguments, capture_output=True, text=True, check=check, timeout=50)

    timer, job = 'homelab-availability-probe.timer', 'homelab-availability-probe.service'
    active = run(['systemctl', 'is-active', '--quiet', timer], check=False).returncode == 0
    exporter = 'homelab-status-exporter.service'
    pid = run(['systemctl', 'show', exporter, '-p', 'MainPID', '--value']).stdout.strip()
    assert pid != '0'
    run(['systemctl', 'stop', timer])
    try:
        deadline = time.monotonic() + 50
        while run(['systemctl', 'show', job, '-p', 'ActiveState', '--value']).stdout.strip() in {
                'active', 'activating', 'deactivating'}:
            if time.monotonic() >= deadline:
                raise RuntimeError('Previous observer job did not finish')
            time.sleep(.25)
        assert hashlib.sha256(path.read_bytes()).digest() == hashlib.sha256(before).digest()
        temporary = path.with_name('.worker-enrollment-' + uuid.uuid4().hex)
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, 'w') as output:
            json.dump(updated, output, indent=2)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        run(['systemctl', 'start', job])
        assert run(['systemctl', 'show', exporter, '-p', 'MainPID', '--value']).stdout.strip() == pid
        helper['atomic_write'](fd, 'observer-after-' + run_id + '.json', [path.read_bytes()])
    finally:
        if active:
            run(['systemctl', 'start', timer])
        os.close(fd)
    print(json.dumps({'observer_enrolled': True, 'expected_nodes': len(updated['expected_nodes']),
                      'voters_unchanged': updated['expected_voters'] == original['expected_voters'],
                      'other_fields_preserved': {k: v for k, v in updated.items() if k != 'expected_nodes'}
                      == {k: v for k, v in original.items() if k != 'expected_nodes'},
                      'exporter_not_restarted': True, 'private_backup_on_nas': True}))


if __name__ == '__main__':
    main()
