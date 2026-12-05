"""Synthetic lifetime ownership/recovery boundaries; never touches a real NAS."""
import base64
import errno
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock,patch

from healthdb import radar_owner as ownership,store
from healthdb.kube_lease import OwnershipLost
from healthdb.storage import StorageError


class Lease:
    valid=True
    def assert_owner(self):
        if not self.valid:raise OwnershipLost('Synthetic owner expired')
        return True


@unittest.skipUnless(sys.platform=='linux','NAS lifetime flock ownership uses Linux fcntl')
class OwnerBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory(prefix='synthetic-radar-owner-');self.addCleanup(self.temporary.cleanup)
        self.root=Path(self.temporary.name).resolve();self.device=self.root/'device';self.device.mkdir()
        def guard(value):
            raw=Path(value)
            if '..'in raw.parts or not raw.resolve().is_relative_to(self.root):raise StorageError('Synthetic path escaped NAS')
            return raw.resolve()
        for module,name in ((ownership,'require_nas_path'),(store,'require_nas_path'),(store,'require_nas_source')):
            p=patch.object(module,name,side_effect=guard);p.start();self.addCleanup(p.stop)
        self.lease=Lease();self.owner=ownership.NasOwner(self.device,self.lease);self.addCleanup(self.owner.close)
        self.day=self.device/'daily'/'2026-01-02.sqlite3'

    def stale(self,payload=b'{"token":"SYNTHETIC_OLD_OWNER"}'):
        lock=self.day.with_name(self.day.name+'.writer-lock');lock.mkdir(parents=True)
        if payload is not None:(lock/'owner.json').write_bytes(payload)
        return lock

    def test_lifetime_flock_contention_and_reacquisition_after_release(self):
        other=ownership.NasOwner(self.device,Lease());self.addCleanup(other.close)
        self.assertTrue(self.owner.acquire());self.assertFalse(other.acquire())
        self.owner.close();self.assertTrue(other.acquire())

    def test_smb_contention_errno_is_scoped_only_to_flock(self):
        for number in (errno.EACCES,errno.EAGAIN):
            with self.subTest(contention_errno=number),patch('fcntl.flock',side_effect=OSError(number,'synthetic remote contention')):
                self.assertFalse(self.owner.acquire());self.assertIsNone(self.owner.fd)
        for number in (errno.EIO,errno.EPERM):
            with self.subTest(other_errno=number),patch('fcntl.flock',side_effect=OSError(number,'synthetic other failure')),self.assertRaises(OSError):
                self.owner.acquire()
            self.assertIsNone(self.owner.fd)
        with patch.object(ownership.os,'fstat',side_effect=PermissionError(errno.EACCES,'synthetic metadata denial')),self.assertRaises(PermissionError):self.owner.acquire()
        self.assertIsNone(self.owner.fd)

    def test_scoped_valid_partial_and_empty_daily_owner_recovery_preserves_original_bytes(self):
        for index,payload in enumerate((b'{"token":"SYNTHETIC_OLD_OWNER"}',b'{"partial-owner":',None)):
            with self.subTest(partial=index):
                self.day=self.device/'daily'/f'2026-01-0{index+2}.sqlite3'
                self.stale(payload)
                if self.owner.fd is None:self.owner.acquire()
                connection=self.owner.open_writer(self.day)
                try:
                    recoveries=[json.loads(p.read_text())for p in (self.device/'recoveries').glob('*.json')]
                    record=next(r for r in recoveries if r['database']==self.day.name)
                    self.assertTrue(record['exclusive_nas_lock_held']);self.assertTrue(record['kubernetes_lease_held'])
                    self.assertEqual(None if record['prior_owner_bytes_b64']is None else base64.b64decode(record['prior_owner_bytes_b64']),payload)
                    with self.assertRaises(RuntimeError):self.owner.close()
                    with self.assertRaises(RuntimeError):self.owner.open_writer(self.day)
                finally:connection.close()
                self.assertFalse(self.day.with_name(self.day.name+'.writer-lock').exists())

    def test_global_outside_and_invalid_paths_never_call_store_or_delete_global_lease(self):
        self.owner.acquire();global_lock=self.root/'health.sqlite3.writer-lock';global_lock.mkdir();(global_lock/'owner.json').write_bytes(b'SYNTHETIC_GLOBAL_OWNER')
        paths=(self.root/'health.sqlite3',self.device/'health.sqlite3',self.root.parent/'outside.sqlite3',self.device/'daily'/'not-a-date.sqlite3')
        with patch.object(store,'connect')as connect:
            for path in paths:
                with self.subTest(path_kind=path.name),self.assertRaises(ValueError):self.owner.open_writer(path)
            connect.assert_not_called()
        self.assertEqual((global_lock/'owner.json').read_bytes(),b'SYNTHETIC_GLOBAL_OWNER')

    def test_redirected_shard_lock_cannot_touch_global_or_another_day_owner(self):
        self.owner.acquire();self.day.parent.mkdir()
        for name,target in (('global',self.root/'health.sqlite3.writer-lock'),('other-day',self.day.parent/'2026-01-03.sqlite3.writer-lock')):
            with self.subTest(target_kind=name):
                target.mkdir();(target/'owner.json').write_bytes(b'SYNTHETIC_DO_NOT_DELETE')
                lock=self.day.with_name(self.day.name+'.writer-lock');lock.symlink_to(target,target_is_directory=True)
                with patch.object(store,'connect')as connect,self.assertRaises(ValueError):self.owner.open_writer(self.day)
                connect.assert_not_called();self.assertEqual((target/'owner.json').read_bytes(),b'SYNTHETIC_DO_NOT_DELETE');self.assertTrue(lock.is_symlink());lock.unlink()

    def test_symlink_database_ancestor_and_lifetime_lock_are_rejected(self):
        global_db=self.root/'health.sqlite3';global_db.write_bytes(b'SYNTHETIC_GLOBAL_DATA')
        (self.device/'collector.lock').symlink_to(global_db)
        with self.assertRaises(ValueError):self.owner.acquire()
        self.assertEqual(global_db.read_bytes(),b'SYNTHETIC_GLOBAL_DATA');(self.device/'collector.lock').unlink()
        other=self.root/'other';other.mkdir();(self.device/'daily').symlink_to(other,target_is_directory=True)
        self.owner.acquire()
        with patch.object(store,'connect')as connect,self.assertRaises(ValueError):self.owner.open_writer(self.day)
        connect.assert_not_called();self.assertFalse(list(other.iterdir()))

    def test_oversized_owner_is_rejected_before_any_content_read_or_recovery(self):
        lock=self.stale(b'x'*65537);self.owner.acquire()
        real_open=ownership.os.fdopen;reads=[]
        class Reader:
            def __init__(self,fd,*args):self.file=real_open(fd,*args);self.read=Mock(wraps=self.file.read);reads.append(self.read)
            def __enter__(self):return self
            def __exit__(self,*_args):self.file.close()
            def fileno(self):return self.file.fileno()
        with patch.object(ownership.os,'fdopen',side_effect=Reader),self.assertRaises(ValueError):self.owner.open_writer(self.day)
        self.assertEqual(len(reads),1);reads[0].assert_not_called();self.assertEqual((lock/'owner.json').stat().st_size,65537)
        self.assertFalse((self.device/'recoveries').exists())

    def test_owner_growth_or_lease_loss_during_receipt_readback_preserves_stale_lock(self):
        real_read=Path.read_bytes
        for index,mode in enumerate(('growth','lease_loss')):
            with self.subTest(mode=mode):
                self.day=self.device/'daily'/f'2026-01-0{index+5}.sqlite3';lock=self.stale();self.lease.valid=True
                if self.owner.fd is None:self.owner.acquire()
                def read(path):
                    value=real_read(path)
                    if path.parent.name=='recoveries':
                        if mode=='growth':(lock/'owner.json').write_bytes(b'x'*65537)
                        else:self.lease.valid=False
                    return value
                with patch.object(Path,'read_bytes',read),self.assertRaises(ValueError if mode=='growth' else OwnershipLost):self.owner.open_writer(self.day)
                self.assertTrue(lock.is_dir());self.assertTrue((lock/'owner.json').exists());self.assertFalse(self.day.exists())

    def test_live_daily_connection_uses_owner_fence_before_snapshot_publication(self):
        self.owner.acquire();connection=self.owner.open_writer(self.day)
        try:
            prior=self.day.read_bytes();connection.execute('INSERT INTO sources(sha256,original_bytes,first_imported_at) VALUES (?,?,?)',('a'*64,b'SYNTHETIC_UNPUBLISHED','synthetic-time'))
            self.lease.valid=False
            with self.assertRaises(OwnershipLost):connection.commit()
            self.assertEqual(self.day.read_bytes(),prior)
            self.assertEqual(connection.execute('SELECT count(*) FROM sources').fetchone()[0],0)
        finally:connection.close()

    def test_unknown_lock_contents_are_not_cleaned_up(self):
        lock=self.stale();(lock/'foreign-file').write_bytes(b'SYNTHETIC_KEEP')
        self.owner.acquire()
        with self.assertRaises(ValueError):self.owner.open_writer(self.day)
        self.assertEqual((lock/'foreign-file').read_bytes(),b'SYNTHETIC_KEEP')
        self.assertFalse((self.device/'recoveries').exists())

    def test_before_publish_checks_remote_flush_and_lease_after_io(self):
        self.owner.acquire();calls=[];real_write=os.pwrite;real_sync=os.fsync
        def write(fd,raw,offset):calls.append('write');return real_write(fd,raw,offset)
        def sync(fd):calls.append('fsync');real_sync(fd);self.lease.valid=False
        with patch.object(ownership.os,'pwrite',side_effect=write),patch.object(ownership.os,'fsync',side_effect=sync),self.assertRaises(OwnershipLost):self.owner.before_publish()
        self.assertEqual(calls,['write','fsync'])

    def test_replaced_lock_or_lost_lease_prevents_publication(self):
        self.owner.acquire();lock=self.device/'collector.lock';lock.rename(self.device/'held-original.lock');lock.write_bytes(b'')
        with patch.object(ownership.os,'pwrite')as write,self.assertRaises(RuntimeError):self.owner.before_publish()
        write.assert_not_called()

    def test_lock_replacement_during_remote_flush_is_fenced(self):
        self.owner.acquire();lock=self.device/'collector.lock';real_sync=os.fsync
        def replace(fd):
            real_sync(fd);lock.rename(self.device/'previous-held.lock');lock.write_bytes(b'')
        with patch.object(ownership.os,'fsync',side_effect=replace),self.assertRaisesRegex(RuntimeError,'during flush'):
            self.owner.before_publish()
        self.lease.valid=False
        with patch.object(ownership.os,'pwrite')as write,self.assertRaises(OwnershipLost):self.owner.before_publish()
        write.assert_not_called()

    def test_initial_snapshot_fence_denial_leaves_no_database_published(self):
        self.owner.acquire();self.day.parent.mkdir()
        with patch.object(self.owner,'before_publish',side_effect=OwnershipLost('Synthetic fence lost')),self.assertRaises(OwnershipLost):self.owner.open_writer(self.day)
        self.assertFalse(self.day.exists())


if __name__=='__main__':unittest.main()
