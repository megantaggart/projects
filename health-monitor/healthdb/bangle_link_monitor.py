"""Receive-only HCI coverage for the explicit stored-LTK policy.

Open the monitor descriptor at process startup with CAP_NET_RAW, then discard
all process capabilities before private profile/key reads. All retained bytes
are filtered to the pinned adapter and flushed on NAS before proof decoding.
The public default collector does not use this module or gain a capability.
"""
import asyncio
import configparser
import ctypes
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import time
import uuid

from .bangle_link_proof import BondSnapshot, LinkProofError, StoredLtkLinkProof
from .gateway_paths import bluetooth_directory
from .storage import require_nas_path


MODE = 'stored-ltk-v1'
MONITOR_CHANNEL = 2
HCI_DEV_NONE = 65535
CAP_NET_RAW = 1 << 13
SO_MEMINFO = 55
MAX_DATAGRAM = 65541
MAX_DRAIN = 4096
MAX_BATCH = 65536
SNOOP_HEADER = struct.pack('>8sII', b'btsnoop\0', 1, 2001)
SNOOP_EPOCH = 0x00dcddb30f2f8000


def process_capabilities(path=Path('/proc/self/status')):
    values = dict(line.split(':', 1) for line in path.read_text().splitlines() if ':' in line)
    return {key: int(values[key].strip(), 16) for key in ('CapEff', 'CapPrm', 'CapInh', 'CapAmb')}, values.get('NoNewPrivs', '').strip()


def drop_capabilities():
    """Irreversibly discard inherited privileges before any private reads."""
    libc = ctypes.CDLL(None, use_errno=True)
    class Header(ctypes.Structure):
        _fields_ = [('version', ctypes.c_uint32), ('pid', ctypes.c_int)]
    class Data(ctypes.Structure):
        _fields_ = [('effective', ctypes.c_uint32), ('permitted', ctypes.c_uint32), ('inheritable', ctypes.c_uint32)]
    header, data = Header(0x20080522, 0), (Data * 2)()
    if libc.prctl(47, 4, 0, 0, 0) or libc.capset(ctypes.byref(header), ctypes.byref(data)) or libc.prctl(38, 1, 0, 0, 0):
        raise LinkProofError('Monitor capability disposal failed')
    capabilities, no_new_privileges = process_capabilities()
    if any(capabilities.values()) or no_new_privileges != '1':
        raise LinkProofError('Monitor process retained capabilities')


def open_receive_only_monitor():
    """Must run before loading the private profile, key, database or device data."""
    from .bangle_agent import protect_runtime
    protect_runtime()
    capabilities, _ = process_capabilities()
    if os.geteuid() <= 0 or not capabilities['CapEff'] & CAP_NET_RAW or any(value & ~CAP_NET_RAW for value in capabilities.values()):
        raise LinkProofError('Only the bounded startup monitor capability is permitted')
    stream = None
    try:
        stream = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
        # Linux requires HCI_DEV_NONE for this kernel receive-only channel.
        # It rejects sendmsg on MONITOR. No RAW/USER/CONTROL channel is opened.
        address = struct.pack('=HHH', socket.AF_BLUETOOTH, HCI_DEV_NONE, MONITOR_CHANNEL)
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.bind(stream.fileno(), address, len(address)):
            raise LinkProofError('Receive-only monitor binding failed')
        # Linux MONITOR requires HCI_DEV_NONE, so hci_sock_getname returns
        # EBADFD: it requires a controller-specific hdev which MONITOR lacks.
        # Successful bind to the exact constant sockaddr selects channel 2.
        # Independently check the kernel socket kind; never bind a sender.
        # Linux net/bluetooth/hci_sock.c: hci_sock_bind/getname/sendmsg.
        if (stream.getsockopt(socket.SOL_SOCKET, 39) != socket.AF_BLUETOOTH  # SO_DOMAIN
                or stream.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_RAW
                or stream.getsockopt(socket.SOL_SOCKET, 38) != socket.BTPROTO_HCI):  # SO_PROTOCOL
            raise LinkProofError('Receive-only monitor channel was not verified')
        stream.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1048576)
        stream.setblocking(False)
        drop_capabilities()
        return ReceiveOnlyMonitor(stream)
    except BaseException:
        if stream is not None:
            stream.close()
        # Binding failure must not leave a privileged process continuing.
        drop_capabilities()
        raise


def profile_fingerprint(profile):
    fields = ('device_id', 'address', 'adapter_controller_address', 'confirmed_firmware', 'confirmed_logger_version', 'security_proof_mode')
    if profile.get('security_proof_mode') != MODE:
        raise LinkProofError('Explicit stored-key policy is required')
    values = {key: profile.get(key) for key in fields}
    if any(not isinstance(value, str) or not value for value in values.values()):
        raise LinkProofError('Stored-key profile identity is incomplete')
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).digest()


def load_key_snapshot(root, profile, controller):
    """Read only the central-role authenticated 128-bit key on verified NAS."""
    from .bangle_capture import require_bluetooth_nas_storage
    require_bluetooth_nas_storage(root)
    if profile['adapter_controller_address'].casefold() != controller['address'].casefold() or not re.fullmatch(r'hci[0-9]+', controller['name']):
        raise LinkProofError('Stored-key controller identity differs')
    path = require_nas_path(bluetooth_directory(root) / controller['address'].upper() / profile['address'].upper() / 'info')
    if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode) or path.stat().st_size > 262144:
        raise LinkProofError('Stored-key source is not a bounded regular NAS file')
    with path.open('rb') as source:
        raw = source.read(262145)
    if len(raw) > 262144:
        raise LinkProofError('Stored-key source exceeds its bound')
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(raw.decode('utf-8'))
    key = config.get('LongTermKey', 'Key', fallback='')
    if (not re.fullmatch(r'[0-9a-fA-F]{32}', key) or config.get('LongTermKey', 'Authenticated', fallback='0') != '1'
            or config.get('LongTermKey', 'EncSize', fallback='0') != '16'):
        raise LinkProofError('Stored authenticated 128-bit key is unavailable')
    snapshot = BondSnapshot(int(controller['name'][3:]), profile['address'], bytes.fromhex(key), authenticated=True, enc_size=16)
    key_security_fingerprint(raw)
    return snapshot, raw


def key_security_fingerprint(raw):
    config=configparser.ConfigParser(interpolation=None);config.read_string(raw.decode('utf-8'))
    fields={name:config.get('LongTermKey',name,fallback='') for name in ('Key','Authenticated','EncSize','EDiv','Rand')}
    if (not re.fullmatch(r'[0-9a-fA-F]{32}',fields['Key']) or fields['Authenticated']!='1' or fields['EncSize']!='16'
            or not re.fullmatch(r'[0-9]{1,5}',fields['EDiv']) or int(fields['EDiv'])>65535
            or not re.fullmatch(r'[0-9]{1,20}',fields['Rand']) or int(fields['Rand'])>18446744073709551615):
        raise LinkProofError('Complete authenticated key security fields are required')
    values={'Key':fields['Key'].lower(),**{name:int(fields[name]) for name in ('Authenticated','EncSize','EDiv','Rand')}}
    return hashlib.sha256(json.dumps(values,sort_keys=True,separators=(',',':')).encode()).digest()


class ReceiveOnlyMonitor:
    """An already-open receive-only FD; this object exposes no send operation."""
    def __init__(self, stream):
        self._stream = stream
        self._active = None
        self._lock = asyncio.Lock()
        self._closed = False
        self._drops()  # Require readable kernel drop accounting.

    def _drops(self):
        raw = self._stream.getsockopt(socket.SOL_SOCKET, SO_MEMINFO, 36)
        if len(raw) != 36:
            raise LinkProofError('Monitor drop accounting is unavailable')
        return struct.unpack('=9I', raw)[8]

    def _receive(self):
        raw, _ancillary, flags, _address = self._stream.recvmsg(MAX_DATAGRAM, 0)
        if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or len(raw) < 6:
            raise LinkProofError('Monitor record was truncated')
        opcode, index, length = struct.unpack('<HHH', raw[:6])
        if length != len(raw) - 6:
            raise LinkProofError('Monitor record length differs')
        return opcode, index, raw[6:]

    async def discard_idle(self):
        """Bounded discard outside every proof; never consume an armed link.

        No discarded record is retained or decoded. A full budget means that
        another idle heartbeat should continue, not that a future proof failed.
        Arm still establishes its own fresh cutoff and drop baseline.
        """
        async with self._lock:
            if self._closed:
                raise LinkProofError('Idle monitor is closed')
            if self._active is not None:
                return False
            for _ in range(MAX_DRAIN):
                try:
                    self._stream.recvmsg(MAX_DATAGRAM,0)
                except BlockingIOError:
                    return True
            return False

    async def arm(self, root, profile, controller, client_connection):
        """Caller holds the operation lock and proves the target disconnected."""
        async with self._lock:
            if self._closed or self._active is not None:
                raise LinkProofError('Monitor cannot arm another active operation')
            # Discard pre-arm replay/old connection traffic. No old proof can be
            # adopted: the parser must see a new physical Connection Complete.
            for _ in range(MAX_DRAIN):
                try:
                    self._receive()
                except BlockingIOError:
                    break
            else:
                raise LinkProofError('Pre-arm monitor queue exceeds its bound')
            snapshot, original = load_key_snapshot(root, profile, controller)
            context = ArmedLinkProof(self, root, profile, controller, snapshot, original, client_connection, self._drops())
            # Key/receipt durability can be slow. Establish a second cutoff
            # after those writes, discarding any physical link that predated it.
            try:
                for _ in range(MAX_DRAIN):
                    try:self._receive()
                    except BlockingIOError:break
                else:raise LinkProofError('Post-setup monitor queue exceeds its bound')
                context._baseline_drops=self._drops()
                context._cutoff_monotonic_ns=time.monotonic_ns()
            except BaseException:
                context.revoke('overflow');context._file.close();raise
            self._active = context
            return context

    def close(self):
        if self._active is not None:
            self._active.revoke('monitor_ended')
        self._closed = True
        self._stream.close()


class ArmedLinkProof:
    """One fresh physical connection with durable proof and a private token."""
    def __init__(self, monitor, root, profile, controller, snapshot, original, token, drops):
        from .bangle_capture import save_json
        self.monitor, self.root, self.profile, self.controller = monitor, root, profile, controller
        self._snapshot, self._token, self._baseline_drops = snapshot, token, drops
        self._security_fields_hash=key_security_fingerprint(original)
        self._profile_hash = profile_fingerprint(profile)
        self._proof = StoredLtkLinkProof(snapshot, client_connection=token, profile_fingerprint=self._profile_hash)
        self._index = int(controller['name'][3:])
        self._validated_security = None
        self.directory = require_nas_path(Path(root) / 'devices' / 'bangle2' / 'link-proofs' / uuid.uuid4().hex)
        self.directory.mkdir(parents=True)
        self._file = require_nas_path(self.directory / 'monitor.btsnoop').open('xb')
        try:
            with require_nas_path(self.directory / 'original-key-info').open('xb') as output:
                output.write(original); output.flush(); os.fsync(output.fileno())
            if (self.directory / 'original-key-info').read_bytes() != original:
                raise OSError('NAS key snapshot readback differs')
            save_json(self.directory / 'arm.json', {'armed_monotonic_ns': time.monotonic_ns(), 'profile_fingerprint': self._profile_hash.hex(),
                'key_fingerprint': snapshot.key_fingerprint.hex(), 'controller': controller, 'mode': MODE, 'capabilities_dropped': True})
            self._durable_feed(SNOOP_HEADER)
        except BaseException:
            self._proof.revoke('nas_loss'); self._file.close(); raise

    def _durable_feed(self, raw):
        try:
            require_nas_path(self.directory / 'monitor.btsnoop')
            if self._file.write(raw)!=len(raw):
                raise OSError('NAS monitor write was incomplete')
            self._file.flush(); os.fsync(self._file.fileno())
            for offset in range(0, len(raw), MAX_BATCH):
                if not self._proof.feed(raw[offset:offset + MAX_BATCH]):
                    raise LinkProofError('Stored-key proof was revoked')
        except BaseException:
            self.revoke('nas_loss'); raise

    def revoke(self, reason='external'):
        self._proof.revoke(reason)

    def _drain_locked(self):
        if self.monitor._active is not self or self.monitor._closed:
            self.revoke('monitor_ended'); raise LinkProofError('Monitor coverage has ended')
        try:
                if self.monitor._drops() != self._baseline_drops:
                    self.revoke('drops'); raise LinkProofError('Monitor dropped a record')
                batch = bytearray()
                for _ in range(MAX_DRAIN):
                    try:
                        opcode, index, payload = self.monitor._receive()
                    except BlockingIOError:
                        if batch:
                            self._durable_feed(bytes(batch));batch.clear()
                            continue  # Repoll after fsync, before asserting proof.
                        if self.monitor._drops()!=self._baseline_drops:
                            self.revoke('drops');raise LinkProofError('Monitor dropped a record')
                        return
                    if index != self._index:
                        continue  # No foreign adapter bytes are persisted.
                    timestamp = int(time.time() * 1000000) + SNOOP_EPOCH
                    batch.extend(struct.pack('>IIIIQ', len(payload), len(payload), (index << 16) | opcode, 0, timestamp)); batch.extend(payload)
                    if len(batch) >= MAX_BATCH:
                        self._durable_feed(bytes(batch)); batch.clear()
                else:
                    self.revoke('overflow'); raise LinkProofError('Monitor drain exceeds its bound')
        except BaseException:
            self.revoke('external'); raise

    async def drain(self):
        """Process every queued revocation before authorizing any data or ACK."""
        async with self.monitor._lock:
            self._drain_locked()

    async def authorize(self, client, live_security):
        """Require fresh live flags; watch-side guards repeat them per request."""
        from .bluetooth_adapter import require_identity
        try:
            await require_identity(self.controller['name'], self.controller['address'])
            current, raw = load_key_snapshot(self.root, self.profile, self.controller)
            if not hmac.compare_digest(key_security_fingerprint(raw),self._security_fields_hash):
                raise LinkProofError('Stored-key security fields changed')
            require_nas_path(self.directory / 'monitor.btsnoop')
            arguments=dict(client_connection=client,profile_fingerprint=profile_fingerprint(self.profile),key_fingerprint=current.key_fingerprint,
                connected=client.is_connected is True and live_security.get('connected') is True,encrypted=live_security.get('encrypted'),
                mitm_protected=live_security.get('mitm_protected'),bonded=live_security.get('bonded'))
            async with self.monitor._lock:
                # No identity/NAS I/O, await or fsync occurs between this final
                # queue/drop check and the in-memory cryptographic assertion.
                self._drain_locked()
                result=self._proof.assert_usable(**arguments)
                self._validated_security=dict(live_security)
                return result
        except BaseException:
            self.revoke('identity_changed'); raise

    async def _checkpoint_buffered_chunk(self, client, live_security):
        """Check an unexecuted printable REPL fragment after full authorization.

        The installer alone uses this between first and terminating chunks.
        It repeats full identity/key I/O immediately before the only newline,
        and after the reply. Queued link revocations still become durable and
        are checked before every intermediate write.
        """
        if self._validated_security is None:
            raise LinkProofError('No full authorization precedes this buffered chunk')
        try:
            arguments=dict(client_connection=client,profile_fingerprint=profile_fingerprint(self.profile),
                key_fingerprint=self._snapshot.key_fingerprint,
                connected=client.is_connected is True and live_security.get('connected') is True,
                encrypted=live_security.get('encrypted'),mitm_protected=live_security.get('mitm_protected'),
                bonded=live_security.get('bonded'))
            async with self.monitor._lock:
                self._drain_locked()
                return self._proof.assert_usable(**arguments)
        except BaseException:
            self.revoke('external');raise

    def validate_security(self, live_security):
        """Structural info validation follows a freshly authorized RPC reply."""
        if self._validated_security is None:
            raise LinkProofError('No independent link authorization preceded this reply')
        return self._proof.assert_usable(client_connection=self._token, profile_fingerprint=profile_fingerprint(self.profile),
            key_fingerprint=self._snapshot.key_fingerprint, **{key:live_security.get(key) for key in ('connected','encrypted','mitm_protected','bonded')})

    async def wait_ready(self, *, timeout=15):
        if type(timeout) not in (int, float) or not 0 < timeout <= 15:
            raise LinkProofError('Initial proof wait exceeds its bound')
        deadline = time.monotonic() + timeout
        while True:
            await self.drain()
            status = self._proof.status()
            if status['revoked']:
                raise LinkProofError('Stored-key proof was revoked')
            if status['proof_ready']:
                return
            if time.monotonic() >= deadline:
                self.revoke('external'); raise LinkProofError('Stored-key encryption proof did not arrive')
            await asyncio.sleep(.05)

    async def close(self):
        from .bangle_capture import save_json
        try:
            self._proof.finish()
            save_json(self.directory / 'closed.json', self._proof.status())
        finally:
            self._file.close()
            if self.monitor._active is self:
                self.monitor._active = None
