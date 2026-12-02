"""Mount only the NAS health Bluetooth folder for the collector's BlueZ service.

Reuses an existing NAS credential file without reading/copying its values. The
dedicated CIFS mount is owned by the existing root Bluetooth service. Its namespace
hides the wider NAS, and a network/write preflight prevents local fallback.
"""

import shlex
import subprocess


REMOTE = r"""
import datetime, json, os, pathlib, shutil, subprocess, sys, traceback, uuid
sys.path.insert(0, '/mnt/nas/Health/health-monitor/dashboard')
from healthdb.storage import data_root, require_nas_path
root = data_root()
destination = require_nas_path(root / 'bluetooth')
old_state = require_nas_path(root / 'devices' / 'bluez-state')
mountpoint = pathlib.Path('/mnt/healthbluetooth')
mount_unit = pathlib.Path('/etc/systemd/system/mnt-healthbluetooth.mount')
override = pathlib.Path('/etc/systemd/system/bluetooth.service.d/health-monitor-nas.conf')
guard_path = pathlib.Path('/usr/local/libexec/health-monitor-bluetooth-nas-check.py')
old_override = override.read_text() if override.exists() else None
assert not pathlib.Path('/etc/dbus-1/system.d/health-monitor-bluez.conf').exists(), 'Unexpected private D-Bus policy'
assert old_override is None or '\nUser=' not in old_override
entries = [line.split() for line in pathlib.Path('/etc/fstab').read_text().splitlines()
           if line.strip() and not line.lstrip().startswith('#')]
entry = next(row for row in entries if len(row) >= 4 and row[1] == '/mnt/nas' and row[2] == 'cifs')
options = dict(item.split('=', 1) if '=' in item else (item, None) for item in entry[3].split(','))
credentials = pathlib.Path(options['credentials'])
assert credentials.is_file()
assert not any(key in options for key in ('password', 'pass', 'passwd'))
assert not any(c in str(credentials) + entry[0] for c in '\n\r,%')
relative = destination.relative_to('/mnt/nas').as_posix()
mount_options = ['rw', 'nosuid', 'nodev', 'noexec', 'credentials=' + str(credentials),
                 'uid=0', 'gid=0', 'forceuid', 'forcegid',
                 'file_mode=0600', 'dir_mode=0700', 'nounix', 'cache=strict', 'soft',
                 'echo_interval=15', 'actimeo=1', 'vers=' + options.get('vers', '3.1.1')]
if options.get('sec'):
    mount_options.append('sec=' + options['sec'])
unit_text = '''[Unit]
Description=NAS storage for health Bluetooth device pairing state
Wants=network-online.target
After=network-online.target

[Mount]
What=''' + entry[0].rstrip('/') + '/' + relative + '\nWhere=' + str(mountpoint) + '''
Type=cifs
Options=''' + ','.join(mount_options) + '''
TimeoutSec=30

[Install]
WantedBy=multi-user.target
'''
override_text = '''[Unit]
RequiresMountsFor=/mnt/healthbluetooth

[Service]
BindPaths=/mnt/healthbluetooth:/var/lib/bluetooth
ReadWritePaths=/var/lib/bluetooth
InaccessiblePaths=/mnt/nas
ExecStartPre=/usr/bin/python3 /usr/local/libexec/health-monitor-bluetooth-nas-check.py
'''
guard_code = r'''# Fail closed unless BlueZ state is this mounted network folder.
import ctypes, os, pathlib, tempfile
source = pathlib.Path('/mnt/healthbluetooth')
actual = pathlib.Path('/var/lib/bluetooth')
entries = []
for line in pathlib.Path('/proc/self/mountinfo').read_text().splitlines():
    before, separator, after = line.partition(' - ')
    if separator and before.split()[4] == str(source):
        entries.append(after.split()[0])
assert entries and entries[-1] in ('cifs', 'smb3', 'nfs', 'nfs4'), 'Network mount missing'
buffer = ctypes.create_string_buffer(512)
libc = ctypes.CDLL(None, use_errno=True)
assert libc.statfs(os.fsencode(source), ctypes.byref(buffer)) == 0
magic = ctypes.c_long.from_buffer(buffer).value & 0xffffffff
assert magic in (0xff534d42, 0xfe534d42, 0x6969), 'Network filesystem missing'
assert (source.stat().st_dev, source.stat().st_ino) == (actual.stat().st_dev, actual.stat().st_ino)
assert not os.access('/mnt/nas', os.R_OK | os.X_OK), 'Wider NAS must be hidden'
with tempfile.NamedTemporaryFile(prefix='.nas-write-check-', dir=actual) as output:
    output.write(b'NAS write preflight')
    output.flush()
    os.fsync(output.fileno())
'''
compile(guard_code, '<bluetooth-nas-preflight>', 'exec')
record = {'started_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}
changed = False
created_mount = not mount_unit.exists()
def run(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=45)
    record.setdefault('operations', []).append({'command': list(args), 'code': result.returncode,
                                                'output': result.stdout + result.stderr})
    return result
try:
    connected = run('bluetoothctl', 'devices', 'Connected')
    assert connected.returncode == 0 and not any(x.startswith('Device ') for x in connected.stdout.splitlines()), 'Bluetooth device connected'
    if not destination.exists():
        if old_state.exists():
            shutil.copytree(old_state, destination)
        else:
            destination.mkdir(parents=True)
    if mount_unit.exists():
        assert mount_unit.read_text() == unit_text, 'Existing mount unit differs'
    if guard_path.exists():
        assert guard_path.read_text() == guard_code, 'Existing preflight differs'
    backup = require_nas_path(root / 'devices' / ('bluetooth-mount-before-' + uuid.uuid4().hex + '.json'))
    backup.write_text(json.dumps({'override': old_override, 'mount_unit': unit_text}, indent=2))
    mountpoint.mkdir(mode=0o700, parents=True, exist_ok=True)
    assert not mountpoint.is_symlink()
    changed = True
    mount_unit.write_text(unit_text)
    guard_path.parent.mkdir(parents=True, exist_ok=True)
    guard_path.write_text(guard_code)
    override.parent.mkdir(parents=True, exist_ok=True)
    override.write_text(override_text)
    assert run('systemctl', 'daemon-reload').returncode == 0
    assert run('systemctl', 'enable', '--now', 'mnt-healthbluetooth.mount').returncode == 0, 'Dedicated NAS mount failed'
    assert mountpoint.stat().st_uid == 0 and mountpoint.stat().st_gid == 0, 'Dedicated mount ownership incorrect'
    sentinel = '.mount-check-' + uuid.uuid4().hex
    with (mountpoint / sentinel).open('xb') as output:
        output.write(b'Folder-only NAS mount check')
        output.flush()
        os.fsync(output.fileno())
    assert require_nas_path(destination / sentinel).read_bytes() == b'Folder-only NAS mount check'
    (mountpoint / sentinel).unlink()
    started = run('systemctl', 'restart', 'bluetooth')
    assert started.returncode == 0, 'Bluetooth network/write preflight failed'
    assert run('systemctl', 'is-active', 'bluetooth').returncode == 0
    pid = int(run('systemctl', 'show', 'bluetooth', '--property=MainPID', '--value').stdout.strip())
    process = pathlib.Path('/proc') / str(pid)
    active = process / 'root' / 'var' / 'lib' / 'bluetooth'
    assert (active.stat().st_dev, active.stat().st_ino) == (mountpoint.stat().st_dev, mountpoint.stat().st_ino)
    record.update(status='nas_bluetooth_storage_active', service_pid=pid, write_preflight_passed=True,
                  folder_only_mount=True, broader_nas_hidden=True)
    require_nas_path(root / 'devices' / 'bluetooth-storage-setup.json').write_text(json.dumps(record, indent=2))
except BaseException as error:
    record.update(status='nas_bluetooth_storage_failed', error_type=type(error).__name__,
                  error=str(error), traceback=traceback.format_exc())
    if changed:
        if old_override is None:
            if override.exists() and override.read_text() == override_text:
                override.unlink()
        else:
            override.write_text(old_override)
        run('systemctl', 'daemon-reload')
        run('systemctl', 'restart', 'bluetooth')
        if created_mount:
            run('systemctl', 'disable', '--now', 'mnt-healthbluetooth.mount')
            if mount_unit.exists() and mount_unit.read_text() == unit_text:
                mount_unit.unlink()
            run('systemctl', 'daemon-reload')
finally:
    require_nas_path(root / 'devices' / 'bluetooth-dedicated-mount-setup.json').write_text(json.dumps(record, indent=2))
print(json.dumps({'status': record['status'], 'write_preflight_passed': record.get('write_preflight_passed', False),
                  'folder_only_mount': record.get('folder_only_mount', False), 'details_saved_on_nas': True}))
raise SystemExit(0 if record['status'] == 'nas_bluetooth_storage_active' else 1)
"""


if __name__ == '__main__':
    result = subprocess.run(
        ['wsl', '-d', 'Ubuntu-24.04', '--', 'ssh', '-T', '-o', 'BatchMode=yes',
         'megan@shackubu.home.arpa', 'sudo -n python3 -c ' + shlex.quote(REMOTE)],
        timeout=240,
    )
    raise SystemExit(result.returncode)
