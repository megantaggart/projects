"""Synthetic receive-only bootstrap and NAS-before-proof transport checks."""
import asyncio
from collections import deque
import ctypes
from pathlib import Path
import socket
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from healthdb import bangle_link_monitor as monitor
from healthdb.bangle_link_proof import LinkProofError
from tests.test_bangle_link_proof import ADDRESS, KEY, INDEX, connected, start, encrypted, event


PROFILE = {'device_id':'synthetic-watch','address':ADDRESS,'adapter_controller_address':'02:00:00:00:00:02',
           'confirmed_firmware':'synthetic-fw','confirmed_logger_version':'healthmon-2','security_proof_mode':monitor.MODE}
CONTROLLER = {'name':'hci'+str(INDEX),'address':PROFILE['adapter_controller_address']}
FLAGS = dict(connected=True,encrypted=True,mitm_protected=True,bonded=False)


def datagram(kind, payload, *, index=INDEX):
    return struct.pack('<HHH',kind,index,len(payload))+payload


class Socket:
    def __init__(self):
        self.queue=deque();self.drops=0;self.closed=False;self.settings=[]
    def getsockopt(self,*args):
        if args[1]==39:return 31
        if args[1]==socket.SO_TYPE:return socket.SOCK_RAW
        if args[1]==38:return 1
        return struct.pack('=9I',*([0]*8+[self.drops]))
    def recvmsg(self,*args):
        if not self.queue:raise BlockingIOError
        value=self.queue.popleft()
        if isinstance(value,tuple):return value
        return value,[],0,None
    def fileno(self):return 123
    def setsockopt(self,*args):self.settings.append(args)
    def setblocking(self,value):self.settings.append(('blocking',value))
    def close(self):self.closed=True


class RuntimeProofTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(prefix='synthetic-link-monitor-');self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        def guard(value):
            path=Path(value)
            return Path(path.anchor).joinpath(*(part.replace(':','_') for part in path.parts[1:]))
        self.guard=guard
        self.key_file=guard(self.root/'bluetooth'/CONTROLLER['address']/ADDRESS/'info');self.key_file.parent.mkdir(parents=True)
        self.original_key='[LongTermKey]\nKey='+KEY.hex()+'\nAuthenticated=1\nEncSize=16\nEDiv=1\nRand=2\n'
        self.key_file.write_text(self.original_key)
        self.client=SimpleNamespace(is_connected=True)
        patches=[mock.patch.object(monitor,'require_nas_path',side_effect=guard),
                 mock.patch.object(monitor,'bluetooth_directory',return_value=self.root/'bluetooth'),
                 mock.patch('healthdb.bangle_capture.require_bluetooth_nas_storage'),
                 mock.patch('healthdb.bangle_capture.require_nas_path',side_effect=guard),
                 mock.patch('healthdb.bluetooth_adapter.require_identity',new=mock.AsyncMock())]
        for patch in patches:patch.start();self.addCleanup(patch.stop)
        self.socket=Socket();self.monitor=monitor.ReceiveOnlyMonitor(self.socket)
        self.addCleanup(self.monitor.close)

    async def arm_ready(self):
        armed=await self.monitor.arm(self.root,PROFILE,CONTROLLER,self.client)
        self.addAsyncCleanup(armed.close)
        self.socket.queue.extend([datagram(3,connected()),datagram(2,start()),datagram(3,encrypted())])
        return armed

    async def test_records_are_durable_before_decoding_and_foreign_adapter_is_not_saved(self):
        armed=await self.arm_ready();foreign=b'SYNTHETIC FOREIGN PAYLOAD'
        self.socket.queue.appendleft(datagram(12,foreign,index=INDEX+1))
        original=armed._proof.feed
        def feed(raw):
            self.assertIn(raw,(armed.directory/'monitor.btsnoop').read_bytes())
            return original(raw)
        with mock.patch.object(armed._proof,'feed',side_effect=feed):await armed.wait_ready(timeout=.2)
        self.assertTrue(await armed.authorize(self.client,FLAGS))
        self.assertNotIn(foreign,(armed.directory/'monitor.btsnoop').read_bytes())
        self.assertEqual((armed.directory/'original-key-info').read_bytes(),self.key_file.read_bytes())

    async def test_queued_disconnect_is_drained_before_next_data_or_ack_authorization(self):
        armed=await self.arm_ready();await armed.wait_ready(timeout=.2)
        self.assertTrue(await armed.authorize(self.client,FLAGS))
        self.socket.queue.append(datagram(3,event(5,b'\0'+struct.pack('<H',11)+b'\x13')))
        with self.assertRaises(LinkProofError):await armed.authorize(self.client,FLAGS)
        self.assertTrue(armed._proof.status()['revoked'])

    async def test_changed_key_false_live_flag_socket_drop_and_truncation_all_fail_closed(self):
        for failure in ('key','ediv','rand','flag','drops','truncated','client'):
            with self.subTest(failure=failure):
                armed=await self.arm_ready();await armed.wait_ready(timeout=.2)
                flags=dict(FLAGS)
                if failure=='key':self.key_file.write_text(self.original_key.replace(KEY.hex(),bytes(range(1,17)).hex()))
                if failure=='ediv':self.key_file.write_text(self.original_key.replace('EDiv=1','EDiv=3'))
                if failure=='rand':self.key_file.write_text(self.original_key.replace('Rand=2','Rand=3'))
                if failure=='flag':flags['encrypted']=False
                if failure=='drops':self.socket.drops+=1
                if failure=='truncated':self.socket.queue.append((b'123456',[],socket.MSG_TRUNC,None))
                client=SimpleNamespace(is_connected=True) if failure=='client' else self.client
                with self.assertRaises(LinkProofError):await armed.authorize(client,flags)
                self.assertTrue(armed._proof.status()['revoked'])
                await armed.close();self.key_file.write_text(self.original_key)

    async def test_nas_write_failure_revokes_without_decoding_new_packet(self):
        armed=await self.arm_ready()
        with mock.patch.object(armed,'_file') as output:
            output.write.side_effect=OSError('synthetic NAS loss')
            with self.assertRaises(OSError):await armed.drain()
        self.assertTrue(armed._proof.status()['revoked'])

    async def test_idle_discard_continues_across_budgets_without_decoding_or_nas_writes(self):
        self.socket.queue.extend([b'opaque discarded bytes']*(2*monitor.MAX_DRAIN+17))
        with mock.patch.object(monitor,'load_key_snapshot') as key,\
             mock.patch.object(self.monitor,'_receive') as decoded:
            self.assertFalse(await self.monitor.discard_idle())
            self.assertFalse(await self.monitor.discard_idle())
            self.assertTrue(await self.monitor.discard_idle())
        self.assertFalse(self.socket.queue);key.assert_not_called();decoded.assert_not_called()

    async def test_idle_discard_skips_armed_queue_and_active_overflow_still_revokes(self):
        armed=await self.arm_ready();before=len(self.socket.queue)
        self.assertFalse(await self.monitor.discard_idle());self.assertEqual(len(self.socket.queue),before)
        await armed.wait_ready(timeout=.2)
        self.socket.queue.extend([datagram(12,b'public harmless note\0')]*2)
        with mock.patch.object(monitor,'MAX_DRAIN',1),self.assertRaises(LinkProofError):await armed.drain()
        self.assertTrue(armed._proof.status()['revoked'])

    async def test_buffered_checkpoint_requires_full_authorization_and_checks_live_revocations(self):
        armed=await self.arm_ready();await armed.wait_ready(timeout=.2)
        with self.assertRaises(LinkProofError):await armed._checkpoint_buffered_chunk(self.client,FLAGS)
        await armed.authorize(self.client,FLAGS)
        with mock.patch.object(monitor,'load_key_snapshot') as load,\
             mock.patch('healthdb.bluetooth_adapter.require_identity') as identity:
            self.assertTrue(await armed._checkpoint_buffered_chunk(self.client,FLAGS))
        load.assert_not_called();identity.assert_not_called()
        self.socket.drops+=1
        with self.assertRaises(LinkProofError):await armed._checkpoint_buffered_chunk(self.client,FLAGS)

    async def test_buffered_checkpoint_rejects_foreign_client_changed_flags_and_disconnect(self):
        for scenario in ('client','flags','disconnect'):
            with self.subTest(scenario=scenario):
                armed=await self.arm_ready();await armed.wait_ready(timeout=.2)
                await armed.authorize(self.client,FLAGS)
                if scenario=='disconnect':self.socket.queue.append(datagram(3,event(5,b'\0'+struct.pack('<H',11)+b'\x13')))
                try:
                    with self.assertRaises(LinkProofError):
                        await armed._checkpoint_buffered_chunk(SimpleNamespace(is_connected=True) if scenario=='client' else self.client,dict(FLAGS,encrypted=False) if scenario=='flags' else FLAGS)
                finally:await armed.close()

    async def test_identity_key_io_and_fsync_cannot_hide_queued_revocation(self):
        for stage in ('identity_disconnect','key_read_disconnect','identity_drop','identity_rekey','fsync_disconnect'):
            with self.subTest(stage=stage):
                armed=await self.arm_ready();await armed.wait_ready(timeout=.2)
                disconnect=datagram(3,event(5,b'\0'+struct.pack('<H',11)+b'\x13'))
                async def identity(*_args):
                    if stage=='identity_disconnect':self.socket.queue.append(disconnect)
                    elif stage=='identity_drop':self.socket.drops+=1
                    elif stage=='identity_rekey':self.key_file.write_text(self.original_key.replace('Rand=2','Rand=3'))
                real_load=monitor.load_key_snapshot
                def load(*args):
                    result=real_load(*args)
                    if stage=='key_read_disconnect':self.socket.queue.append(disconnect)
                    return result
                real_feed=armed._durable_feed
                injections=[]
                def feed(raw):
                    real_feed(raw)
                    if stage=='fsync_disconnect':
                        injections.append(armed._proof.status()['proof_ready'])
                        self.socket.queue.append(disconnect)
                if stage=='fsync_disconnect':self.socket.queue.append(datagram(12,b'synthetic harmless monitor note\0'))
                with mock.patch('healthdb.bluetooth_adapter.require_identity',side_effect=identity),\
                     mock.patch.object(monitor,'load_key_snapshot',side_effect=load),\
                     mock.patch.object(armed,'_durable_feed',side_effect=feed):
                    with self.assertRaises(LinkProofError):await armed.authorize(self.client,FLAGS)
                if stage=='fsync_disconnect':self.assertEqual(injections,[True])
                self.assertTrue(armed._proof.status()['revoked'])
                await armed.close();self.key_file.write_text(self.original_key)

    async def test_slow_arm_writes_cannot_adopt_a_preconnect_link(self):
        real_feed=monitor.ArmedLinkProof._durable_feed
        def slow_feed(context,raw):
            real_feed(context,raw)
            if raw==monitor.SNOOP_HEADER:
                self.socket.queue.extend([datagram(3,connected()),datagram(2,start()),datagram(3,encrypted())])
        with mock.patch.object(monitor.ArmedLinkProof,'_durable_feed',new=slow_feed):
            armed=await self.monitor.arm(self.root,PROFILE,CONTROLLER,self.client)
        self.addAsyncCleanup(armed.close)
        self.assertFalse(armed._proof.status()['connection_seen'])
        with self.assertRaises(LinkProofError):await armed.authorize(self.client,FLAGS)

    async def test_short_writes_revoke_and_nonsecurity_bluez_metadata_may_change(self):
        armed=await self.arm_ready();await armed.wait_ready(timeout=.2)
        self.key_file.write_text(self.original_key+'\n[General]\nServices=synthetic-service\n')
        self.assertTrue(await armed.authorize(self.client,FLAGS))
        with mock.patch.object(armed,'_file') as output:
            output.write.return_value=1
            with self.assertRaises(OSError):armed._durable_feed(b'synthetic record')
        self.assertTrue(armed._proof.status()['revoked'])

    async def test_prearm_records_cannot_be_adopted_and_only_one_arm_is_active(self):
        self.socket.queue.extend([datagram(3,connected()),datagram(2,start()),datagram(3,encrypted())])
        self.assertTrue(await self.monitor.discard_idle())
        armed=await self.monitor.arm(self.root,PROFILE,CONTROLLER,self.client);self.addAsyncCleanup(armed.close)
        with self.assertRaises(LinkProofError):await armed.authorize(self.client,FLAGS)
        with self.assertRaises(LinkProofError):await self.monitor.arm(self.root,PROFILE,CONTROLLER,object())


class BootstrapTests(unittest.TestCase):
    def test_monitor_channel_only_and_capabilities_dropped_before_private_key_reads(self):
        stream=Socket();address=struct.pack('=HHH',31,65535,2);actions=[]
        # Real Linux MONITOR getname fails EBADFD despite successful bind.
        libc=SimpleNamespace(bind=mock.Mock(return_value=0),getsockname=mock.Mock(side_effect=OSError(77,'synthetic EBADFD')))
        capabilities={key:monitor.CAP_NET_RAW for key in ('CapEff','CapPrm','CapInh','CapAmb')}
        with mock.patch('healthdb.bangle_agent.protect_runtime'),mock.patch.object(monitor.os,'geteuid',return_value=1000,create=True),\
             mock.patch.object(monitor,'process_capabilities',return_value=(capabilities,'1')),\
             mock.patch.object(monitor.socket,'AF_BLUETOOTH',31,create=True),mock.patch.object(monitor.socket,'BTPROTO_HCI',1,create=True),\
             mock.patch.object(monitor.socket,'socket',return_value=stream) as opened,\
             mock.patch.object(monitor.ctypes,'CDLL',return_value=libc),\
             mock.patch.object(monitor,'drop_capabilities',side_effect=lambda:actions.append('dropped')),\
             mock.patch.object(monitor,'load_key_snapshot') as key:
            result=monitor.open_receive_only_monitor()
        key.assert_not_called();self.assertEqual(actions,['dropped'])
        opened.assert_called_once_with(31,socket.SOCK_RAW,1)
        self.assertEqual(libc.bind.call_args.args[1],address)
        libc.getsockname.assert_not_called()
        result.close();self.assertTrue(stream.closed)

    def test_kernel_socket_mismatch_or_bind_failure_closes_and_drops_capabilities(self):
        for stage in ('bind','family','type','protocol'):
            with self.subTest(stage=stage):
                stream=Socket();libc=SimpleNamespace(bind=mock.Mock(return_value=-1 if stage=='bind' else 0))
                real_get=stream.getsockopt
                def get(level,option,*args):
                    mismatch={'family':39,'type':socket.SO_TYPE,'protocol':38}.get(stage)
                    return -1 if option==mismatch else real_get(level,option,*args)
                capabilities={key:monitor.CAP_NET_RAW for key in ('CapEff','CapPrm','CapInh','CapAmb')}
                with mock.patch('healthdb.bangle_agent.protect_runtime'),mock.patch.object(monitor.os,'geteuid',return_value=1000,create=True),\
                     mock.patch.object(monitor,'process_capabilities',return_value=(capabilities,'1')),\
                     mock.patch.object(monitor.socket,'AF_BLUETOOTH',31,create=True),mock.patch.object(monitor.socket,'BTPROTO_HCI',1,create=True),\
                     mock.patch.object(monitor.socket,'socket',return_value=stream),mock.patch.object(stream,'getsockopt',side_effect=get),\
                     mock.patch.object(monitor.ctypes,'CDLL',return_value=libc),mock.patch.object(monitor,'drop_capabilities') as dropped,\
                     mock.patch.object(monitor,'load_key_snapshot') as key,self.assertRaises(LinkProofError):
                    monitor.open_receive_only_monitor()
                self.assertTrue(stream.closed);dropped.assert_called_once();key.assert_not_called()

    def test_capability_disposal_checks_all_four_zero_and_no_new_privileges(self):
        libc=SimpleNamespace(prctl=mock.Mock(return_value=0),capset=mock.Mock(return_value=0))
        with mock.patch.object(monitor.ctypes,'CDLL',return_value=libc),\
             mock.patch.object(monitor,'process_capabilities',return_value=({k:0 for k in ('CapEff','CapPrm','CapInh','CapAmb')},'1')):
            monitor.drop_capabilities()
        self.assertEqual(libc.capset.call_count,1)
        with mock.patch.object(monitor.ctypes,'CDLL',return_value=libc),\
             mock.patch.object(monitor,'process_capabilities',return_value=({'CapEff':1},'1')),self.assertRaises(LinkProofError):
            monitor.drop_capabilities()


if __name__=='__main__':unittest.main()
