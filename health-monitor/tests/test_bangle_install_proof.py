"""Synthetic installer stored-key hooks; no watch, NAS or device operations."""
import asyncio
import builtins
from contextlib import suppress
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from healthdb.bangle_link_monitor import ArmedLinkProof
from healthdb.bangle_link_proof import LinkProofError
from tools import install_bangle as installer


FLAGS = dict(connected=True, encrypted=True, mitm_protected=True, bonded=False)


class InstallerProofTests(unittest.IsolatedAsyncioTestCase):
    def make(self, *, proved=True, initial=True):
        events, writes = [], []
        client = SimpleNamespace()
        state = {'ready': True, 'key_current': True, 'expected_client': client, 'after_write': lambda _part: None}
        context = object.__new__(ArmedLinkProof)
        context.revoke = mock.Mock(side_effect=lambda _reason: state.update(ready=False))

        async def authorize(actual_client, flags):
            events.append('authorize')
            if actual_client is not state['expected_client'] or not state['ready']:
                raise LinkProofError('Synthetic proof unavailable')
            if not state['key_current']:
                raise LinkProofError('Synthetic key changed')
            self.assertEqual(flags, FLAGS)
            return True

        context.authorize = mock.AsyncMock(side_effect=authorize)
        async def checkpoint(actual_client, flags):
            events.append('checkpoint')
            if actual_client is not state['expected_client'] or not state['ready']:
                raise LinkProofError('Synthetic proof unavailable')
            self.assertEqual(flags,FLAGS)
            return True
        context._checkpoint_buffered_chunk=mock.AsyncMock(side_effect=checkpoint)
        uart = installer.UART(client, Path('synthetic-unused-directory'),
                              link_proof=context if proved else None,
                              live_security=FLAGS if proved and initial else None)

        async def write(_characteristic, part, *, response):
            self.assertTrue(response)
            events.append('write')
            writes.append(part)
            if part.endswith(b'\n'):
                uart.waiting[1].set_result({'ok': True, 'value': 'public-synthetic-result'})
            state['after_write'](part)

        client.write_gatt_char = mock.AsyncMock(side_effect=write)
        uart.worker = asyncio.create_task(asyncio.Event().wait())

        async def cleanup():
            uart.worker.cancel()
            with suppress(asyncio.CancelledError):
                await uart.worker

        self.addAsyncCleanup(cleanup)
        return uart, context, state, events, writes

    async def test_default_constructor_and_rpc_keep_all_four_watch_flags(self):
        command = installer.rpc_command('return 1;', 'a' * 16)
        self.assertIn(installer.SECURITY.encode(), command)
        self.assertIn(b'!q.bonded', command)
        uart, context, _, _, writes = self.make(proved=False)
        self.assertEqual(await uart.ask('return 1;'), 'public-synthetic-result')
        self.assertIn(installer.SECURITY.encode(), b''.join(writes))
        context.authorize.assert_not_awaited()

    async def test_explicit_proof_checks_every_chunk_and_post_reply_with_current_client(self):
        uart, context, _, events, writes = self.make()
        self.assertEqual(await uart.ask('return 1;'), 'public-synthetic-result')
        self.assertGreater(len(writes), 1)
        self.assertEqual(events, ['authorize','write']+['checkpoint','write']*(len(writes)-2)+['authorize','write','authorize'])
        self.assertEqual(context.authorize.await_count, 3)
        self.assertEqual(context._checkpoint_buffered_chunk.await_count,len(writes)-2)
        wire = b''.join(writes)
        self.assertIn(installer.STORED_KEY_SECURITY.encode(), wire)
        self.assertNotIn(b'!q.bonded', wire)
        self.assertTrue(all(call.args[0] is uart.client for call in context.authorize.await_args_list))
        self.assertTrue(all(call.args[0] is uart.client for call in context._checkpoint_buffered_chunk.await_args_list))

    async def test_controls_or_rekey_cannot_reach_the_executing_newline(self):
        uart,context,state,_,writes=self.make()
        for control in ('\n','\r','\t','\x03','\x10','\x1b','\x7f'):
            with self.subTest(control=ord(control)),self.assertRaises(ValueError):
                await uart.ask('return 1;'+control)
        self.assertEqual(writes,[])
        state['after_write']=lambda _part:state.update(key_current=False)
        with self.assertRaises(LinkProofError):await uart.ask('return 1;')
        self.assertGreater(len(writes),1)
        self.assertFalse(any(part.endswith(b'\n') for part in writes))
        self.assertEqual(context.authorize.await_count,2)

    async def test_missing_initial_metadata_and_unready_or_foreign_proof_block_all_writes(self):
        for case in ('missing_metadata', 'unready', 'foreign_client', 'removed_context'):
            with self.subTest(case=case):
                uart, _, state, _, writes = self.make(initial=case != 'missing_metadata')
                if case == 'unready':
                    state['ready'] = False
                elif case == 'foreign_client':
                    state['expected_client'] = object()
                elif case == 'removed_context':
                    uart.link_proof = None
                with self.assertRaises((LinkProofError, ValueError)):
                    await uart.ask('return 1;')
                self.assertEqual(writes, [])

    async def test_raw_metadata_bootstrap_remains_possible_without_proof_readiness(self):
        uart, context, state, _, writes = self.make(initial=False)
        state['ready'] = False
        self.assertEqual(await uart.security_metadata(), 'public-synthetic-result')
        context.authorize.assert_not_awaited()
        self.assertIn(installer.security_metadata_expression().encode(), b''.join(writes))
        self.assertNotIn(installer.STORED_KEY_SECURITY.encode(), b''.join(writes))
        uart.set_live_security(FLAGS)
        state['ready'] = True
        self.assertEqual(await uart.ask('return 1;'), 'public-synthetic-result')
        self.assertGreater(context.authorize.await_count, 0)

    async def test_explicit_unproved_requests_cannot_read_storage_health_or_write_code(self):
        uart, context, state, _, writes = self.make(initial=False)
        state['ready'] = False
        for expression in ("return require('Storage').read('synthetic');", 'return global.HMON.info();',
                           "require('Storage').write('synthetic','public-synthetic');return true;",
                           'return 1;'):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                await uart.ask(expression, secure=False)
            with self.assertRaises(ValueError):
                installer.rpc_command(expression, 'a' * 16, secure=False, link_proof=context)
        self.assertEqual(writes, [])
        context.authorize.assert_not_awaited()
        self.assertIn(b'watch_epoch_ms', installer.rpc_command(
            installer.security_metadata_expression(clock=True), 'a' * 16, secure=False, link_proof=context))
        # The explicit extension does not change the legacy raw RPC policy.
        self.assertIn(b"Storage", installer.rpc_command("return require('Storage').read('synthetic');",
                                                        'a' * 16, secure=False))

    async def test_revocation_between_chunks_or_after_reply_blocks_continuation_or_result(self):
        for final in (False, True):
            with self.subTest(after_final_chunk=final):
                uart, _, state, _, writes = self.make()
                state['after_write'] = lambda part: state.update(ready=False) if (final == part.endswith(b'\n')) else None
                with self.assertRaises(LinkProofError):
                    await uart.ask('return 1;')
                if final:
                    self.assertTrue(writes[-1].endswith(b'\n'))
                else:
                    self.assertEqual(len(writes), 1)
                    self.assertFalse(writes[-1].endswith(b'\n'))

    async def test_receiver_failure_during_authorization_blocks_the_next_write(self):
        uart, context, _, _, writes = self.make()

        async def fail_receiver(_client, _flags):
            uart.failure = OSError('Synthetic persistence failure')

        context.authorize.side_effect = fail_receiver
        with self.assertRaises(RuntimeError):
            await uart.ask('return 1;')
        self.assertEqual(writes, [])
        context.revoke.assert_called_once_with('external')

    async def test_invalid_live_flags_revoke_and_cannot_silently_reuse_old_metadata(self):
        uart, context, _, _, writes = self.make()
        with self.assertRaises(ValueError):
            uart.set_live_security(dict(FLAGS, encrypted=False))
        with self.assertRaises(ValueError):
            await uart.ask('return 1;')
        self.assertEqual(writes, [])
        context.revoke.assert_called_once_with('flags_changed')

    def test_unsupported_fake_proofs_and_metadata_without_proof_are_rejected(self):
        for fake in (object(), SimpleNamespace(authorize=mock.AsyncMock()), mock.Mock(spec=ArmedLinkProof)):
            with self.subTest(fake_type=type(fake).__name__):
                with self.assertRaises(ValueError):
                    installer.UART(object(), Path('synthetic-unused-directory'), link_proof=fake, live_security=FLAGS)
                with self.assertRaises(ValueError):
                    installer.rpc_command('return 1;', 'a' * 16, link_proof=fake)
        with self.assertRaises(ValueError):
            installer.UART(object(), Path('synthetic-unused-directory'), live_security=FLAGS)

    def test_default_installer_import_and_rpc_do_not_require_monitor_bundle(self):
        original_import = builtins.__import__

        def without_monitor(name, *args, **kwargs):
            if name in ('healthdb.bangle_link_monitor', 'healthdb.bangle_link_proof'):
                raise ModuleNotFoundError('Synthetic default bundle omits monitor modules')
            return original_import(name, *args, **kwargs)

        spec = importlib.util.spec_from_file_location('synthetic_default_installer', installer.__file__)
        default = importlib.util.module_from_spec(spec)
        with mock.patch('builtins.__import__', side_effect=without_monitor):
            spec.loader.exec_module(default)
            default.UART(object(), Path('synthetic-unused-directory'))
            self.assertIn(default.SECURITY.encode(), default.rpc_command('return 1;', 'a' * 16))
            self.assertNotIn(b'NRF.getSecurityStatus', default.rpc_command('return 1;', 'a' * 16, secure=False))


if __name__ == '__main__':
    unittest.main()
