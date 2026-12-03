"""Convert one NAS collector status into a payload-free operational receipt.

Read ONLY devices/withings-collector-status.json. Never read databases, captures,
discovery logs or device keys. No raw status, error message or measurement is
printed or written locally. NAS access failure yields an immediately stale
boolean receipt; there is no health-data fallback.
"""

import argparse
from datetime import datetime
import importlib.util
import json
import math
import os
from pathlib import Path
import stat
import time


def require_network_fd(fd):
    mount_id = next(line.split()[1] for line in Path('/proc/self/fdinfo/' + str(fd)).read_text().splitlines()
                    if line.startswith('mnt_id:'))
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        if line.split()[0] == mount_id:
            if line.partition(' - ')[2].split()[0] in {'cifs', 'smb3', 'nfs', 'nfs4'}:
                return
            break
    raise ValueError('Operational status must come from the mounted NAS')


def read_status(path, guard=require_network_fd):
    path = Path(path)
    if (not path.is_absolute() or '..' in path.parts
            or path.name != 'withings-collector-status.json' or path.parent.name != 'devices'):
        raise ValueError('Only the specific collector operational status is allowed')
    directory = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        # Refuse symlink components, including the final status file.
        for component in path.parts[1:-1]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            guard(fd)
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_size > 65536:
                raise ValueError('Operational status is not a bounded regular file')
            raw = os.read(fd, 65537)
            after = os.fstat(fd)
            if len(raw) > 65536 or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError('Operational status changed while being read')
            guard(fd)
            return json.loads(raw)
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def unknown_receipt():
    # An ancient valid timestamp makes the exporter immediately stale/unknown.
    # Poll time must never masquerade as the collector's publication heartbeat.
    return {'timestamp': 1, 'healthy': False, 'source_fresh': False, 'needs_attention': False}


def normalise(document, now, max_age=90):
    if not isinstance(document, dict):
        return unknown_receipt()
    try:
        updated = datetime.fromisoformat(document['updated_at'].replace('Z', '+00:00'))
        if updated.tzinfo is None or updated.utcoffset() is None:
            return unknown_receipt()
        published = updated.timestamp()
        if not math.isfinite(published) or published <= 0:
            return unknown_receipt()
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        return unknown_receipt()
    fresh = -30 <= now - published <= max_age
    failures = document.get('consecutive_failures')
    failures_valid = type(failures) is int and failures >= 0
    backlog = document.get('backlog_pending')
    backlog_valid = type(backlog) is bool
    attention = (document.get('health') == 'needs_attention'
                 or document.get('status') == 'needs_attention'
                 or backlog is True or (failures_valid and failures > 0))
    healthy = (fresh and document.get('health') == 'ready' and not attention
               and backlog_valid and backlog is False and failures_valid and failures == 0)
    return {'timestamp': published, 'healthy': healthy, 'source_fresh': fresh, 'needs_attention': attention}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise PermissionError('Root-owned operational receipt required')
    settings = json.loads(Path(args.config).read_text())
    age = settings.get('max_age_seconds', 90)
    if type(age) is not int or not 30 <= age <= 300:
        raise ValueError('Invalid publication freshness window')
    receipt = unknown_receipt()
    try:
        receipt = normalise(read_status(settings['status_path']), time.time(), age)
    except (OSError, ValueError, TypeError):
        pass
    spec = importlib.util.spec_from_file_location('operational_publisher', '/usr/local/libexec/homelab-status-probe.py')
    publisher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(publisher)
    publisher.publish('/run/homelab-status', 'collector', receipt)


if __name__ == '__main__':
    main()
