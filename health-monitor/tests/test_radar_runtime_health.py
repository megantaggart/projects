"""Payload-free local probes and owner/progress readiness; no sensor or NAS."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,Mock,patch

from healthdb import radar_runtime as runtime
from healthdb.kube_lease import OwnershipLost


class ReadinessTests(unittest.IsolatedAsyncioTestCase):
    async def query(self,health,path):
        reader=SimpleNamespace(readline=AsyncMock(return_value=b'GET '+path+b' HTTP/1.1\r\n'))
        payload=[];writer=SimpleNamespace(write=payload.append,drain=AsyncMock(),close=Mock())
        await health.http(reader,writer);writer.close.assert_called_once();return b''.join(payload)

    async def test_readiness_requires_recent_progress_and_current_owner(self):
        health=runtime.Health();health.owner=SimpleNamespace(assert_owner=Mock(return_value=True))
        with patch.object(runtime,'elapsed_time',return_value=100):
            health.progress(state='connected',durable_reports=123)
            self.assertIn(b'200 OK',await self.query(health,b'/ready'))
        with patch.object(runtime,'elapsed_time',return_value=130):self.assertIn(b'503 Service Unavailable',await self.query(health,b'/ready'))
        health.owner.assert_owner.side_effect=OwnershipLost('SYNTHETIC_PRIVATE_ERROR')
        with patch.object(runtime,'elapsed_time',return_value=100):self.assertIn(b'503 Service Unavailable',await self.query(health,b'/ready'))

    async def test_probe_body_never_contains_state_counters_exception_or_request_payload(self):
        health=runtime.Health();health.owner=SimpleNamespace(assert_owner=Mock(side_effect=ValueError('SYNTHETIC_SECRET')))
        with patch.object(runtime,'elapsed_time',return_value=100):
            health.progress(state='SYNTHETIC_HEALTH_PAYLOAD',durable_reports=987654,minute_imports=7777)
            for route in (b'/ready',b'/healthz',b'/SYNTHETIC_TOKEN?heart=synthetic'):
                reply=await self.query(health,route);body=reply.split(b'\r\n\r\n',1)[1]
                self.assertIn(body,(b'{"status":"ok"}\n',b'{"status":"waiting"}\n'))
                for forbidden in (b'SYNTHETIC',b'987654',b'7777'):self.assertNotIn(forbidden,reply)

    def test_waiting_state_is_not_ready_even_with_lease(self):
        health=runtime.Health();health.owner=SimpleNamespace(assert_owner=Mock(return_value=True))
        with patch.object(runtime,'elapsed_time',return_value=100):
            for state in ('starting','waiting_lease','waiting_storage','connecting','reconnecting','waiting'):
                health.progress(state=state);self.assertFalse(health.ready())

    async def test_responsive_loop_does_not_conceal_stalled_worker_from_liveness(self):
        health=runtime.Health();health.owner=SimpleNamespace(assert_owner=Mock(return_value=True))
        with patch.object(runtime,'elapsed_time',return_value=100):health.progress(state='connected')
        with patch.object(runtime,'elapsed_time',return_value=219):self.assertIn(b'200 OK',await self.query(health,b'/healthz'))
        with patch.object(runtime,'elapsed_time',return_value=221):self.assertIn(b'503 Service Unavailable',await self.query(health,b'/healthz'))
        with patch.object(runtime,'elapsed_time',return_value=300):
            health.progress(state='waiting_lease');self.assertIn(b'200 OK',await self.query(health,b'/healthz'));self.assertFalse(health.ready())


if __name__=='__main__':unittest.main()
