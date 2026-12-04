"""Bounded, per-connection Linux-monitor proof of an existing authenticated LTK.

The caller starts monitoring before Connect, preserves bytes on NAS before feed,
and revokes on NAS/monitor loss. This module opens no files, sockets or devices.
Explicit stored-key mode is separate from the unchanged default link policy.
Formats: Linux v6.8 include/net/bluetooth/{hci,hci_mon}.h and BlueZ btsnoop
(version 1, Linux-monitor datalink 2001). No key or address is diagnostic output.
"""
from dataclasses import dataclass
import hashlib
import hmac
import re
import struct
import threading

MAX_PACKET = 65536
MAX_CHUNK = 65536
MAX_TOTAL = 64 * 1024 * 1024
MAX_RECORDS = 200000
MAX_L2CAP = 4096
_ADDRESS = re.compile(r'(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}')
_PIN_COMMANDS = {0x040B, 0x040C, 0x040D, 0x040E, 0x042B, 0x042C,
                 0x042D, 0x042E, 0x042F, 0x0430, 0x0433, 0x0434, 0x0445}
_PIN_EVENTS = {0x16, 0x17, 0x18, 0x31, 0x32, 0x33, 0x34, 0x35, 0x3B, 0x3C}


class LinkProofError(RuntimeError):
    """A deliberately value-free failure suitable for a fixed-status boundary."""


@dataclass(frozen=True, repr=False, slots=True, init=False)
class BondSnapshot:
    _adapter_index: int
    _watch_le: bytes
    _key: bytes
    _fingerprint: bytes

    def __init__(self, adapter_index, watch_address, key, *, authenticated, enc_size):
        if (type(adapter_index) is not int or not 0 <= adapter_index < 65535
                or type(watch_address) is not str or not _ADDRESS.fullmatch(watch_address)
                or type(key) is not bytes or len(key) != 16 or not any(key)
                or authenticated is not True or type(enc_size) is not int or enc_size != 16):
            raise LinkProofError('An authenticated 128-bit bond snapshot is required')
        object.__setattr__(self, '_adapter_index', adapter_index)
        object.__setattr__(self, '_watch_le', bytes.fromhex(watch_address.replace(':', ''))[::-1])
        object.__setattr__(self, '_key', bytes(key))
        object.__setattr__(self, '_fingerprint', hashlib.sha256(key).digest())

    @property
    def key_fingerprint(self):
        """Private receipt value; callers must keep it off public diagnostics."""
        return self._fingerprint

    def __repr__(self):
        return 'BondSnapshot(<redacted>)'


class StoredLtkLinkProof:
    """Arm once before Connect. Any loss/reconnect permanently revokes this object.

    A new physical connection needs a new snapshot, token and proof object. The
    opaque token is compared by identity, not equality. feed/status/assert calls
    are serialized internally; the runtime must also serialize NAS durability
    with feed and revoke immediately when its transport or durable sink fails.
    """

    def __init__(self, snapshot, *, client_connection, profile_fingerprint):
        if (not isinstance(snapshot, BondSnapshot) or client_connection is None
                or type(profile_fingerprint) is not bytes or len(profile_fingerprint) != 32):
            raise LinkProofError('A scoped connection proof is required')
        self._snapshot = snapshot
        self._client = client_connection
        self._profile = profile_fingerprint
        self._lock = threading.RLock()
        self._buffer = bytearray()
        self._header = False
        self._total = self._records = self._generation = 0
        self._handle = None
        self._key_seen = self._encryption_seen = self._active = False
        self._pairing_seen = self._revoked = False
        self._reason = None
        self._acl = {}

    def __repr__(self):
        return 'StoredLtkLinkProof(<redacted>)'

    @property
    def connection_generation(self):
        with self._lock:
            return self._generation

    def revoke(self, reason='external'):
        """No caller-supplied diagnostic text is retained."""
        with self._lock:
            if not self._revoked:
                allowed = {'nas_loss', 'monitor_ended', 'overflow', 'truncated', 'drops',
                           'malformed', 'reconnect', 'disconnected', 'adapter_changed',
                           'key_mismatch', 'pairing', 'encryption_failed', 'identity_changed',
                           'flags_changed', 'external'}
                self._reason = reason if type(reason) is str and reason in allowed else 'external'
            self._revoked = True
            self._active = False
            self._buffer.clear()
            self._acl.clear()

    def finish(self):
        """Even clean EOF ends live coverage; partial records are also truncation."""
        with self._lock:
            self.revoke('truncated' if self._buffer or self._acl or not self._header else 'monitor_ended')

    def _ready(self):
        return (self._header and self._generation == 1 and self._handle is not None
                and self._key_seen and self._encryption_seen and self._active
                and not self._revoked and not self._buffer and not self._acl)

    def status(self):
        with self._lock:
            return {'connection_seen': self._generation != 0,
                    'identity_matches': self._handle is not None and not self._revoked,
                    'stored_key_seen': self._key_seen, 'encryption_seen': self._encryption_seen,
                    'pairing_seen': self._pairing_seen, 'revoked': self._revoked,
                    'stream_complete': self._header and not self._buffer and not self._acl and not self._revoked,
                    'proof_ready': bool(self._ready())}

    def assert_usable(self, *, client_connection, profile_fingerprint, key_fingerprint,
                      connected, encrypted, mitm_protected, bonded):
        """Bonded is diagnostic only in this explicit mode; three live flags gate it."""
        with self._lock:
            identity = (client_connection is self._client
                        and type(profile_fingerprint) is bytes
                        and hmac.compare_digest(profile_fingerprint, self._profile)
                        and type(key_fingerprint) is bytes
                        and hmac.compare_digest(key_fingerprint, self._snapshot.key_fingerprint))
            if not identity:
                self.revoke('identity_changed')
            if (connected is not True or encrypted is not True or mitm_protected is not True
                    or type(bonded) is not bool):
                self.revoke('flags_changed')
            if not identity or not self._ready():
                raise LinkProofError('Stored-key link proof is unavailable')
            return True

    def feed(self, data):
        """Consume already-durable bytes; return False on permanent revocation."""
        with self._lock:
            if self._revoked:
                return False
            if type(data) is not bytes or len(data) > MAX_CHUNK or self._total + len(data) > MAX_TOTAL:
                self.revoke('overflow')
                return False
            self._total += len(data)
            self._buffer.extend(data)
            try:
                if not self._header:
                    if len(self._buffer) < 16:
                        return True
                    magic, version, link = struct.unpack('>8sII', self._buffer[:16])
                    if magic != b'btsnoop\0' or version != 1 or link != 2001:
                        raise ValueError
                    del self._buffer[:16]
                    self._header = True
                while len(self._buffer) >= 24 and not self._revoked:
                    original, included, flags, drops, _ = struct.unpack('>IIIIQ', self._buffer[:24])
                    if drops:
                        self.revoke('drops')
                        break
                    if original != included:
                        self.revoke('truncated')
                        break
                    if not 0 <= included <= MAX_PACKET:
                        self.revoke('overflow')
                        break
                    if len(self._buffer) < 24 + included:
                        break
                    packet = bytes(self._buffer[24:24 + included])
                    del self._buffer[:24 + included]
                    self._records += 1
                    if self._records > MAX_RECORDS:
                        self.revoke('overflow')
                        break
                    if flags >> 16 == self._snapshot._adapter_index:
                        self._record(flags & 0xFFFF, packet)
                if len(self._buffer) > MAX_PACKET + 24:
                    self.revoke('overflow')
            except (ValueError, struct.error, IndexError):
                self.revoke('malformed')
            return not self._revoked

    def _record(self, kind, packet):
        if kind in (1, 9) or (kind == 0 and self._generation):
            self.revoke('adapter_changed')
        elif kind == 2:
            if len(packet) < 3 or packet[2] != len(packet) - 3:
                raise ValueError
            opcode = struct.unpack_from('<H', packet)[0]
            parameters = packet[3:]
            if opcode == 0x0C03:
                self.revoke('adapter_changed')
            elif opcode in _PIN_COMMANDS:
                if len(parameters) < 6:
                    raise ValueError
                if parameters[:6] == self._snapshot._watch_le:
                    self._pairing_seen = True
                    self.revoke('pairing')
            elif opcode in (0x2019, 0x201A, 0x201B, 0x0411):
                if len(parameters) < 2:
                    raise ValueError
                handle = struct.unpack_from('<H', parameters)[0]
                if self._handle is not None and handle == self._handle:
                    if opcode != 0x2019 or len(parameters) != 28:
                        self.revoke('pairing')
                    elif not hmac.compare_digest(parameters[12:28], self._snapshot._key):
                        self.revoke('key_mismatch')
                    else:
                        self._key_seen = True
                        self._active = False
        elif kind == 3:
            if len(packet) < 2 or packet[1] != len(packet) - 2:
                raise ValueError
            self._event(packet[0], packet[2:])
        elif kind in (4, 5):
            self._acl_packet(kind, packet)

    def _event(self, event, parameters):
        if event == 0x3E and not parameters:
            raise ValueError
        if event == 0x10:
            self.revoke('adapter_changed')
        elif event == 0x3E and parameters and parameters[0] in (1, 10):
            expected = 19 if parameters[0] == 1 else 31
            if len(parameters) != expected:
                raise ValueError
            handle = struct.unpack_from('<H', parameters, 2)[0]
            target = parameters[6:12] == self._snapshot._watch_le
            if self._handle is not None and handle == self._handle:
                self.revoke('reconnect')
            elif target:
                if self._generation or parameters[1] != 0 or parameters[4] != 0 or parameters[5] > 3 or handle > 0x0EFF:
                    self.revoke('reconnect')
                else:
                    self._generation = 1
                    self._handle = handle
        elif event in (0x08, 0x59):
            if len(parameters) != (4 if event == 0x08 else 5):
                raise ValueError
            handle = struct.unpack_from('<H', parameters, 1)[0]
            if self._handle is not None and handle == self._handle:
                if (parameters[0] != 0 or parameters[3] != 1 or not self._key_seen
                        or (event == 0x59 and parameters[4] != 16)):
                    self.revoke('encryption_failed')
                else:
                    self._encryption_seen = self._active = True
        elif event == 0x5A:
            # Newer enhanced-encryption modes require a separate proof policy.
            if len(parameters) < 3:
                raise ValueError
            if self._handle is not None and struct.unpack_from('<H', parameters, 1)[0] == self._handle:
                self.revoke('encryption_failed')
        elif event in (0x05, 0x30):
            if len(parameters) != (4 if event == 0x05 else 3):
                raise ValueError
            if self._handle is not None and struct.unpack_from('<H', parameters, 1)[0] == self._handle:
                self.revoke('disconnected' if event == 0x05 else 'encryption_failed')
        elif event == 0x0F:
            if len(parameters) != 4:
                raise ValueError
            if struct.unpack_from('<H', parameters, 2)[0] == 0x2019 and parameters[0] != 0 and self._key_seen:
                self.revoke('encryption_failed')
        elif event in _PIN_EVENTS or event == 0x36:
            start = 1 if event == 0x36 else 0
            if len(parameters) < start + 6:
                raise ValueError
            if parameters[start:start + 6] == self._snapshot._watch_le:
                self._pairing_seen = True
                self.revoke('pairing')

    def _acl_packet(self, kind, packet):
        if len(packet) < 4:
            raise ValueError
        encoded, length = struct.unpack_from('<HH', packet)
        if length != len(packet) - 4:
            raise ValueError
        if self._handle is None or encoded & 0x0FFF != self._handle:
            return
        if encoded >> 14:
            raise ValueError
        boundary = (encoded >> 12) & 3
        if boundary == 1:
            if kind not in self._acl:
                raise ValueError
            data = self._acl[kind]
            data.extend(packet[4:])
        else:
            if kind in self._acl:
                raise ValueError
            data = self._acl[kind] = bytearray(packet[4:])
        if len(data) > MAX_L2CAP + 4:
            self.revoke('overflow')
            return
        if len(data) < 4:
            if boundary == 3:
                raise ValueError
            return
        payload_length, cid = struct.unpack_from('<HH', data)
        expected = payload_length + 4
        if expected > MAX_L2CAP + 4 or len(data) > expected:
            raise ValueError
        if cid == 6 and payload_length == 0:
            raise ValueError
        if cid == 6 and len(data) >= 5:
            # Security Request can reuse a bond; every pairing/key/PIN exchange
            # and unknown SMP opcode is outside this mode, even if fragmented.
            if data[4] != 0x0B:
                self._pairing_seen = True
                self.revoke('pairing')
                return
            if payload_length != 2:
                raise ValueError
        if len(data) == expected:
            self._acl.pop(kind)
        elif boundary == 3:
            raise ValueError
