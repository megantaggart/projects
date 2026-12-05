"""Small precreated-Lease fence; the collector must also hold its NAS flock.

Only GET/PUT are used. Foreign ownership expires by observing an unchanged
resourceVersion with a local elapsed clock, never by trusting renewTime. Local
authority ends early and cannot revive after a failed/late renewal. This is not
a replacement for the collector's lifetime NAS lock or its per-write fence.
"""
import asyncio
import copy
from datetime import datetime, timezone
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid


SERVICE_ACCOUNT = Path('/var/run/secrets/kubernetes.io/serviceaccount')
MAX_RESPONSE = 65536
RENEWAL_ANNOTATION = 'health-monitor.local/lease-renewal'


class LeaseError(RuntimeError):
    """Fixed, payload-free Kubernetes coordination error."""


class LeaseConflict(LeaseError):
    pass


class OwnershipLost(LeaseError):
    pass


def elapsed_time():
    # Linux BOOTTIME includes suspend, so a waking owner cannot retain authority.
    return time.clock_gettime(time.CLOCK_BOOTTIME) if hasattr(time, 'CLOCK_BOOTTIME') else time.monotonic()


def _name(value, maximum):
    if (not isinstance(value, str) or len(value) > maximum or maximum == 63 and '.' in value
            or any(len(part) > 63 or not re.fullmatch(r'[a-z0-9](?:[-a-z0-9]*[a-z0-9])?', part) for part in value.split('.'))):
        raise LeaseError('Valid Kubernetes Lease coordinates are required')
    return value


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


class LeaseAPI:
    """TLS-validated, proxy-free transport for exactly one namespaced Lease."""
    def __init__(self, namespace, name, *, host=None, port=None, account=SERVICE_ACCOUNT, timeout=3):
        namespace, name = _name(namespace, 63), _name(name, 253)
        host = os.environ.get('KUBERNETES_SERVICE_HOST', '') if host is None else host
        port = str(os.environ.get('KUBERNETES_SERVICE_PORT_HTTPS', '443') if port is None else port)
        try:
            address = ipaddress.ip_address(host)
            host = '[' + str(address) + ']' if address.version == 6 else str(address)
        except ValueError:
            if not isinstance(host, str) or not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?', host):
                raise LeaseError('A valid Kubernetes API host is required') from None
        if not port.isdigit() or not 1 <= int(port) <= 65535 or type(timeout) not in (int, float) or not 0 < timeout <= 5:
            raise LeaseError('A bounded Kubernetes API timeout and port are required')
        self._account, self._timeout = Path(account), timeout
        self._url = 'https://' + host + ':' + port + '/apis/coordination.k8s.io/v1/namespaces/' + namespace + '/leases/' + name
        try:
            context = ssl.create_default_context(cafile=str(self._account / 'ca.crt'))
            self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context), _NoRedirect())
        except Exception:
            raise LeaseError('Kubernetes service-account TLS setup failed') from None

    def __repr__(self):
        return 'LeaseAPI(<redacted>)'

    def request(self, method, document=None):
        if method not in ('GET', 'PUT') or (method == 'GET') != (document is None):
            raise LeaseError('Only Lease get and update are permitted')
        try:
            # Projected service-account credentials rotate; never cache a token.
            with (self._account / 'token').open('r', encoding='ascii') as source:
                token = source.read(65537).strip()
            if not 1 <= len(token) <= 65536 or not re.fullmatch(r'[A-Za-z0-9._~-]+', token):
                raise LeaseError('Kubernetes service-account credential is invalid')
            body = None if document is None else json.dumps(document, allow_nan=False, separators=(',', ':')).encode()
            if body is not None and len(body) > MAX_RESPONSE:
                raise LeaseError('Kubernetes Lease update exceeds its bound')
            request = urllib.request.Request(self._url, data=body, method=method,
                headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json', 'Content-Type': 'application/json'})
            with self._opener.open(request, timeout=self._timeout) as response:
                raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise LeaseError('Kubernetes Lease response exceeds its bound')
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise LeaseError('Kubernetes Lease response is invalid')
            return result
        except urllib.error.HTTPError as error:
            if error.code == 409:
                raise LeaseConflict('Kubernetes Lease update conflicted') from None
            raise LeaseError('Kubernetes Lease request was rejected') from None
        except LeaseError:
            raise
        except Exception:
            raise LeaseError('Kubernetes Lease request failed') from None


class LeaseOwner:
    def __init__(self, namespace, name, holder_pod_uid, *, api, duration=30, margin=5, grace=5, renew_interval=5, clock=elapsed_time):
        self.namespace, self.name = _name(namespace, 63), _name(name, 253)
        if not isinstance(holder_pod_uid, str) or not re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', holder_pod_uid):
            raise LeaseError('The collector Pod UID is required as Lease holder')
        if type(duration) is not int or not 10 <= duration <= 30 or type(margin) not in (int, float) or not 1 <= margin < duration / 2 or type(grace) not in (int, float) or not 1 <= grace <= 30 or type(renew_interval) not in (int, float) or not 0 < renew_interval <= (duration - margin) / 3:
            raise LeaseError('Bounded Lease timing is required')
        self._holder, self._api = holder_pod_uid, api
        self._duration, self._margin, self._grace = duration, margin, grace
        self._renew_interval, self._clock = renew_interval, clock
        self._state, self._io = threading.Lock(), threading.Lock()
        self._deadline = None
        self._lost, self._uid, self._observed, self._last_time = False, None, None, None
        self._owned_nonce = None

    def __repr__(self):
        return 'LeaseOwner(<redacted>)'

    @classmethod
    def from_service_account(cls, name, holder_pod_uid=None, namespace=None, *, account=SERVICE_ACCOUNT):
        try:
            namespace = namespace or (Path(account) / 'namespace').read_text(encoding='ascii').strip()
            holder_pod_uid = holder_pod_uid or os.environ.get('POD_UID')
            api = LeaseAPI(namespace, name, account=account)
            return cls(namespace, name, holder_pod_uid, api=api)
        except LeaseError:
            raise
        except Exception:
            raise LeaseError('Kubernetes service-account initialization failed') from None

    def _now(self):
        # Caller holds only the short state lock, never the network-I/O lock.
        value = self._clock()
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0 or self._last_time is not None and value < self._last_time:
            self._lost = True
            raise OwnershipLost('Kubernetes Lease elapsed clock is invalid')
        self._last_time = value
        return value

    def assert_owner(self):
        """Synchronous fence; no HTTP or network-lock wait occurs here."""
        with self._state:
            now = self._now()
            if self._lost or self._deadline is None or now >= self._deadline:
                if self._deadline is not None:
                    self._lost = True
                raise OwnershipLost('Kubernetes Lease ownership is not held')
        return True

    def fence(self):
        with self._state:
            self._lost = True

    def _checked(self, document):
        try:
            metadata, spec = document['metadata'], document.get('spec', {})
            if not isinstance(metadata, dict) or not isinstance(spec, dict) or not isinstance(metadata.get('annotations', {}), dict):
                raise ValueError
            uid, version = metadata['uid'], metadata['resourceVersion']
            holder, duration = spec.get('holderIdentity') or '', spec.get('leaseDurationSeconds', self._duration)
            if document.get('apiVersion') != 'coordination.k8s.io/v1' or document.get('kind') != 'Lease' or metadata.get('name') != self.name or metadata.get('namespace') != self.namespace or not isinstance(uid, str) or not uid or not isinstance(version, str) or not 1 <= len(version) <= 256 or not isinstance(holder, str) or len(holder) > 128 or type(duration) is not int or not 1 <= duration <= 3600 or spec.get('strategy') or spec.get('preferredHolder'):
                raise ValueError
            if self._uid is not None and uid != self._uid:
                raise ValueError
            self._uid = uid
            return version, holder, duration
        except (KeyError, TypeError, ValueError, AttributeError):
            raise LeaseError('The precreated Kubernetes Lease is invalid or replaced') from None

    def _write(self, document, *, acquiring):
        version, holder, _duration = self._checked(document)
        updated = copy.deepcopy(document)
        now = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
        nonce = uuid.uuid4().hex  # Makes every update change RV even if UTC stalls.
        updated['metadata'].setdefault('annotations', {})[RENEWAL_ANNOTATION] = nonce
        spec = updated.setdefault('spec', {})
        spec.update(holderIdentity=self._holder, leaseDurationSeconds=self._duration, renewTime=now)
        if acquiring:
            transitions = spec.get('leaseTransitions', 0)
            if type(transitions) is not int or not 0 <= transitions < 2147483647:
                raise LeaseError('Kubernetes Lease transition count is invalid')
            spec.update(acquireTime=now, leaseTransitions=transitions + int(holder != self._holder))
        with self._state:
            started = self._now()
            if self._lost or not acquiring and (self._deadline is None or started >= self._deadline):
                self._lost = True
                raise OwnershipLost('Kubernetes Lease update started without ownership')
        answer = self._api.request('PUT', updated)
        new_version, new_holder, new_duration = self._checked(answer)
        with self._state:
            finished = self._now()
            if self._lost or not acquiring and (self._deadline is None or finished >= self._deadline) or finished >= started + self._duration - self._margin or new_version == version or new_holder != self._holder or new_duration != self._duration or answer['metadata'].get('annotations', {}).get(RENEWAL_ANNOTATION) != nonce:
                self._lost = True
                raise OwnershipLost('Kubernetes Lease update did not preserve timely ownership')
            self._deadline = started + self._duration - self._margin
            self._owned_nonce = nonce
            self._observed = None
        return True

    def try_acquire(self):
        with self._io:
            with self._state:
                if self._lost:
                    raise OwnershipLost('Kubernetes Lease owner is fenced')
                owned = self._deadline is not None
            if owned:
                return self.assert_owner()
            try:
                document = self._api.request('GET')
                version, holder, duration = self._checked(document)
                with self._state:
                    now = self._now()
                    # Same Pod UID after a process restart is not local authority.
                    if holder:
                        identity = (version, holder, duration)
                        if self._observed is None or self._observed[0] != identity:
                            self._observed = (identity, now)
                            return False
                        if now - self._observed[1] < duration + self._grace:
                            return False
                return self._write(document, acquiring=True)
            except LeaseConflict:
                self._observed = None
                return False
            except LeaseError:
                self._observed = None
                raise
            except Exception:
                self._observed = None
                raise LeaseError('Kubernetes Lease acquisition failed') from None

    def renew(self):
        with self._io:
            try:
                self.assert_owner()
                document = self._api.request('GET')
                _version, holder, duration = self._checked(document)
                self.assert_owner()
                if holder != self._holder or duration != self._duration or document['metadata'].get('annotations', {}).get(RENEWAL_ANNOTATION) != self._owned_nonce:
                    raise OwnershipLost('Kubernetes Lease holder changed')
                return self._write(document, acquiring=False)
            except Exception:
                self.fence()
                return False

    async def maintain(self):
        """Run after acquisition; cancellation/loss permanently fences this owner."""
        try:
            self.assert_owner()
            while True:
                await asyncio.sleep(self._renew_interval)
                self.assert_owner()
                if not await asyncio.to_thread(self.renew):
                    raise OwnershipLost('Kubernetes Lease renewal failed')
        finally:
            self.fence()
