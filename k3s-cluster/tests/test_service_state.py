"""Synthetic fail-closed NAS state and non-overwriting restore checks."""

import hashlib
import datetime
import json
import os
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import service_state


class StateTests(unittest.TestCase):
    def test_nas_destination_traversal_rejected(self):
        for relative in ("/absolute", "../escape", "state/../escape", "state\\escape", "state//escape"):
            with self.assertRaises(ValueError): service_state.NASStore("/mnt/example", relative)
        for name in ("../file", "sub/file", "sub\\file", ".."):
            with self.assertRaises(ValueError): service_state.safe_name(name)

    def test_local_directory_rejected_as_nas(self):
        with tempfile.TemporaryDirectory() as name:
            if not sys.platform.startswith("linux"):self.skipTest("Linux mount descriptor check")
            with self.assertRaises(RuntimeError):
                with service_state.NASStore(name, "state"):pass
            self.assertEqual(list(Path(name).iterdir()), [])

    def test_restore_verifies_bytes_and_refuses_existing_target(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve(); archive = root / "state.tar.gz"
            import service_migration_backup
            manifest = service_migration_backup.write_archive(archive, [("config/example", b"synthetic", 0o600)], lambda path:path)
            store = mock.Mock();store.path.return_value=archive
            target = root / "restored"
            with mock.patch.object(service_state, "require_local_directory", return_value=root), mock.patch.object(service_state.os, "chown", create=True), mock.patch.object(service_state.os, "fchown", create=True):
                result = service_state.restore_archive(store, "state.tar.gz", target, manifest)
                self.assertEqual(result["restored_files"], 1)
                self.assertEqual((target / "config/example").read_bytes(), b"synthetic")
                with self.assertRaises(ValueError): service_state.restore_archive(store, "state.tar.gz", target, manifest)

    def test_bad_archive_checksum_creates_no_state_directory(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name).resolve();source=root/"bad.tar.gz";source.write_bytes(b"synthetic")
            store=mock.Mock();store.path.return_value=source
            target=root/"absent"
            with mock.patch.object(service_state,"require_local_directory",return_value=root):
                with self.assertRaises(RuntimeError):service_state.restore_archive(store,"bad.tar.gz",target,{"archive_sha256":"0"*64,"files":[]})
            self.assertFalse(target.exists())

    def test_archive_budget_failure_never_publishes_final_or_leaves_pending(self):
        for entries in [[('config/oversized',b'12345',0o600)],
                        [('config/first',b'1234',0o600),('metadata/second',b'123',0o600)]]:
            with self.subTest(entries=len(entries)),tempfile.TemporaryDirectory() as name:
                root=Path(name);latest=root/'latest-owner.json';latest.write_bytes(b'previous-good-pointer')
                store=service_state.NASStore('/unused','state')
                with mock.patch.object(store,'path',side_effect=lambda name:root/name),mock.patch.object(store,'guard',side_effect=lambda path:path), \
                     mock.patch.object(service_state,'MAX_STATE_MEMBER_BYTES',4),mock.patch.object(service_state,'MAX_STATE_TOTAL_BYTES',6):
                    with self.assertRaises(ValueError):store.archive('state-budget.tar.gz',iter(entries))
                self.assertFalse((root/'state-budget.tar.gz').exists())
                self.assertFalse((root/'state-budget.tar.gz.pending').exists())
                self.assertEqual(latest.read_bytes(),b'previous-good-pointer')

    def test_shared_budget_boundaries_allow_archive_and_matching_restore(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name);store=service_state.NASStore('/unused','state')
            entries=[('config/first',b'1234',0o600),('metadata/second',b'12',0o600)]
            with mock.patch.object(store,'path',side_effect=lambda name:root/name),mock.patch.object(store,'guard',side_effect=lambda path:path), \
                 mock.patch.object(service_state,'MAX_STATE_MEMBER_BYTES',4),mock.patch.object(service_state,'MAX_STATE_TOTAL_BYTES',6), \
                 mock.patch.object(service_state,'require_local_directory',return_value=root),mock.patch.object(service_state.os,'chown',create=True),mock.patch.object(service_state.os,'fchown',create=True):
                manifest=store.archive('state-budget.tar.gz',iter(entries))
                result=service_state.restore_archive(store,'state-budget.tar.gz',root/'restored',manifest)
            self.assertEqual(result['restored_files'],2)
            self.assertEqual((root/'restored/config/first').read_bytes(),b'1234')

    def retention_fixture(self, root):
        class Store:
            def __init__(self): self.fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
            def read_json(self,name): return json.loads((root/name).read_text())
            def write_json(self,name,value): (root/name).write_text(json.dumps(value))
        moments=['2026-12-03T12:00:00+00:00','2026-12-03T11:00:00+00:00',
                 '2026-12-03T10:00:00+00:00','2026-12-02T12:00:00+00:00',
                 '2026-11-30T12:00:00+00:00','2026-11-03T12:00:00+00:00','2026-11-02T12:00:00+00:00']
        for index,moment in enumerate(moments):
            archive='state-'+str(index)+'.tar.gz'; data=('synthetic-'+str(index)).encode()
            (root/archive).write_bytes(data)
            (root/('state-'+str(index)+'.json')).write_text(json.dumps({'service':'synthetic','generation':'a' if index<5 else 'b',
                'archive':archive,'archive_sha256':hashlib.sha256(data).hexdigest(),'finished_at':moment}))
        (root/'latest-a.json').write_text(json.dumps({'manifest':'state-2.json'}))
        (root/'latest-b.json').write_text(json.dumps({'manifest':'state-5.json'}))
        (root/'retention-protected.json').write_text(json.dumps({'service':'synthetic','manifests':['state-6.json']}))
        (root/'unrelated-initial-backup.tar.gz').write_bytes(b'untouched')
        return Store()

    def test_retention_preserves_recent_daily_all_owners_and_explicit_baselines(self):
        if not sys.platform.startswith('linux'):self.skipTest('Linux NAS descriptor operations')
        with tempfile.TemporaryDirectory() as name:
            root=Path(name);store=self.retention_fixture(root)
            try:
                with mock.patch.object(service_state,'require_network_fd'):
                    result=service_state.prune_archives(store,'synthetic',keep_recent=2,keep_days=2,now=datetime.datetime(2026,12,3,tzinfo=datetime.timezone.utc))
                self.assertEqual(result['removed_pairs'],1)
                self.assertFalse((root/'state-4.json').exists())
                self.assertFalse((root/'state-4.tar.gz').exists())
                for index in [0,1,2,3,5,6]:self.assertTrue((root/('state-'+str(index)+'.json')).exists())
                self.assertEqual((root/'unrelated-initial-backup.tar.gz').read_bytes(),b'untouched')
                self.assertTrue((root/'retention-before.json').exists())
                self.assertTrue((root/'retention-latest.json').exists())
            finally:os.close(store.fd)

    def test_retention_corrupt_or_foreign_pairs_stop_all_deletion(self):
        if not sys.platform.startswith('linux'):self.skipTest('Linux NAS descriptor operations')
        for fault in ['hash','retained-hash','foreign','symlink','missing']:
            with self.subTest(fault=fault),tempfile.TemporaryDirectory() as name:
                root=Path(name);store=self.retention_fixture(root)
                try:
                    if fault=='hash':(root/'state-4.tar.gz').write_bytes(b'corrupt')
                    elif fault=='retained-hash':(root/'state-0.tar.gz').write_bytes(b'corrupt')
                    elif fault=='foreign':
                        value=json.loads((root/'state-4.json').read_text());value['service']='other';(root/'state-4.json').write_text(json.dumps(value))
                    elif fault=='missing':(root/'state-4.tar.gz').unlink()
                    else:
                        (root/'state-4.tar.gz').unlink();(root/'state-4.tar.gz').symlink_to(root/'unrelated-initial-backup.tar.gz')
                    with mock.patch.object(service_state,'require_network_fd'):
                        with self.assertRaises(RuntimeError):service_state.prune_archives(store,'synthetic',keep_recent=2,keep_days=2,now=datetime.datetime(2026,12,3,tzinfo=datetime.timezone.utc))
                    self.assertTrue((root/'state-4.json').exists())
                    self.assertTrue((root/'state-0.tar.gz').exists())
                finally:os.close(store.fd)

    def test_changed_pointer_baseline_or_directory_set_cannot_lose_newly_pinned_pair(self):
        if not sys.platform.startswith('linux'):self.skipTest('Linux NAS descriptor operations')
        for mutation in ['pointer','baseline','new-pointer','new-pair']:
            with self.subTest(mutation=mutation),tempfile.TemporaryDirectory() as name:
                root=Path(name);store=self.retention_fixture(root);original=store.write_json
                def changed(name,value):
                    original(name,value)
                    if name!='retention-before.json':return
                    if mutation=='pointer':(root/'latest-a.json').write_text(json.dumps({'manifest':'state-4.json'}))
                    elif mutation=='baseline':(root/'retention-protected.json').write_text(json.dumps({'service':'synthetic','manifests':['state-4.json']}))
                    elif mutation=='new-pointer':(root/'latest-new.json').write_text(json.dumps({'manifest':'state-4.json'}))
                    else:
                        (root/'state-new.json').write_bytes((root/'state-4.json').read_bytes())
                        (root/'state-new.tar.gz').write_bytes((root/'state-4.tar.gz').read_bytes())
                store.write_json=changed
                try:
                    with mock.patch.object(service_state,'require_network_fd'):
                        with self.assertRaises(RuntimeError):service_state.prune_archives(store,'synthetic',keep_recent=2,keep_days=2,now=datetime.datetime(2026,12,3,tzinfo=datetime.timezone.utc))
                    self.assertTrue((root/'state-4.json').exists())
                    self.assertTrue((root/'state-4.tar.gz').exists())
                finally:os.close(store.fd)


if __name__ == "__main__":unittest.main()
