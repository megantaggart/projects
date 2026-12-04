"""Explicit alternate policy cannot degrade the public four-flag default."""
import json
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch

from healthdb import bangle_agent, bangle_capture, bangle_sync as sync, bangle_link_monitor as monitor
from healthdb.bangle_link_proof import LinkProofError
from tests.test_bangle_link_monitor import Socket,datagram
from tests.test_bangle_link_proof import ADDRESS,KEY,INDEX,connected,start,encrypted
from tests.test_bangle_sync import profile,FakeRPC
from tools import install_bangle as installer


class StoredPolicyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(prefix='synthetic-stored-policy-');self.addCleanup(temp.cleanup);self.root=Path(temp.name).resolve()
        def guard(value):
            p=Path(value);return Path(p.anchor).joinpath(*(part.replace(':','_') for part in p.parts[1:]))
        self.profile={**profile(),'address':ADDRESS,'adapter_controller_address':'02:00:00:00:00:02','security_proof_mode':'stored-ltk-v1'}
        self.controller={'name':'hci'+str(INDEX),'address':self.profile['adapter_controller_address']}
        key=guard(self.root/'bluetooth'/self.controller['address']/ADDRESS/'info');key.parent.mkdir(parents=True);key.write_text('[LongTermKey]\nKey='+KEY.hex()+'\nAuthenticated=1\nEncSize=16\nEDiv=1\nRand=2\n')
        for p in [patch.object(monitor,'require_nas_path',side_effect=guard),patch.object(monitor,'bluetooth_directory',return_value=self.root/'bluetooth'),
                  patch('healthdb.bangle_capture.require_bluetooth_nas_storage'),patch('healthdb.bangle_capture.require_nas_path',side_effect=guard),
                  patch('healthdb.bluetooth_adapter.require_identity',new=AsyncMock())]:p.start();self.addCleanup(p.stop)
        self.socket=Socket();self.monitor=monitor.ReceiveOnlyMonitor(self.socket);self.addCleanup(self.monitor.close)
        self.client=SimpleNamespace(is_connected=True)
        self.info=FakeRPC().info();self.info.update(security_proof_mode='stored-ltk-v1',link_authorized=True,pairing_locked=True)
        self.info['link_security']['bonded']=False

    async def proven(self):
        context=await self.monitor.arm(self.root,self.profile,self.controller,self.client);self.addAsyncCleanup(context.close)
        self.socket.queue.extend([datagram(3,connected()),datagram(2,start()),datagram(3,encrypted())]);await context.wait_ready(timeout=.2)
        await context.authorize(self.client,self.info['link_security']);return context

    async def test_bonded_false_requires_actual_independent_proof_and_explicit_watch_mode(self):
        context=await self.proven()
        sync.validate_info(self.info,self.profile,context)
        bangle_capture.validate_info(self.info,self.profile,context)
        for proof in (None,{'proof_ready':True},SimpleNamespace(validate_security=lambda _:True)):
            with self.subTest(fake=type(proof).__name__),self.assertRaises(ValueError):sync.validate_info(self.info,self.profile,proof)
        for changes in ({'security_proof_mode':'bonded'},{'link_authorized':False},{'pairing_locked':False}):
            with self.subTest(field=next(iter(changes))),self.assertRaises(ValueError):sync.validate_info({**self.info,**changes},self.profile,context)

    async def test_default_policy_keeps_all_four_flags_even_when_alternate_proof_exists(self):
        context=await self.proven();default={**self.profile};default.pop('security_proof_mode')
        original={**self.info};original.pop('security_proof_mode')
        with self.assertRaises(ValueError):sync.validate_info(original,default,context)
        original['link_security']={key:True for key in ('connected','encrypted','mitm_protected','bonded')}
        sync.validate_info(original,default)

    async def test_monitor_revocation_blocks_later_info_or_ack_policy_checks(self):
        context=await self.proven();context.revoke('disconnected')
        with self.assertRaises(LinkProofError):sync.validate_info(self.info,self.profile,context)

    async def test_initial_metadata_can_only_pass_alternate_wait_with_current_client_proof(self):
        context=await self.proven();state={'board':'BANGLEJS2','firmware':'2v29',**self.info['link_security']}
        with patch.object(bangle_agent,'require_nas_path',side_effect=Path),patch.object(bangle_capture,'save_json'):
            actual=await bangle_agent.wait_authenticated(AsyncMock(return_value=state),self.profile,self.root/'handshake',link_proof=context,client=self.client)
            self.assertIs(actual,state)
            with self.assertRaises(ValueError):await bangle_agent.wait_authenticated(AsyncMock(return_value=state),self.profile,self.root/'missing-proof')


class PrivateVariantTests(unittest.TestCase):
    def test_reviewed_options_are_copied_with_pair_lock_without_changing_default(self):
        raw=b'var config = S.readJSON("hmon.config.json", 1) || {};'
        values={**profile(),'security_proof_mode':'stored-ltk-v1'}
        security={'passkey':'000123','stored_key_policy_reviewed':True,'reviewed_security_options':{'passkey':'000123','display':1,'mitm':1,'privacy':False,'lesc':False}}
        original=json.loads(json.dumps(security))
        source=installer.approved_logger_source(raw,values,security)
        self.assertEqual(security,original)
        config=json.loads(source[len(b'var config = '):-1]);self.assertTrue(config['lockPairing']);self.assertEqual(config['securityProofMode'],'stored-ltk-v1')
        self.assertEqual(config['securityOptions'],{**original['reviewed_security_options'],'pair':False,'encryptUart':True})
        with self.assertRaises(ValueError):installer.approved_logger_source(raw,values)
        for changes in ({'stored_key_policy_reviewed':False},{'reviewed_security_options':{'passkey':'000123','display':1,'mitm':0}}):
            with self.assertRaises(ValueError):installer.approved_logger_source(raw,values,{**security,**changes})
        default=installer.approved_logger_source(raw,profile());self.assertNotIn(b'securityProofMode',default)

    def test_authorization_command_is_only_the_fixed_method_and_request_identity(self):
        command=sync.build_command('authorizeStoredKey','a'*32)
        self.assertEqual(command,b'\x10global.HMON.authorizeStoredKey("'+b'a'*32+b'");\n')
        with self.assertRaises(ValueError):sync.build_command('authorizeStoredKey','a'*32,extra='payload')


if __name__=='__main__':unittest.main()
