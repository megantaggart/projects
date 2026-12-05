"""Lifetime NAS ownership for the one fenced radar collector."""
import json
import base64
import errno
from itertools import islice
import os
from pathlib import Path
import re
import stat
import threading
from uuid import uuid4

from .storage import require_nas_path


def _exact(path):
    """Reject redirection before any lock-file content or deletion is touched."""
    raw=Path(path)
    if not raw.is_absolute() or '..' in raw.parts or any(part.is_symlink() for part in (raw,*raw.parents)):
        raise ValueError('NAS collector paths must not use symlinks or traversal')
    if require_nas_path(raw)!=raw:
        raise ValueError('NAS collector path was redirected')
    return raw


def _owner_bytes(path):
    path=_exact(path)
    descriptor=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(descriptor,'rb') as source:
        info=os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size>65536:
            raise ValueError('Shard lease owner exceeded recovery bound')
        raw=source.read(65537)
        if len(raw)>65536:
            raise ValueError('Shard lease owner exceeded recovery bound')
    return raw,(info.st_dev,info.st_ino)


class NasOwner:
    def __init__(self, directory, lease):
        self.directory=_exact(directory)
        self.lease=lease
        self.fd=None
        self._writers=set()
        self._mutex=threading.Lock()

    def acquire(self):
        import fcntl
        if self.fd is not None:raise RuntimeError('NAS collector lock is already held')
        self.lease.assert_owner()
        path=_exact(self.directory/'collector.lock')
        descriptor=os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:
            info=os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_nlink!=1 or info.st_size>1:
                raise RuntimeError('Unsafe NAS collector lock')
            try:fcntl.flock(descriptor,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except OSError as error:
                # SMB mandatory byte-range contention can report EACCES.
                if error.errno in (errno.EACCES,errno.EAGAIN):
                    os.close(descriptor);return False
                raise
        except BaseException:
            os.close(descriptor);raise
        self.fd=descriptor
        self._identity=(info.st_dev,info.st_ino)
        try:self.assert_owner()
        except BaseException:
            os.close(self.fd);self.fd=None;raise
        return True

    def assert_owner(self):
        """Fast callback for API receipt; network I/O stays on the I/O worker."""
        self.lease.assert_owner()
        if self.fd is None:raise RuntimeError('NAS collector ownership is not held')
        return True

    def before_publish(self):
        """Verify the held NAS handle and lease immediately before publication."""
        self.assert_owner()
        path=_exact(self.directory/'collector.lock')
        info=path.stat();held=os.fstat(self.fd)
        if (info.st_dev,info.st_ino)!=self._identity or (held.st_dev,held.st_ino)!=self._identity:
            raise RuntimeError('NAS collector lock was replaced')
        # Same handle as the remote flock. A conflicting SMB lock/reconnect
        # must fail this write rather than permitting a stale owner to publish.
        if os.pwrite(self.fd,b'1',0)!=1:raise OSError('NAS lock handle check failed')
        os.fsync(self.fd)
        # Flush can block through reconnect. Recheck the pathname afterwards,
        # so a replacement cannot leave us validating only the old open handle.
        after=_exact(self.directory/'collector.lock').stat();held=os.fstat(self.fd)
        if (after.st_dev,after.st_ino)!=self._identity or (held.st_dev,held.st_ino)!=self._identity:
            raise RuntimeError('NAS collector lock was replaced during flush')
        self.lease.assert_owner()
        return True

    def open_writer(self,path):
        """Recover only our day-shard leases after exclusive lifetime locking."""
        from . import store
        path=_exact(path)
        if path.parent!=self.directory/'daily' or not re.fullmatch(r'\d{4}-\d{2}-\d{2}\.sqlite3',path.name):
            raise ValueError('Only this collector daily database may be opened')
        with self._mutex:
            if path in self._writers:raise RuntimeError('Daily database writer is already open')
            self.before_publish()
            lock=_exact(path.with_name(path.name+'.writer-lock'))
            if lock.exists():
                if lock.is_symlink() or not lock.is_dir():raise ValueError('Unrecognised shard lease')
                entries=list(islice(lock.iterdir(),2))
                if any(item.name!='owner.json' or item.is_symlink() or not item.is_file() for item in entries):
                    raise ValueError('Unrecognised shard lease contents')
                original,owner_identity=_owner_bytes(lock/'owner.json') if entries else (None,None)
                lock_identity=(lock.stat().st_dev,lock.stat().st_ino)
                archive=_exact(self.directory/'recoveries');archive.mkdir(parents=True,exist_ok=True)
                record=json.dumps({'database':path.name,'prior_owner_bytes_b64':base64.b64encode(original).decode()if original is not None else None,
                    'exclusive_nas_lock_held':True,'kubernetes_lease_held':True}).encode()
                receipt=_exact(archive/(uuid4().hex+'.json'))
                with receipt.open('xb')as out:
                    if out.write(record)!=len(record):raise OSError('Shard recovery receipt write was incomplete')
                    out.flush();os.fsync(out.fileno())
                if receipt.read_bytes()!=record:raise OSError('Shard recovery receipt differs')
                if original is not None:
                    if _owner_bytes(lock/'owner.json')!=(original,owner_identity):raise RuntimeError('Shard owner changed')
                _exact(lock)
                if (lock.stat().st_dev,lock.stat().st_ino)!=lock_identity:raise RuntimeError('Shard lease directory changed')
                self.before_publish()
                if original is not None:
                    (lock/'owner.json').unlink()
                lock.rmdir()
            connection=store.connect(path,before_publish=self.before_publish)
            self._writers.add(path)
            original_close=connection.close
            def close():
                try:original_close()
                finally:self._writers.discard(path)
            connection.close=close
            return connection

    def close(self):
        if self.fd is not None:
            if self._writers:raise RuntimeError('Close day writers before releasing NAS ownership')
            os.close(self.fd);self.fd=None
