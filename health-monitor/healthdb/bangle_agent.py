"""Short-lived, exact-watch passkey dispatch for authenticated BlueZ connects.

BlueZ uses its default agent for Connect-triggered security. The temporary
default below rejects every foreign device and unauthenticated association;
unregistering/disconnecting restores BlueZ's preceding agent. BlueZ may enable
pairability while the default agent is registered and restores its policy when
it is released. This helper never explicitly changes adapter settings, calls
Pair, or substitutes for live UART security proof.
"""

import asyncio
from contextlib import asynccontextmanager, contextmanager, suppress
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import uuid

from .bluetooth_adapter import adapter_name, require_identity
from .gateway_paths import bluetooth_directory, gateway_name
from .storage import require_nas_path


ADDRESS = re.compile(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}")
STORED_KEY_MODE = 'stored-ltk-v1'


def security_mode(profile):
    mode = profile.get('security_proof_mode', 'bonded')
    if mode not in ('bonded', STORED_KEY_MODE):
        raise ValueError('Unrecognised watch security proof mode')
    return mode


def validate_link_security(state, profile, link_proof=None):
    if not isinstance(state, dict):
        raise ValueError('Explicit live link security is required')
    if security_mode(profile) == 'bonded':
        if any(state.get(key) is not True for key in ('connected','encrypted','mitm_protected','bonded')):
            raise ValueError('All four authenticated live flags are required')
    else:
        from .bangle_link_monitor import ArmedLinkProof
        if not isinstance(link_proof, ArmedLinkProof):
            raise ValueError('Independent current stored-key proof is required')
        link_proof.validate_security(state)


async def wait_authenticated(probe, profile, directory, *, timeout=15, interval=0.2, link_proof=None, client=None):
    """Wait only for live metadata proof while the caller keeps its agent active.

    A cached host bond is insufficient. No watch file/reading/clock operation is
    permitted by this helper; a wrong identity fails immediately, and all four
    flags must become exactly True before its caller can proceed.
    """
    from .bangle_capture import save_json
    if (type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 15
            or type(interval) not in (int, float) or not math.isfinite(interval) or not 0 <= interval <= 1):
        raise ValueError("Initial security wait exceeds its fixed bounds")
    directory = require_nas_path(Path(directory))
    directory.mkdir(parents=True, exist_ok=True)
    states = []

    async def prove():
        while True:
            state = await probe()
            if not isinstance(state, dict):
                raise ValueError("Invalid live security metadata")
            states.append(state)
            save_json(directory / "live-security.json", {"states": states, "verified": False})
            if state.get("board") != "BANGLEJS2" or state.get("firmware") != profile["confirmed_firmware"]:
                raise ValueError("Actual watch model or firmware differs from its confirmed identity")
            if any(state.get(key) is not True for key in ("connected", "encrypted", "mitm_protected")):
                raise ValueError("A connected encrypted MITM link is required before waiting for bonding")
            if type(state.get("bonded")) is not bool:
                raise ValueError("Live bonded proof must be explicit boolean metadata")
            if security_mode(profile) == STORED_KEY_MODE:
                from .bangle_link_monitor import ArmedLinkProof
                if not isinstance(link_proof, ArmedLinkProof) or client is None:
                    raise ValueError('Independent current stored-key proof is required')
                await link_proof.wait_ready(timeout=timeout)
                await link_proof.authorize(client, state)
                save_json(directory / 'live-security.json', {'states':states,'verified':True,'security_proof_mode':STORED_KEY_MODE})
                return state
            if all(state.get(key) is True for key in ("connected", "encrypted", "mitm_protected", "bonded")):
                save_json(directory / "live-security.json", {"states": states, "verified": True})
                return state
            if len(states) >= 32:
                raise ValueError("Live security did not settle within the metadata bounds")
            await asyncio.sleep(interval)

    try:
        return await asyncio.wait_for(prove(), timeout)
    except asyncio.TimeoutError as error:
        save_json(directory / "live-security.json", {"states": states, "verified": False, "timed_out": True})
        raise ValueError("All four authenticated live flags were not established") from error


def protect_runtime():
    """Private credentials are read only in an ordinary zero-swap Linux unit."""
    if not sys.platform.startswith("linux") or os.geteuid() <= 0:
        raise RuntimeError("A protected ordinary-user Bluetooth runtime is required")
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(4, 0, 0, 0, 0) or libc.prctl(3, 0, 0, 0, 0):
        raise RuntimeError("Bluetooth runtime remains dumpable")
    relative = next(line.split(":", 2)[2] for line in Path("/proc/self/cgroup").read_text().splitlines()
                    if line.startswith("0::"))
    group = Path("/sys/fs/cgroup") / relative.lstrip("/")
    if (not group.resolve().is_relative_to(Path("/sys/fs/cgroup"))
            or (group / "memory.swap.max").read_text().strip() != "0"
            or (group / "memory.swap.current").read_text().strip() != "0"):
        raise RuntimeError("Bluetooth runtime swap is not disabled")


def private_runtime_directory():
    parent = Path("/run/user") / str(os.geteuid())
    info = parent.stat()
    if (parent.resolve() != parent or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) & 0o077):
        raise RuntimeError("The private user runtime directory is unavailable")
    return parent


@contextmanager
def scoped_lock(prefix):
    import fcntl
    gateway = gateway_name()
    if not gateway:
        raise ValueError("A scoped Bluetooth gateway is required")
    path = private_runtime_directory() / (prefix + gateway + ".lock")
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        lock_info = os.fstat(descriptor)
        if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != os.geteuid():
            raise RuntimeError("Unsafe Bluetooth agent lock")
        os.fchmod(descriptor, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)


def agent_lock():
    """Separate from the operation lock, which its caller may already own."""
    return scoped_lock("health-bangle-agent-")


def watch_operation_lock():
    """One complete watch UART operation across installer, capture and sync."""
    return scoped_lock("health-radio-operation-")


def checked_security(root, profile, controller):
    from .bangle_capture import bond_saved_on_nas, require_bluetooth_nas_storage
    require_bluetooth_nas_storage(root)
    if (profile.get("model") != "Bangle.js 2" or profile.get("model_confirmed") is not True
            or not isinstance(profile.get("confirmed_firmware"), str) or not profile["confirmed_firmware"]
            or any(not isinstance(value, str) or not ADDRESS.fullmatch(value) for value in
                   (profile.get("address"), profile.get("adapter_controller_address"), controller.get("address")))
            or profile["adapter_controller_address"].casefold() != controller["address"].casefold()):
        raise ValueError("The confirmed watch and selected stable controller are required")
    adapter_name(controller.get("name"))
    if not bond_saved_on_nas(root, profile["address"], controller["address"]):
        raise ValueError("The selected controller lacks the watch's authenticated NAS bond")
    security = json.loads(require_nas_path(Path(root) / "devices" / "bangle2" / "install-security.json").read_text())
    if (not isinstance(security, dict) or security.get("physical_passkey_configured") is not True
            or security.get("programmable_enabled_confirmed") is not True
            or not isinstance(security.get("passkey"), str) or not re.fullmatch(r"[0-9]{6}", security["passkey"])):
        raise ValueError("A physically configured NAS passkey is required for authenticated reconnect")
    return security


def preserve_bond(root, profile, controller):
    """Keep exact target bond/cache bytes on NAS before security negotiation."""
    source = require_nas_path(bluetooth_directory(root) / controller["address"].upper() / profile["address"].upper())
    paths = [path for path in source.rglob("*") if path.is_file()]
    cache = require_nas_path(source.parent / "cache" / profile["address"].upper())
    if cache.is_file():
        paths.append(cache)
    if not 1 <= len(paths) <= 64:
        raise ValueError("Selected bond backup exceeds file bounds")
    originals, total = {}, 0
    for path in paths:
        if path.is_symlink():
            raise ValueError("A redirected bond file cannot be backed up")
        raw = require_nas_path(path).read_bytes()
        total += len(raw)
        if len(raw) > 262144 or total > 1048576:
            raise ValueError("Selected bond backup exceeds byte bounds")
        name = path.relative_to(source).as_posix() if path.is_relative_to(source) else "cache/" + path.name
        originals[name] = raw
    manifest = {"controller": controller["address"], "watch": profile["address"],
                "files": {name: hashlib.sha256(raw).hexdigest() for name, raw in originals.items()}}
    version = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    destination = require_nas_path(Path(root) / "devices" / "bangle2" / "bond-snapshots" / version)
    destination.mkdir(parents=True, exist_ok=True)
    for name, raw in originals.items():
        target = require_nas_path(destination / name)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            with target.open("xb") as output:
                output.write(raw); output.flush(); os.fsync(output.fileno())
        if target.read_bytes() != raw:
            raise OSError("NAS bond backup readback differs")
    record = require_nas_path(destination / "manifest.json")
    encoded = json.dumps(manifest, sort_keys=True).encode()
    if not record.exists():
        with record.open("xb") as output:
            output.write(encoded); output.flush(); os.fsync(output.fileno())
    if record.read_bytes() != encoded:
        raise OSError("NAS bond backup manifest differs")


def passkey_agent(target, security, event, verify):
    from dbus_fast import DBusError
    from dbus_fast.service import ServiceInterface, method

    class Agent(ServiceInterface):
        def __init__(self):
            super().__init__("org.bluez.Agent1")

        @method()
        def Release(self):
            event("released")

        @method()
        def Cancel(self):
            event("cancelled")

        @method()
        async def RequestPasskey(self, device: "o") -> "u":
            if device != target:
                event("foreign_target_rejected")
                raise DBusError("org.bluez.Error.Rejected", "Only the selected watch is authorised")
            await verify()
            event("passkey_requested")
            return int(security["passkey"])

        @method()
        def RequestConfirmation(self, device: "o", passkey: "u"):
            event("confirmation_rejected")
            raise DBusError("org.bluez.Error.Rejected", "Numeric confirmation/Just Works is not authorised")

        @method()
        def RequestAuthorization(self, device: "o"):
            event("unauthenticated_authorization_rejected")
            raise DBusError("org.bluez.Error.Rejected", "Unauthenticated pairing is not authorised")

        @method()
        def RequestPinCode(self, device: "o") -> "s":
            event("legacy_pin_rejected")
            raise DBusError("org.bluez.Error.Rejected", "Legacy PIN pairing is not authorised")

        @method()
        def AuthorizeService(self, device: "o", uuid: "s"):
            event("unsolicited_service_rejected")
            raise DBusError("org.bluez.Error.Rejected", "Unsolicited service authorisation is not permitted")

    return Agent()


@asynccontextmanager
async def reconnect_agent(root, profile, controller, directory):
    """Cover connect, CCCD and the caller's initial authenticated UART proof.

    The caller releases this context as soon as that proof passes. Every later
    request retains its own live security gate; this is never a substitute.
    """
    protect_runtime()
    from .bangle_capture import save_json
    from dbus_fast import BusType
    from dbus_fast.aio import MessageBus
    with agent_lock():
        security = checked_security(root, profile, controller)
        await require_identity(controller["name"], controller["address"])
        preserve_bond(root, profile, controller)
        directory = require_nas_path(Path(directory))
        directory.mkdir(parents=True, exist_ok=True)
        events = []

        def event(name):
            events.append({"event": name, "at": datetime.now(timezone.utc).isoformat()})
            save_json(directory / "reconnect-agent.json", {"events": events})

        async def verify():
            await require_identity(controller["name"], controller["address"])
            checked_security(root, profile, controller)

        target = "/org/bluez/" + controller["name"] + "/dev_" + profile["address"].upper().replace(":", "_")
        path = "/health_monitor/bangle_reconnect_" + uuid.uuid4().hex
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        manager = None
        registered = False
        try:
            tree = await asyncio.wait_for(bus.introspect("org.bluez", "/"), 5)
            objects = bus.get_proxy_object("org.bluez", "/", tree).get_interface("org.freedesktop.DBus.ObjectManager")
            managed = await asyncio.wait_for(objects.call_get_managed_objects(), 5)
            if target not in managed or any(device != target
                    and properties.get("org.bluez.Device1", {}).get("Connected")
                    and properties["org.bluez.Device1"]["Connected"].value for device, properties in managed.items()):
                raise RuntimeError("Disconnect Bluetooth peers before establishing watch security")
            tree = await asyncio.wait_for(bus.introspect("org.bluez", "/org/bluez"), 5)
            manager = bus.get_proxy_object("org.bluez", "/org/bluez", tree).get_interface("org.bluez.AgentManager1")
            bus.export(path, passkey_agent(target, security, event, verify))
            await asyncio.wait_for(manager.call_register_agent(path, "KeyboardOnly"), 5)
            registered = True
            event("agent_registered")
            await asyncio.wait_for(manager.call_request_default_agent(path), 5)
            event("temporary_default_agent_active")
            await verify()
            yield
        finally:
            try:
                if registered and manager is not None:
                    with suppress(Exception):
                        await asyncio.wait_for(manager.call_unregister_agent(path), 5)
            finally:
                # Cancellation during Unregister must still close the owning
                # connection; BlueZ then removes the agent and restores its queue.
                with suppress(Exception):
                    bus.unexport(path)
                bus.disconnect()
                with suppress(Exception):
                    event("agent_bus_disconnected")
