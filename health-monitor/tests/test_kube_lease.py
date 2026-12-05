"""Synthetic coordination races/time/network failures; no cluster or credentials."""
import asyncio
import copy
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock
import urllib.error

from healthdb import kube_lease as lease


POD = '00000000-0000-0000-0000-000000000001'
OTHER = '00000000-0000-0000-0000-000000000002'


def document(holder='', **spec):
    return {'apiVersion': 'coordination.k8s.io/v1', 'kind': 'Lease',
            'metadata': {'name': 'synthetic-capture', 'namespace': 'synthetic-health', 'uid': 'synthetic-lease-object', 'resourceVersion': '1'},
            'spec': {'holderIdentity': holder, 'leaseDurationSeconds': 30, 'renewTime': '2099-01-01T00:00:00Z', **spec}}


class Clock:
    def __init__(self): self.value = 0
    def __call__(self): return self.value
    def advance(self, amount): self.value += amount


class API:
    def __init__(self, value=None):
        self.value = document() if value is None else value
        self.calls, self.get_hook, self.put_hook = [], None, None

    def request(self, method, body=None):
        self.calls.append((method, copy.deepcopy(body)))
        if method == 'GET':
            if self.get_hook: self.get_hook()
            return copy.deepcopy(self.value)
        if self.put_hook: self.put_hook()
        if body['metadata']['resourceVersion'] != self.value['metadata']['resourceVersion']:
            raise lease.LeaseConflict('Synthetic CAS conflict')
        self.value = copy.deepcopy(body)
        self.value['metadata']['resourceVersion'] = str(int(self.value['metadata']['resourceVersion']) + 1)
        return copy.deepcopy(self.value)


class OwnershipTests(unittest.TestCase):
    def make(self, value=None):
        clock, api = Clock(), API(value)
        return lease.LeaseOwner('synthetic-health', 'synthetic-capture', POD, api=api, clock=clock), api, clock

    def test_empty_precreated_lease_acquires_and_expires_before_server_duration(self):
        owner, api, clock = self.make()
        with self.assertRaises(lease.OwnershipLost): owner.assert_owner()
        self.assertTrue(owner.try_acquire()); self.assertTrue(owner.assert_owner())
        self.assertEqual([call[0] for call in api.calls], ['GET', 'PUT'])
        self.assertEqual(api.value['spec']['holderIdentity'], POD)
        clock.advance(24.99); self.assertTrue(owner.assert_owner())
        clock.advance(.01)
        with self.assertRaises(lease.OwnershipLost): owner.assert_owner()
        with self.assertRaises(lease.OwnershipLost): owner.try_acquire()

    def test_foreign_takeover_uses_unchanged_version_elapsed_time_not_renew_time(self):
        for timestamp in ('1900-01-01T00:00:00Z', '2099-01-01T00:00:00Z', 'not-a-wall-clock'):
            with self.subTest(timestamp=timestamp):
                owner, api, clock = self.make(document(OTHER, renewTime=timestamp))
                self.assertFalse(owner.try_acquire()); clock.advance(34.99)
                self.assertFalse(owner.try_acquire()); clock.advance(.01)
                self.assertTrue(owner.try_acquire()); self.assertEqual(api.value['spec']['holderIdentity'], POD)

    def test_foreign_version_changes_and_same_uid_restarted_process_reset_wait(self):
        owner, api, clock = self.make(document(POD))
        self.assertFalse(owner.try_acquire()); clock.advance(34)
        api.value['metadata']['resourceVersion'] = '2'
        self.assertFalse(owner.try_acquire()); clock.advance(34)
        self.assertFalse(owner.try_acquire()); clock.advance(1)
        self.assertTrue(owner.try_acquire())

    def test_failed_get_resets_foreign_observation_and_has_no_payload_error(self):
        owner, api, clock = self.make(document(OTHER))
        self.assertFalse(owner.try_acquire()); clock.advance(34)
        api.get_hook = lambda: (_ for _ in ()).throw(ValueError('SYNTHETIC_PRIVATE_PAYLOAD'))
        with self.assertRaises(lease.LeaseError) as error: owner.try_acquire()
        self.assertNotIn('SYNTHETIC_PRIVATE_PAYLOAD', str(error.exception))
        api.get_hook = None; clock.advance(1); self.assertFalse(owner.try_acquire())
        clock.advance(35); self.assertTrue(owner.try_acquire())

    def test_conflicting_cas_never_confers_authority(self):
        owner, api, _clock = self.make()
        def steal(): api.value['metadata']['resourceVersion'] = '2'; api.value['spec']['holderIdentity'] = OTHER
        api.put_hook = steal
        self.assertFalse(owner.try_acquire())
        with self.assertRaises(lease.OwnershipLost): owner.assert_owner()

    def test_renewal_requires_same_holder_duration_object_and_own_nonce(self):
        for changed in ('holder', 'duration', 'uid', 'nonce', 'conflict', 'network'):
            with self.subTest(changed=changed):
                owner, api, clock = self.make(); owner.try_acquire(); clock.advance(5)
                if changed == 'holder': api.value['spec']['holderIdentity'] = OTHER
                elif changed == 'duration': api.value['spec']['leaseDurationSeconds'] = 1
                elif changed == 'uid': api.value['metadata']['uid'] = 'synthetic-replaced-object'
                elif changed == 'nonce': api.value['metadata']['annotations'][lease.RENEWAL_ANNOTATION] = 'different-process'
                elif changed == 'conflict': api.put_hook = lambda: api.value['metadata'].update(resourceVersion='99')
                else: api.get_hook = lambda: (_ for _ in ()).throw(OSError('SYNTHETIC_PRIVATE_TOKEN'))
                self.assertFalse(owner.renew())
                with self.assertRaises(lease.OwnershipLost): owner.assert_owner()
                with self.assertRaises(lease.OwnershipLost): owner.try_acquire()

    def test_successful_renewal_extends_local_deadline_from_request_start(self):
        owner, _api, clock = self.make(); owner.try_acquire(); clock.advance(5)
        self.assertTrue(owner.renew()); clock.advance(24.99); owner.assert_owner(); clock.advance(.01)
        with self.assertRaises(lease.OwnershipLost): owner.assert_owner()

    def test_late_success_does_not_revive_expired_local_authority(self):
        owner, api, clock = self.make(); owner.try_acquire(); clock.advance(20)
        api.put_hook = lambda: clock.advance(6)
        self.assertFalse(owner.renew())
        with self.assertRaises(lease.OwnershipLost): owner.assert_owner()
        self.assertFalse(owner.renew())

    def test_slow_initial_write_never_confers_late_authority(self):
        owner, api, clock = self.make(); api.put_hook = lambda: clock.advance(25)
        with self.assertRaises(lease.OwnershipLost): owner.try_acquire()
        with self.assertRaises(lease.OwnershipLost): owner.assert_owner()

    def test_assert_owner_does_not_wait_for_blocked_network_renewal(self):
        owner, api, clock = self.make(); owner.try_acquire()
        entered, release, done = threading.Event(), threading.Event(), threading.Event()
        api.get_hook = lambda: (entered.set(), release.wait(2))
        renewal = threading.Thread(target=owner.renew); renewal.start(); self.assertTrue(entered.wait(1))
        clock.advance(25)
        def check():
            try:
                with self.assertRaises(lease.OwnershipLost): owner.assert_owner()
            finally: done.set()
        fence = threading.Thread(target=check); fence.start()
        try: self.assertTrue(done.wait(.5), 'Synchronous fence waited for network I/O')
        finally: release.set(); renewal.join(2); fence.join(2)
        self.assertFalse(renewal.is_alive()); self.assertFalse(fence.is_alive())

    def test_nonce_changes_even_when_utc_is_frozen(self):
        owner, api, clock = self.make()
        fixed = SimpleNamespace(isoformat=lambda **_kw: '2000-01-01T00:00:00.000000+00:00')
        with mock.patch.object(lease, 'datetime', SimpleNamespace(now=lambda _zone: fixed)):
            owner.try_acquire(); first = api.value['metadata']['annotations'][lease.RENEWAL_ANNOTATION]
            clock.advance(5); self.assertTrue(owner.renew())
        self.assertNotEqual(first, api.value['metadata']['annotations'][lease.RENEWAL_ANNOTATION])

    def test_invalid_elapsed_clock_fences_and_repr_has_no_identity(self):
        for value in (-1, float('nan'), float('inf')):
            owner, _api, clock = self.make(); owner.try_acquire(); clock.value = value
            with self.assertRaises(lease.OwnershipLost): owner.assert_owner()
        owner, _api, _clock = self.make(); self.assertNotIn(POD, repr(owner)); self.assertNotIn('synthetic-health', repr(owner))


class AsyncRenewalTests(unittest.IsolatedAsyncioTestCase):
    async def test_failure_and_cancellation_fence_owner(self):
        for cancelled in (False, True):
            owner, api, _clock = OwnershipTests().make(); owner.try_acquire()
            if not cancelled: api.get_hook = lambda: (_ for _ in ()).throw(OSError('synthetic outage'))
            entered = asyncio.Event()
            async def sleep(_seconds):
                entered.set()
                if cancelled: await asyncio.Future()
            with mock.patch.object(lease.asyncio, 'sleep', side_effect=sleep):
                task = asyncio.create_task(owner.maintain()); await entered.wait()
                if cancelled: task.cancel()
                with self.assertRaises(asyncio.CancelledError if cancelled else lease.OwnershipLost): await task
            with self.assertRaises(lease.OwnershipLost): owner.assert_owner()


class TransportTests(unittest.TestCase):
    def make(self):
        temporary = tempfile.TemporaryDirectory(prefix='synthetic-service-account-'); self.addCleanup(temporary.cleanup)
        path = Path(temporary.name); (path / 'token').write_text('SYNTHETIC_TOKEN'); (path / 'namespace').write_text('synthetic-health')
        response = mock.MagicMock(); response.__enter__.return_value = response; response.read.return_value = json.dumps(document()).encode()
        opener = mock.Mock(); opener.open.return_value = response
        with mock.patch.object(lease.ssl, 'create_default_context') as context, mock.patch.object(lease.urllib.request, 'build_opener', return_value=opener) as build:
            api = lease.LeaseAPI('synthetic-health', 'synthetic-capture', account=path, host='10.0.0.1', port=443)
        return api, path, opener, response, context, build

    def test_tls_ca_no_proxies_no_redirects_timeout_and_token_rotation(self):
        api, path, opener, _response, context, build = self.make()
        context.assert_called_once_with(cafile=str(path / 'ca.crt'))
        handlers = build.call_args.args
        self.assertTrue(any(isinstance(h, lease.urllib.request.ProxyHandler) and h.proxies == {} for h in handlers))
        self.assertTrue(any(isinstance(h, lease._NoRedirect) for h in handlers))
        api.request('GET'); first = opener.open.call_args.args[0]
        self.assertEqual(first.get_header('Authorization'), 'Bearer SYNTHETIC_TOKEN'); self.assertEqual(opener.open.call_args.kwargs['timeout'], 3)
        self.assertEqual(first.full_url, 'https://10.0.0.1:443/apis/coordination.k8s.io/v1/namespaces/synthetic-health/leases/synthetic-capture')
        (path / 'token').write_text('SYNTHETIC_ROTATED'); api.request('GET')
        self.assertEqual(opener.open.call_args.args[0].get_header('Authorization'), 'Bearer SYNTHETIC_ROTATED')
        self.assertIsNone(lease._NoRedirect().redirect_request(None, None, None, None, None, None))
        self.assertNotIn('SYNTHETIC', repr(api))

    def test_only_get_update_no_create_patch_or_delete(self):
        api, _path, opener, _response, _context, _build = self.make()
        for method in ('POST', 'PATCH', 'DELETE', 'LIST', 'WATCH'):
            with self.subTest(method=method), self.assertRaises(lease.LeaseError): api.request(method, {})
        opener.open.assert_not_called(); api.request('PUT', document())
        self.assertEqual(opener.open.call_args.args[0].get_method(), 'PUT')

    def test_conflict_and_network_errors_do_not_disclose_payload_or_token(self):
        api, _path, opener, _response, _context, _build = self.make()
        for error in (urllib.error.HTTPError('SYNTHETIC_PRIVATE_URL', 409, 'SYNTHETIC_TOKEN', {}, None),
                      urllib.error.HTTPError('SYNTHETIC_PRIVATE_URL', 401, 'SYNTHETIC_TOKEN', {}, None), OSError('SYNTHETIC_TOKEN')):
            opener.open.side_effect = error
            with self.assertRaises(lease.LeaseError) as caught: api.request('GET')
            self.assertNotIn('SYNTHETIC', str(caught.exception))
            self.assertEqual(isinstance(caught.exception, lease.LeaseConflict), isinstance(error, urllib.error.HTTPError) and error.code == 409)

    def test_oversized_invalid_response_and_header_injection_are_rejected(self):
        api, path, _opener, response, _context, _build = self.make()
        for raw in (b'x' * 65537, b'not json', b'[]'):
            response.read.return_value = raw
            with self.assertRaises(lease.LeaseError): api.request('GET')
        (path / 'token').write_text('SYNTHETIC\r\nAuthorization: injected')
        with self.assertRaises(lease.LeaseError): api.request('GET')


if __name__ == '__main__': unittest.main()
