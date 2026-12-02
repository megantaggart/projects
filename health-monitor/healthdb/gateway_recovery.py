"""Host-side bounded NAS/BlueZ recovery; no pairing and no local data fallback.

Install this generic module and storage/gateway_paths locally so recovery itself
does not depend on the unavailable NAS. The collector remains NAS-code based.
"""
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from .storage import data_root, require_nas_path
from .gateway_paths import bluetooth_directory, bluetooth_receipt, device_directory, gateway_name


def probe_mounts():
    root = data_root()
    state = require_nas_path(bluetooth_directory(root))
    mounted = Path('/mnt/healthbluetooth')
    buffer = (ctypes.c_long * 128)()
    libc = ctypes.CDLL(None, use_errno=True)
    assert libc.statfs(os.fsencode(mounted), ctypes.byref(buffer)) == 0
    assert buffer[0] & 0xffffffff in (0xff534d42, 0xfe534d42, 0x6969)
    # Match the two views by a flushed, unique sentinel rather than inode values
    # from separate CIFS mounts, which need not use the same st_dev.
    with tempfile.NamedTemporaryFile(prefix='.gateway-recovery-', dir=mounted) as output:
        output.write(b'NAS recovery preflight');output.flush();os.fsync(output.fileno())
        assert require_nas_path(state / Path(output.name).name).read_bytes() == b'NAS recovery preflight'


def bounded_probe():
    try:
        return subprocess.run([sys.executable, '-m', 'healthdb.gateway_recovery', '--probe'],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=8).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def service(*arguments, timeout=25):
    try:
        return subprocess.run(['systemctl', *arguments], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=timeout).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def refresh_receipt():
    root = data_root()
    result = subprocess.run(['systemctl', 'show', 'bluetooth', '--property=MainPID', '--value'],
                            capture_output=True, text=True, timeout=5)
    pid = int(result.stdout.strip() or '0')
    assert result.returncode == 0 and pid > 0
    live = Path('/proc') / str(pid) / 'root/var/lib/bluetooth'
    mounted = Path('/mnt/healthbluetooth')
    assert (live.stat().st_dev, live.stat().st_ino) == (mounted.stat().st_dev, mounted.stat().st_ino)
    path = require_nas_path(bluetooth_receipt(root))
    record = json.loads(path.read_text()) if path.exists() else {}
    record.update(status='nas_bluetooth_storage_active', gateway=gateway_name(), service_pid=pid,
                  bluez_directory=str(bluetooth_directory(root)), write_preflight_passed=True,
                  folder_only_mount=True, broader_nas_hidden=True,
                  recovery_verified_at=datetime.now(timezone.utc).isoformat())
    pending = require_nas_path(path.with_suffix('.pending'))
    with pending.open('w') as output:
        json.dump(record, output, indent=2);output.flush();os.fsync(output.fileno())
    pending.replace(require_nas_path(path))
    marker = require_nas_path(device_directory(root) / 'collector-enabled.json')
    return marker.exists() and json.loads(marker.read_text()).get('enabled') is True


def reconcile():
    if not gateway_name():
        raise ValueError('Host recovery requires an explicit gateway')
    if not bounded_probe():
        # Stop all possible NAS users before releasing their mounts. An unpaired
        # gateway has no collector unit; stopping the absent unit is harmless.
        if Path('/etc/systemd/system/health-monitor-withings.service').exists():
            if not service('stop', 'health-monitor-withings.service', timeout=20):
                return False
        if not service('stop', 'bluetooth', timeout=15):
            return False
        for mount in ('mnt-healthbluetooth.mount', 'mnt-nas-Health.mount'):
            if not service('stop', mount, timeout=15):
                return False
        for mount in ('mnt-nas-Health.mount', 'mnt-healthbluetooth.mount'):
            service('reset-failed', mount, timeout=5)
            if not service('start', mount, timeout=25):
                return False
        if not bounded_probe():
            return False
    if not service('start', 'bluetooth', timeout=25):
        return False
    if refresh_receipt():
        return service('start', 'health-monitor-withings.service', timeout=20)
    return True


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['--probe']:
            probe_mounts();ok = True
        else:
            ok = reconcile()
    except Exception:
        ok = False
    raise SystemExit(0 if ok else 1)
