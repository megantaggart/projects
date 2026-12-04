"""Publish one NAS-only credential behind a strict canonical read-only view.

Run only in the protected administrative worker. No credential is returned,
logged, put in arguments or copied to another host.
"""
import ctypes
import os
from pathlib import Path
import stat
import time


def prepare_secret(nas_root, prep, plan, password, mount_helper):
    from qbittorrent_state import protect_backup_process
    from service_state import NASStore
    from backup_k3s import atomic_write
    protect_backup_process()
    assert os.geteuid() == 0 and prep['owner_generation'] == plan['owner_generation']
    definition = next(v for v in plan['settings']['containers'] if v['role'] == 'maintenance')
    uid, gid = definition['uid'], definition['gid']
    base = 'review/infrastructure/qbittorrent/' + prep['run_name']
    directory = Path(nas_root) / base / 'credentials'
    target = directory / 'qb-password'
    value = (password + '\n').encode()
    with NASStore(nas_root, base) as recovery:
        # This descriptor stays on the actual writable NAS while the canonical
        # pathname becomes a strict read-only view for every other process.
        with NASStore(nas_root, base + '/credentials') as store:
            atomic_write(store.fd, '.permissions-check', [b'nonsecret-permission-preflight\n'])
            mount = mount_helper.prepare_private_readonly_mount(str(directory), uid, gid)
            recovery.write_json('credential-mount.json', mount)
            probe = os.stat(directory / '.permissions-check', follow_symlinks=False)
            assert probe.st_uid == uid and probe.st_gid == gid and not stat.S_IMODE(probe.st_mode) & 0o077
            os.unlink('.permissions-check', dir_fd=store.fd); os.fsync(store.fd)
            atomic_write(store.fd, 'qb-password', [value])
            assert store.read_bytes('qb-password', max_bytes=65536) == value
        deadline = time.monotonic() + 5
        while True:
            try:
                info = os.stat(target, follow_symlinks=False)
                break
            except FileNotFoundError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(.2)
        assert info.st_uid == uid and info.st_gid == gid and not stat.S_IMODE(info.st_mode) & 0o077
        outcomes = []
        for identity, group, should_read in ((uid, gid, True), (65534, 65534, False)):
            child = os.fork()
            if child == 0:
                try:
                    os.setgroups([]); os.setgid(group); os.setuid(identity)
                    assert ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) == 0
                    descriptor = os.open(target, os.O_RDONLY | os.O_NOFOLLOW)
                    if not should_read:
                        os.close(descriptor); os._exit(2)
                    with os.fdopen(descriptor, 'rb') as stream:
                        os._exit(0 if stream.read(65537) == value else 2)
                except PermissionError:
                    os._exit(0 if not should_read else 2)
                except BaseException:
                    os._exit(2)
            _, status = os.waitpid(child, 0)
            outcomes.append(os.waitstatus_to_exitcode(status))
        assert outcomes == [0, 0]
        # Retire only this tool's earlier inactive plaintext attempts, after
        # matching the supplied value and excluding the live credential path.
        for previous in prep.get('previous_inactive_credential_candidates', []):
            candidate = Path(nas_root) / 'review/infrastructure/qbittorrent' / previous / 'qb-password'
            if str(candidate) == prep['old_secret_path']:
                continue
            with NASStore(nas_root, 'review/infrastructure/qbittorrent/' + previous) as old:
                try:
                    unused = old.read_bytes('qb-password', max_bytes=65536)
                except FileNotFoundError:
                    continue
                assert unused == value
                os.unlink('qb-password', dir_fd=old.fd); os.fsync(old.fd)
        result = {'owner_generation': plan['owner_generation'], 'new_secret_path': str(target),
                  'old_secret_path': prep['old_secret_path'], 'nas_only': True,
                  'nonroot_secret_read_verified': True, 'unrelated_user_secret_open_denied': True,
                  'original_docker_secret_untouched': True}
        recovery.write_json('secret-ready.json', result)
        return result
