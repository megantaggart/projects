"""Synthetic stock-history archives and exact-target disable checks; no radio."""
import base64
import hashlib
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock
import zlib

from healthdb import bangle_capture, bangle_stock as stock


def sources():
    return {'health.boot.js': b'/* synthetic Health source */\n',
            'health.info': b'{"id":"health","version":"0.37"}',
            'bootupdate.js': b'/* synthetic boot updater source */\n',
            'boot.info': b'{"id":"boot","version":"0.69"}',
            'health.json': b'{ "hrm": 0 }\n',
            'health-2024-1.raw': b'\xff\x00\x01\x7f' * 250}


class StockRPC:
    def __init__(self, files=None):
        self.files = sources() if files is None else files
        self.requests = []
        self.before_request = lambda _expression: None
        self.transform_chunk = lambda raw: raw
        self.write_reply = True

    async def ask(self, expression, **_kwargs):
        self.before_request(expression)
        self.requests.append(expression)
        if expression == stock.LIST_EXPRESSION:
            return {'files': [{'name': name, 'length': len(raw)}
                              for name, raw in self.files.items() if stock.stock_name(name)]}
        if expression.startswith("return require('Storage').write('health.boot.js',"):
            raw = json.loads(expression.split("'health.boot.js',", 1)[1][:-2]).encode('ascii')
            self.files['health.boot.js'] = raw
            return self.write_reply
        match = re.search(r'\.read\(("[^"]+")(?:,(\d+),(\d+))?\)', expression)
        if not match:
            raise AssertionError('Unexpected synthetic stock RPC')
        name = json.loads(match[1])
        if not stock.stock_name(name) and name != stock.LOGGER:
            raise AssertionError('Read outside the reviewed synthetic scope')
        if match[2] is not None:
            offset, length = int(match[2]), int(match[3])
            if not 0 < length <= stock.CHUNK_BYTES:
                raise AssertionError('Chunk exceeds bounds')
            raw = self.transform_chunk(self.files[name][offset:offset + length])
            return base64.b64encode(raw).decode('ascii')
        raw = self.files.get(name)
        return {'exists': raw is not None, 'length': len(raw) if raw is not None else 0}


class StockArchiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='synthetic-stock-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.count = 0
        for module in (stock, bangle_capture):
            patcher = mock.patch.object(module, 'require_nas_path', side_effect=Path)
            patcher.start(); self.addCleanup(patcher.stop)

    def directory(self):
        self.count += 1
        return self.root / str(self.count)

    async def prepare_disable(self, overrides=None):
        profile = {'device_id': 'synthetic-watch', 'model': 'Bangle.js 2',
                   'confirmed_firmware': 'synthetic-2v29', 'address': '00:00:00:00:00:03',
                   'adapter_controller_address': '00:00:00:00:00:02',
                   'confirmed_logger_version': 'healthmon-2', 'temporary_backlog_allowed': True,
                   'automatic_sync_allowed': True, 'clock_sync_allowed': True}
        security = {key: True for key in ('stock_health_disable_allowed', 'factory_logging_reviewed',
                                         'official_bootloader_reviewed', 'installer_changes_allowed')}
        rpc = StockRPC()
        rpc.files.update(overrides or {})
        base = stock.stock_directory(self.root)
        archive_id = 'a' * 32
        archive_dir = base / 'archives' / archive_id
        receipt = await stock.archive_sources(rpc, archive_dir)
        receipt['source_identity'] = stock.source_identity(profile)
        stock.save_json(archive_dir / 'archive.json', receipt)
        rpc.files[stock.LOGGER] = b'/* synthetic accepted replacement source */\n'
        sync_dir = self.root / 'devices' / 'bangle2' / 'sync-runs' / ('b' * 32) / 'cycle'
        info = {'kind': 'info', 'schema': 'bangle-health-v1', 'hardware': 'BANGLEJS2',
                'firmware': profile['confirmed_firmware'], 'logger_version': 'healthmon-2',
                'mode': 'bounded_backlog_and_live', 'trusted_host_configured': True,
                'time_sync_enabled': True, 'session_id': 'c' * 16, 'backlog_stopped': False,
                'backlog_unstored_events': '0',
                'link_security': {key: True for key in ('connected', 'encrypted', 'mitm_protected', 'bonded')}}
        documents = {'result.json': {'status': 'sync_complete', 'details_saved_on_nas': True,
                      'files_imported': 1, 'files_acknowledged': 1, 'loss_review_required': False},
                     'final-info.json': info,
                     'clock-receipt.json': {'verified': True, 'session_id': info['session_id'],
                      'after': info, 'host': {'verified': True}, 'host_after': {'verified': True}}}
        for name, document in documents.items():
            stock.save_json(sync_dir / name, document)
        name, raw = 'hmon-' + 'd' * 16 + '.log', b'HMON1 synthetic accepted bytes\n'
        (sync_dir / name).write_bytes(raw)
        checksum = zlib.crc32(raw) & 0xFFFFFFFF
        stock.save_json(sync_dir / (name + '.receipt.json'),
                       {'name': name, 'source': str(sync_dir / name), 'length': len(raw),
                        'sha256': hashlib.sha256(raw).hexdigest(), 'crc32': checksum, 'complete': True,
                        'database_committed': True, 'acknowledged': True,
                        'acknowledgement': {'kind': 'ack', 'name': name, 'length': str(len(raw)),
                                            'crc32': str(checksum), 'status': 'erased'}})
        approval = {'allowed': True, 'archive_id': archive_id,
                    'boot_sha256': hashlib.sha256(rpc.files[stock.STOCK_BOOT]).hexdigest(),
                    'bootupdate_sha256': hashlib.sha256(rpc.files['bootupdate.js']).hexdigest(),
                    'logger_sha256': hashlib.sha256(rpc.files[stock.LOGGER]).hexdigest(),
                    'replacement_proof': str(sync_dir / 'result.json')}
        for name, field in (('result.json', 'replacement_proof_sha256'),
                            ('final-info.json', 'replacement_final_info_sha256'),
                            ('clock-receipt.json', 'replacement_clock_sha256')):
            approval[field] = hashlib.sha256((sync_dir / name).read_bytes()).hexdigest()
        stock.save_json(base / 'disable-approval.json', approval)
        rpc.requests.clear()
        return rpc, profile, security, approval, archive_dir, sync_dir

    async def test_exact_binary_sources_and_both_snapshots_survive_without_watch_writes(self):
        rpc, directory = StockRPC(), self.directory()
        identity = mock.AsyncMock()
        receipt = await stock.archive_sources(rpc, directory, identity=identity)
        self.assertIs(receipt['complete'], True)
        self.assertIs(receipt['all_sources_stable'], True)
        self.assertEqual(identity.await_count, len(rpc.requests))
        self.assertEqual(len(receipt['files']), len(rpc.files))
        for row in receipt['files']:
            raw = rpc.files[row['name']]
            for folder in ('source', 'verification'):
                self.assertEqual((directory / folder / row['name']).read_bytes(), raw)
            self.assertEqual(row['first']['sha256'], hashlib.sha256(raw).hexdigest())
        for flag in ('watch_writes', 'history_decoded', 'database_written'):
            self.assertIs(receipt[flag], False)
        for expression in rpc.requests:
            for forbidden in ('.write(', '.erase(', '.rename(', 'setTime(', 'load('):
                self.assertNotIn(forbidden, expression)

    async def test_in_place_changes_and_length_changes_keep_both_versions_with_unstable_receipt(self):
        name = 'health-2024-1.raw'
        for changed in (b'changed same sized raw' * 50, b'short', b'extra' * 300, b''):
            with self.subTest(length=len(changed)):
                rpc, directory = StockRPC(), self.directory()
                original = rpc.files[name]
                reads = 0
                def mutate(expression):
                    nonlocal reads
                    if expression.startswith('var v=') and json.dumps(name) in expression:
                        reads += 1
                        if reads == 1:
                            rpc.files[name] = changed
                rpc.before_request = mutate
                receipt = await stock.archive_sources(rpc, directory)
                self.assertIs(receipt['complete'], True)
                self.assertIs(receipt['all_sources_stable'], False)
                self.assertEqual((directory / 'source' / name).read_bytes(), original)
                self.assertEqual((directory / 'verification' / name).read_bytes(), changed)
                self.assertIn('mutable source changed', receipt['source_consistency'])

    async def test_missing_optional_settings_are_not_created_or_invented(self):
        rpc, directory = StockRPC(), self.directory()
        del rpc.files['health.json']
        receipt = await stock.archive_sources(rpc, directory)
        self.assertIs(receipt['all_sources_stable'], True)
        self.assertFalse((directory / 'source' / 'health.json').exists())

    async def test_short_chunk_is_retained_as_partial_and_cannot_complete_archive(self):
        rpc, directory = StockRPC(), self.directory()
        rpc.transform_chunk = lambda raw: raw[:-1]
        with self.assertRaises(ValueError):
            await stock.archive_sources(rpc, directory)
        receipt = json.loads((directory / 'archive.json').read_text())
        self.assertFalse(receipt['complete'])
        self.assertTrue(receipt['partial_sources_retained'])
        first_name = stock.manifest({'files': [{'name': n, 'length': len(b)} for n, b in rpc.files.items()]})[0]['name']
        self.assertEqual((directory / 'source' / first_name).read_bytes(), rpc.files[first_name][:-1])

    async def test_initial_manifest_bounds_fail_before_source_access(self):
        ordinary = {'files': [{'name': n, 'length': len(b)} for n, b in sources().items()]}
        invalid = [None, {}, {'files': 'no'},
                   {'files': ordinary['files'] + [{'name': '../other.raw', 'length': 1}]},
                   {'files': ordinary['files'] + [ordinary['files'][0]]},
                   {'files': ordinary['files'][1:]},
                   {'files': [{**row, 'length': True} for row in ordinary['files']]},
                   {'files': [{**row, 'length': stock.MAX_FILE_BYTES + 1} for row in ordinary['files']]},
                   {'files': [{**row, 'length': stock.MAX_TOTAL_BYTES} for row in ordinary['files']]}]
        for listing in invalid:
            with self.subTest(listing=listing):
                rpc, directory = StockRPC(), self.directory()
                rpc.ask = mock.AsyncMock(return_value=listing)
                with self.assertRaises(ValueError):
                    await stock.archive_sources(rpc, directory)
                self.assertEqual(rpc.ask.await_count, 1)

    def test_filename_scope_excludes_other_apps_and_invalid_months(self):
        for name in (*stock.FIXED, *stock.OPTIONAL, 'health-2026-1.raw', 'health-2026-12.raw'):
            self.assertTrue(stock.stock_name(name))
        for name in ('health-2026-0.raw', 'health-2026-13.raw', 'health-26-12.raw',
                     '../health-2026-1.raw', 'health-2026-001.raw', 'health.app.js', 'other.boot.js', None):
            self.assertFalse(stock.stock_name(name))

    async def test_disable_changes_one_literal_boot_target_and_leaves_every_history_byte(self):
        rpc, profile, security, _approval, _archive, _sync = await self.prepare_disable()
        before = dict(rpc.files)
        receipt = await stock.disable_stock(rpc, self.root, profile, security, self.directory())
        self.assertEqual(receipt['status'], 'stock_disabled_verified_not_reloaded')
        self.assertFalse(receipt['active_stock_handlers_verified'])
        self.assertFalse(receipt['flash_promotion_atomic'])
        self.assertFalse(receipt['watch_history_written'])
        self.assertEqual(receipt['activation'], 'normal_watch_settings_back_required')
        for name, raw in before.items():
            self.assertEqual(rpc.files[name], stock.NOOP if name == stock.STOCK_BOOT else raw)
        writes = [expression for expression in rpc.requests if '.write(' in expression]
        self.assertEqual(writes, ["return require('Storage').write('health.boot.js',\"void 0;\\n\");"])
        self.assertFalse(any(any(text in expression for text in ('.erase(', '.rename(', 'setTime(', 'load('))
                             for expression in rpc.requests))
        self.assertEqual(await stock.check_stock(rpc, self.root, self.directory()), 'stock_logging_disabled')
        rpc.files[stock.STOCK_BOOT] = before[stock.STOCK_BOOT]
        self.assertEqual(await stock.check_stock(rpc, self.root, self.directory()), 'stock_logging_restored')
        self.assertEqual(len([x for x in rpc.requests if '.write(' in x]), 1)

    async def test_disable_refuses_changed_archived_history_before_any_radio_request(self):
        rpc, profile, security, _approval, archive, _sync = await self.prepare_disable()
        (archive / 'verification' / 'health-2024-1.raw').write_bytes(b'synthetic corrupted prior')
        with self.assertRaises(ValueError):
            await stock.disable_stock(rpc, self.root, profile, security, self.directory())
        self.assertEqual(rpc.requests, [])

    async def test_unreviewed_stock_version_and_old_integer_logger_version_refuse_disable(self):
        for changes in ({'boot.info': b'{"id":"boot","version":"0.70"}'},
                        {'health.info': b'{"id":"health","version":"0.38"}'}):
            # Independent synthetic roots avoid reusing immutable archive files.
            with tempfile.TemporaryDirectory(prefix='synthetic-version-') as temporary:
                self.root = Path(temporary)
                rpc, profile, security, *_ = await self.prepare_disable(changes)
                with self.assertRaises(ValueError):
                    await stock.disable_stock(rpc, self.root, profile, security, self.directory())
                self.assertEqual(rpc.requests, [])
        with tempfile.TemporaryDirectory(prefix='synthetic-version-') as temporary:
            self.root = Path(temporary)
            rpc, profile, security, *_ = await self.prepare_disable()
            profile['confirmed_logger_version'] = 2
            with self.assertRaises(ValueError):
                await stock.disable_stock(rpc, self.root, profile, security, self.directory())
            self.assertEqual(rpc.requests, [])

    async def test_changed_current_boot_or_replacement_is_preserved_and_never_overwritten(self):
        for target in (stock.STOCK_BOOT, stock.LOGGER):
            with tempfile.TemporaryDirectory(prefix='synthetic-current-') as temporary:
                self.root = Path(temporary)
                rpc, profile, security, *_ = await self.prepare_disable()
                rpc.files[target] = b'/* different synthetic current source */'
                directory = self.directory()
                with self.assertRaises(ValueError):
                    await stock.disable_stock(rpc, self.root, profile, security, directory)
                self.assertFalse(any('.write(' in expression for expression in rpc.requests))
                filename = 'current-health.boot.js' if target == stock.STOCK_BOOT else 'accepted-healthmon.boot.js'
                self.assertEqual((directory / filename).read_bytes(), rpc.files[target])

    async def test_lost_disable_reply_requires_explicit_recovery_and_retry_does_not_write_again(self):
        rpc, profile, security, *_ = await self.prepare_disable()
        rpc.write_reply = False
        first = self.directory()
        with self.assertRaises(ValueError):
            await stock.disable_stock(rpc, self.root, profile, security, first)
        self.assertEqual(rpc.files[stock.STOCK_BOOT], stock.NOOP)
        self.assertEqual(json.loads((first / 'disable.json').read_text())['status'], 'stock_disable_recovery_required')
        self.assertEqual(await stock.check_stock(rpc, self.root, self.directory()), 'stock_disable_recovery_required')
        receipt = await stock.disable_stock(rpc, self.root, profile, security, self.directory())
        self.assertTrue(receipt['recovery_reconciled_without_write'])
        self.assertEqual(receipt['status'], 'stock_disabled_verified_not_reloaded')
        self.assertEqual(len([x for x in rpc.requests if '.write(' in x]), 1)

    async def test_unexplained_noop_file_has_no_authority_for_a_disable_state(self):
        rpc, profile, security, *_ = await self.prepare_disable()
        rpc.files[stock.STOCK_BOOT] = stock.NOOP
        with self.assertRaises(FileNotFoundError):
            await stock.disable_stock(rpc, self.root, profile, security, self.directory())
        self.assertFalse(any('.write(' in expression for expression in rpc.requests))

    async def test_prewrite_change_withholds_single_target_write(self):
        rpc, profile, security, *_ = await self.prepare_disable()
        count = 0
        def change(expression):
            nonlocal count
            if expression.startswith('var v=') and json.dumps(stock.STOCK_BOOT) in expression:
                count += 1
                if count == 2:
                    rpc.files[stock.STOCK_BOOT] = b'synthetic changed before write'
        rpc.before_request = change
        with self.assertRaises(ValueError):
            await stock.disable_stock(rpc, self.root, profile, security, self.directory())
        self.assertFalse(any('.write(' in expression for expression in rpc.requests))

    async def test_acceptance_requires_real_import_clock_and_all_authenticated_flags(self):
        mutations = [('result.json', 'files_imported', 0), ('result.json', 'files_acknowledged', 0),
                     ('result.json', 'loss_review_required', True),
                     ('clock-receipt.json', 'verified', False),
                     ('final-info.json', 'backlog_stopped', True)]
        for filename, field, value in mutations:
            with self.subTest(filename=filename, field=field), tempfile.TemporaryDirectory(prefix='synthetic-proof-') as temporary:
                self.root = Path(temporary)
                rpc, profile, security, approval, _archive, sync = await self.prepare_disable()
                doc = json.loads((sync / filename).read_text())
                doc[field] = value
                stock.save_json(sync / filename, doc)
                field_name = {'result.json': 'replacement_proof_sha256', 'final-info.json': 'replacement_final_info_sha256',
                              'clock-receipt.json': 'replacement_clock_sha256'}[filename]
                approval[field_name] = hashlib.sha256((sync / filename).read_bytes()).hexdigest()
                stock.save_json(stock.stock_directory(self.root) / 'disable-approval.json', approval)
                with self.assertRaises(ValueError):
                    await stock.disable_stock(rpc, self.root, profile, security, self.directory())
                self.assertEqual(rpc.requests, [])


if __name__ == '__main__':
    unittest.main()
