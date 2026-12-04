"""NAS-agent-only Bangle bootstrap: explicit authenticated pair and one-file install.

Default prepares/checks a private install plan without radio activity. See
docs/bangle2-install.md for mandatory physical Settings steps. Never run a live
operation without arrival review. No reset, firmware, clock or blanket erase API.
"""

import argparse
import asyncio
import base64
from contextlib import AsyncExitStack, nullcontext, suppress
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from healthdb.bangle_capture import (bond_saved_on_nas, load_profile, preserve_bytes,
                                     require_bluetooth_nas_storage, save_json)
from healthdb.bangle_transport import UART_NOTIFY, UART_WRITE, write_chunks
from healthdb.bangle_agent import (reconnect_agent, wait_authenticated, watch_operation_lock,
                                  security_mode, validate_link_security, STORED_KEY_MODE)
from healthdb.bluetooth_adapter import require_identity, resolve_identity
from healthdb.storage import data_root, require_nas_path


TARGET = "healthmon.boot.js"
MAX_APP_BYTES = 16384
MAX_PRIOR_BYTES = 32768
BLOCK = 128
MAX_AUDIT_FILES = 64
MAX_AUDIT_FILE_BYTES = 4096
MAX_AUDIT_TOTAL_BYTES = 65536
INSTALL_TIMEOUT_SECONDS = 600
PREFIX = b"HMIN1 "
SECURITY = "var q=NRF.getSecurityStatus();if(!q.connected||!q.encrypted||!q.mitm_protected||!q.bonded)throw Error('Authenticated link required');"
STORED_KEY_SECURITY = "var q=NRF.getSecurityStatus();if(!q.connected||!q.encrypted||!q.mitm_protected)throw Error('Authenticated link required');"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def security_template():
    return {"physical_passkey_configured": False, "passkey": None,
            "programmable_enabled_confirmed": False, "factory_logging_reviewed": False,
            "official_bootloader_reviewed": False, "installer_changes_allowed": False}


def load_security(root):
    path = require_nas_path(root / "devices" / "bangle2" / "install-security.json")
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as output:
            json.dump(security_template(), output, indent=2)
            output.flush()
            os.fsync(output.fileno())
    result = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise ValueError("Private install security profile must be an object")
    if any(field not in result for field in security_template()):
        result = {**security_template(), **result}
        save_json(path, result)
    return result


def validate_profile(profile, security, *, pairing=False, auditing=False):
    if pairing and auditing:
        raise ValueError("Choose one explicit watch operation")
    if (profile.get("model") != "Bangle.js 2" or profile.get("model_confirmed") is not True
            or not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", profile.get("address") or "")
            or not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", profile.get("adapter_controller_address") or "")):
        raise ValueError("Physical model and stable private watch/controller identities must be confirmed")
    for field in ("physical_passkey_configured", "programmable_enabled_confirmed"):
        if security.get(field) is not True:
            raise ValueError("Physical Settings and logging review gates are incomplete")
    if pairing:
        if not isinstance(security.get("passkey"), str) or not re.fullmatch(r"[0-9]{6}", security["passkey"]):
            raise ValueError("Store the physically configured six-digit passkey only in the NAS security profile")
    elif auditing:
        if not isinstance(profile.get("confirmed_firmware"), str) or not profile["confirmed_firmware"]:
            raise ValueError("Physical firmware confirmation is required before metadata access")
    elif (security.get("factory_logging_reviewed") is not True
          or security.get("installer_changes_allowed") is not True
          or security.get("official_bootloader_reviewed") is not True
          or not isinstance(profile.get("confirmed_firmware"), str) or not profile["confirmed_firmware"]):
        raise ValueError("Confirm firmware and one-file install permission in the private NAS profiles")


def js(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def approved_logger_source(raw, profile, security=None):
    """Compile one NAS-only configuration into the reviewed one-file app."""
    if (any(profile.get(key) is not True for key in
            ("temporary_backlog_allowed", "automatic_sync_allowed", "clock_sync_allowed"))
            or not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}",
                                profile.get("adapter_controller_address") or "")):
        raise ValueError("Approved buffering, sync, clock and pinned controller are required")
    marker = b'var config = S.readJSON("hmon.config.json", 1) || {};'
    if raw.count(marker) != 1:
        raise ValueError("Reviewed logger configuration marker is not unique")
    config = {"backlog": True, "maxBytes": 262144,
              "trustedHost": profile["adapter_controller_address"].upper(), "allowTimeSync": True}
    mode=profile.get('security_proof_mode','bonded')
    if mode not in ('bonded','stored-ltk-v1'):
        raise ValueError('Unrecognised watch security proof mode')
    if mode=='stored-ltk-v1':
        if not isinstance(security,dict) or security.get('stored_key_policy_reviewed') is not True:
            raise ValueError('Stored-key watch policy requires separate private review')
        original=security.get('reviewed_security_options')
        allowed={'passkey','display','keyboard','mitm','bond','lesc','privacy','encryptUart','pair'}
        if (not isinstance(original,dict) or not set(original)<=allowed
                or not isinstance(original.get('passkey'),str) or not re.fullmatch(r'[0-9]{6}',original['passkey'])
                or original['passkey']!=security.get('passkey') or original.get('display') not in (True,1)
                or original.get('mitm') not in (True,1)):
            raise ValueError('Complete reviewed security options and unchanged passkey are required')
        if any(type(value) not in (bool,int) or value not in (0,1) for key,value in original.items() if key not in ('passkey','privacy')):
            raise ValueError('Reviewed security options contain unsupported values')
        if 'bond' in original and original['bond'] not in (True,1):
            raise ValueError('Stored-key mode cannot disable bonding in reviewed options')
        if original.get('privacy',False) not in (False,0) and original.get('privacy')!={'mode':'off'}:
            raise ValueError('Pinned stored-key mode requires reviewed privacy-off options')
        options=json.loads(json.dumps(original))
        options.update(pair=False,encryptUart=True)
        config.update(securityProofMode=mode,lockPairing=True,securityOptions=options)
    result = raw.replace(marker, ("var config = " + js(config) + ";").encode("ascii"))
    if not 1 <= len(result) <= MAX_APP_BYTES:
        raise ValueError("Configured logger exceeds installer bounds")
    result.decode("ascii")
    return result


def _is_link_proof(value):
    if value is None:
        return False
    from healthdb.bangle_link_monitor import ArmedLinkProof
    return type(value) is ArmedLinkProof


def security_metadata_expression(*, clock=False):
    if type(clock) is not bool:
        raise ValueError('Choose explicit bounded security metadata')
    return ("var s=NRF.getSecurityStatus();return {board:process.env.BOARD,firmware:process.env.VERSION,"
            "connected:!!s.connected,encrypted:!!s.encrypted,mitm_protected:!!s.mitm_protected,bonded:!!s.bonded"
            + (",watch_epoch_ms:Math.round(getTime()*1000)" if clock else "") + "};")


def rpc_command(expression, request_id, *, secure=True, link_proof=None):
    if not re.fullmatch(r"[a-f0-9]{16}", request_id):
        raise ValueError("Invalid installer request identity")
    if link_proof is not None and not _is_link_proof(link_proof):
        raise ValueError('An exact current ArmedLinkProof is required')
    if (link_proof is not None and not secure
            and expression not in (security_metadata_expression(), security_metadata_expression(clock=True))):
        raise ValueError('Only fixed security metadata is permitted before proof')
    guard = STORED_KEY_SECURITY if link_proof is not None else SECURITY
    body = ("\x10(function(){try{" + (guard if secure else "")
            + "var v=(function(){" + expression + "})();Bluetooth.println('HMIN1 '+JSON.stringify({id:"
            + js(request_id) + ",ok:true,value:v}));}catch(e){Bluetooth.println('HMIN1 '+JSON.stringify({id:"
            + js(request_id) + ",ok:false,error:String(e)}));}})();\n")
    command=body.encode("ascii")
    if link_proof is not None and (not command.startswith(b'\x10') or not command.endswith(b'\n')
            or any(byte<32 or byte>126 for byte in command[1:-1])):
        raise ValueError('Stored-key installer requires one printable buffered line')
    return command


class UART:
    """Bounded RPC; notifications reach flushed NAS evidence before parsing."""
    def __init__(self, client, directory, *, link_proof=None, live_security=None):
        if link_proof is not None and not _is_link_proof(link_proof):
            raise ValueError('An exact current ArmedLinkProof is required')
        if link_proof is None and live_security is not None:
            raise ValueError('Live metadata cannot replace an independent link proof')
        self.client = client
        self.directory = directory
        self.queue = asyncio.Queue(maxsize=128)
        self.pending = bytearray()
        self.waiting = None
        self.failure = None
        self.received = 0
        self.handle = None
        self.worker = None
        self.link_proof = link_proof
        self._proof_mode = link_proof is not None
        self._live_security = None
        if live_security is not None:
            self.set_live_security(live_security)

    def set_live_security(self, state):
        """Supply bootstrap metadata; actual proof is still checked for each RPC."""
        if not self._proof_mode or not _is_link_proof(self.link_proof):
            raise ValueError('An exact current ArmedLinkProof is required')
        if (not isinstance(state, dict)
                or any(state.get(key) is not True for key in ('connected', 'encrypted', 'mitm_protected'))
                or type(state.get('bonded')) is not bool):
            self._live_security = None
            self.link_proof.revoke('flags_changed')
            raise ValueError('Explicit current link security metadata is required')
        self._live_security = {key: state[key] for key in ('connected', 'encrypted', 'mitm_protected', 'bonded')}

    async def _authorize(self, *, buffered_chunk=False):
        if not _is_link_proof(self.link_proof) or self._live_security is None:
            raise ValueError('Independent current link proof and live metadata are required')
        if self.failure or self.worker is None or self.worker.done():
            self.link_proof.revoke('external')
            raise RuntimeError('Installer notification persistence is not healthy')

        if buffered_chunk:
            await self.link_proof._checkpoint_buffered_chunk(self.client, self._live_security)
        else:
            await self.link_proof.authorize(self.client, self._live_security)
        if self.failure or self.worker.done():
            self.link_proof.revoke('external')
            raise RuntimeError('Installer notification persistence is not healthy')

    async def security_metadata(self, *, clock=False):
        """Fixed model/firmware/link flags, optionally a read-only watch epoch."""
        return await self.ask(security_metadata_expression(clock=clock), secure=False)

    async def start(self):
        self.handle = require_nas_path(self.directory / "uart.jsonl").open("x", encoding="utf-8")
        self.worker = asyncio.create_task(self.consume())

        def notification(_sender, payload):
            try:
                self.queue.put_nowait((now(), time.monotonic_ns(), bytes(payload)))
            except asyncio.QueueFull:
                self.failure = RuntimeError("Installer notification queue overflow")
                if self._proof_mode and _is_link_proof(self.link_proof):
                    self.link_proof.revoke('overflow')
                if self.waiting and not self.waiting[1].done():
                    self.waiting[1].set_exception(self.failure)

        await asyncio.wait_for(self.client.start_notify(UART_NOTIFY, notification), 10)

    async def consume(self):
        while True:
            received_at, monotonic_ns, raw = await self.queue.get()
            try:
                self.received += len(raw)
                if self.received > 1048576 or len(raw) > 65536:
                    raise ValueError("Installer response limit exceeded")
                require_nas_path(self.directory / "uart.jsonl")
                self.handle.write(js({"received_at": received_at, "monotonic_ns": monotonic_ns, "raw_hex": raw.hex()}) + "\n")
                self.handle.flush()
                os.fsync(self.handle.fileno())
                self.pending.extend(raw)
                while b"\n" in self.pending:
                    line, _, rest = self.pending.partition(b"\n")
                    self.pending = bytearray(rest)
                    offset = line.find(PREFIX)
                    if offset < 0:
                        continue
                    result = json.loads(line[offset + len(PREFIX):].decode("ascii"))
                    if (not isinstance(result, dict) or not self.waiting
                            or result.get("id") != self.waiting[0] or self.waiting[1].done()):
                        raise ValueError("Unexpected installer response")
                    self.waiting[1].set_result(result)
                if len(self.pending) > 16384:
                    raise ValueError("Installer response line limit exceeded")
            except BaseException:
                if self._proof_mode and _is_link_proof(self.link_proof):
                    self.link_proof.revoke('external')
                raise
            finally:
                self.queue.task_done()

    async def ask(self, expression, *, secure=True):
        if self.failure:
            raise self.failure
        request_id = uuid.uuid4().hex[:16]
        future = asyncio.get_running_loop().create_future()
        self.waiting = (request_id, future)
        try:
            command = rpc_command(expression, request_id, secure=secure,
                                  link_proof=self.link_proof if self._proof_mode else None)
            parts=tuple(write_chunks(command))
            for index,part in enumerate(parts):
                if secure and self._proof_mode:
                    await self._authorize(buffered_chunk=index not in (0,len(parts)-1))
                await asyncio.wait_for(self.client.write_gatt_char(UART_WRITE, part, response=True), 5)
            done, _ = await asyncio.wait((future, self.worker), timeout=10, return_when=asyncio.FIRST_COMPLETED)
            if self.worker in done:
                self.worker.result()
                raise RuntimeError("Installer receiver stopped")
            if future not in done:
                raise TimeoutError("Installer response deadline exceeded")
            result = future.result()
            if secure and self._proof_mode:
                await self._authorize()
            if result.get("ok") is not True:
                raise ValueError("Watch rejected installer request")
            return result.get("value")
        finally:
            self.waiting = None
            if not future.done():
                future.cancel()

    async def close(self):
        try:
            with suppress(Exception):
                await asyncio.wait_for(self.client.stop_notify(UART_NOTIFY), 5)
            if self.worker:
                with suppress(Exception):
                    await asyncio.wait_for(self.queue.join(), 3)
                self.worker.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await self.worker
        finally:
            if self.handle:
                self.handle.close()


async def read_file(rpc, filename, limit):
    if filename != TARGET and not re.fullmatch(r"hmi-[a-f0-9]{12}\.tmp", filename):
        raise ValueError("Installer filename is not owned")
    metadata = await rpc.ask("var s=require('Storage').read(" + js(filename) + ");return {exists:s!==undefined,length:s===undefined?0:s.length};")
    if (not isinstance(metadata, dict) or type(metadata.get("exists")) is not bool
            or type(metadata.get("length")) is not int or not 0 <= metadata["length"] <= limit):
        raise ValueError("Prior or staged file exceeds verified bounds")
    if not metadata["exists"]:
        return None
    raw = bytearray()
    for offset in range(0, metadata["length"], BLOCK):
        count = min(BLOCK, metadata["length"] - offset)
        encoded = await rpc.ask("return btoa(require('Storage').read(" + js(filename) + "," + str(offset) + "," + str(count) + "));")
        chunk = base64.b64decode(encoded, validate=True)
        if len(chunk) != count:
            raise ValueError("Watch file changed or readback is incomplete")
        raw.extend(chunk)
    return bytes(raw)


async def install_file(rpc, raw, directory):
    """One target only; preserve prior bytes before any watch write."""
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_APP_BYTES:
        raise ValueError("Logger code size is outside install bounds")
    raw.decode("ascii")
    prior = await read_file(rpc, TARGET, MAX_PRIOR_BYTES)
    receipt = {"target": TARGET, "requested_sha256": hashlib.sha256(raw).hexdigest(),
               "requested_length": len(raw), "prior_exists": prior is not None,
               "prior_sha256": hashlib.sha256(prior).hexdigest() if prior is not None else None,
               "status": "prior_preserved", "started_at": now()}
    if prior is not None:
        preserve_bytes(directory / "prior-healthmon.boot.js", prior)
    preserve_bytes(directory / "requested-healthmon.boot.js", raw)
    save_json(directory / "receipt.json", receipt)
    try:
        return await _write_verified_target(rpc, raw, prior, directory, receipt)
    except BaseException as error:
        receipt.update(status="install_failed", failed_at=now(), error_type=type(error).__name__,
                       error=str(error), automatic_rollback=False)
        with suppress(Exception):
            save_json(directory / "receipt.json", receipt)
        raise


async def _write_verified_target(rpc, raw, prior, directory, receipt):
    if prior == raw:
        receipt["status"] = "already_installed_verified"
        save_json(directory / "receipt.json", receipt)
        return receipt["status"]
    stage = "hmi-" + uuid.uuid4().hex[:12] + ".tmp"
    receipt["stage_file"] = stage
    save_json(directory / "receipt.json", receipt)
    for offset in range(0, len(raw), BLOCK):
        data = base64.b64encode(raw[offset:offset + BLOCK]).decode("ascii")
        expression = "var s=require('Storage');"
        if offset == 0:
            expression += "if(s.read(" + js(stage) + ")!==undefined)throw Error('Stage exists');if(s.getFree()<" + str(len(raw) * 2 + 65536) + ")throw Error('Insufficient free storage');"
        expression += "if(!s.write(" + js(stage) + ",atob(" + js(data) + ")," + str(offset) + "," + str(len(raw)) + "))throw Error('Stage write failed');return true;"
        if await rpc.ask(expression) is not True:
            raise ValueError("Stage write was not acknowledged")
    if await read_file(rpc, stage, MAX_APP_BYTES) != raw:
        raise ValueError("Stage bytes differ from requested logger")
    if await read_file(rpc, TARGET, MAX_PRIOR_BYTES) != prior:
        raise ValueError("Target changed during installation; promotion refused")
    promoted = await rpc.ask("var s=require('Storage');if(!s.write(" + js(TARGET) + ",s.read(" + js(stage) + ")))throw Error('Target write failed');return true;")
    if promoted is not True or await read_file(rpc, TARGET, MAX_APP_BYTES) != raw:
        raise ValueError("Installed bytes differ; prior remains preserved on NAS")
    receipt.update(status="installed_verified_not_started", finished_at=now(), activation="manual_normal_watch_load_required")
    save_json(directory / "receipt.json", receipt)
    # Leave the non-boot staging file for review; no erase command is needed.
    return receipt["status"]


async def find_watch(profile, controller):
    from bleak import BleakScanner
    future = asyncio.get_running_loop().create_future()
    def found(device, _data):
        if device.address.casefold() == profile["address"].casefold() and not future.done():
            future.set_result(device)
    await require_identity(controller["name"], controller["address"])
    async with BleakScanner(detection_callback=found, bluez={"adapter": controller["name"]}):
        device = await asyncio.wait_for(future, 20)
    await require_identity(controller["name"], controller["address"])
    return device


async def pair_watch(root, profile, security, controller, directory=None):
    """Explicit single-device passkey entry; never becomes the default agent."""
    if bond_saved_on_nas(root, profile["address"], controller["address"]):
        return "already_authenticated"
    await find_watch(profile, controller)
    from dbus_fast import BusType, DBusError
    from dbus_fast.aio import MessageBus
    from dbus_fast.service import ServiceInterface, method
    target = "/org/bluez/" + controller["name"] + "/dev_" + profile["address"].replace(":", "_")
    events = []
    def event(name):
        events.append({"event": name, "at": now()})
        if directory is not None:
            save_json(directory / "pair-agent-events.json", {"events": events})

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
        def RequestPasskey(self, device: "o") -> "u":
            event("passkey_requested" if device == target else "foreign_target_rejected")
            if device != target:
                raise DBusError("org.bluez.Error.Rejected", "Only the selected watch is authorised")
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
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    manager = device = None
    registered = False
    agent_path = "/health_monitor/bangle_install_agent"
    pairing_started = False
    try:
        tree = await asyncio.wait_for(bus.introspect("org.bluez", target), 5)
        proxy = bus.get_proxy_object("org.bluez", target, tree)
        properties = proxy.get_interface("org.freedesktop.DBus.Properties")
        if (await properties.call_get("org.bluez.Device1", "Connected")).value:
            raise ValueError("Disconnect other watch clients before explicit pairing")
        if (await properties.call_get("org.bluez.Device1", "Paired")).value:
            raise ValueError("Existing unauthenticated pairing requires separate review; nothing is forgotten automatically")
        device = proxy.get_interface("org.bluez.Device1")
        tree = await bus.introspect("org.bluez", "/org/bluez")
        manager = bus.get_proxy_object("org.bluez", "/org/bluez", tree).get_interface("org.bluez.AgentManager1")
        bus.export(agent_path, Agent())
        await manager.call_register_agent(agent_path, "KeyboardOnly")
        registered = True
        await require_identity(controller["name"], controller["address"])
        pairing_started = True
        event("pair_requested")
        await asyncio.wait_for(device.call_pair(), 60)
        event("pair_completed")
        for _ in range(10):
            if bond_saved_on_nas(root, profile["address"], controller["address"]):
                return "authenticated_pairing_saved_on_nas"
            await asyncio.sleep(0.2)
        raise ValueError("Authenticated NAS bond was not proved; installation is disabled")
    finally:
        if pairing_started and device is not None:
            with suppress(Exception):
                await asyncio.wait_for(device.call_cancel_pairing(), 3)
            with suppress(Exception):
                await require_identity(controller["name"], controller["address"])
                await asyncio.wait_for(device.call_disconnect(), 5)
        if registered:
            with suppress(Exception):
                await asyncio.wait_for(manager.call_unregister_agent(agent_path), 3)
        try:
            bus.unexport(agent_path)
        finally:
            bus.disconnect()


async def audit_metadata(rpc, directory, controller):
    """Read only app metadata and Health settings, never code or history."""
    async def ask(expression):
        await require_identity(controller["name"], controller["address"])
        return await rpc.ask(expression)

    listing = await ask(
        "var f=require('Storage').list(/\\.info$/);"
        # Espruino 2v29 does not implement counted RegExp quantifiers. Keep the
        # same filename bounds using explicit length and supported character tests.
        "if(f.length>64||f.some(function(n){return typeof n!=='string'||n.length<6||n.length>64||"
        "!/^[A-Za-z0-9]/.test(n)||/[^A-Za-z0-9_.-]/.test(n)||n.substr(-5)!=='.info';}))"
        "throw Error('App metadata listing exceeds bounds');return {files:f};")
    files = listing.get("files") if isinstance(listing, dict) else None
    if (not isinstance(files, list) or len(files) > MAX_AUDIT_FILES
            or any(not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,58}\.info", name) for name in files)
            or len(set(files)) != len(files)):
        raise ValueError("Invalid app metadata listing")
    save_json(directory / "app-metadata-list.json", listing)
    sources = require_nas_path(directory / "metadata-source")
    sources.mkdir(parents=True, exist_ok=False)
    records, total = [], 0
    for name in [*files, "health.json"]:
        metadata = await ask(
            "var s=require('Storage'),v=s.read(" + js(name) + ");"
            "if(v===undefined)return {exists:false,length:0};"
            "if(v.length>4096)throw Error('Metadata file exceeds bounds');"
            "var j=s.readJSON(" + js(name) + ");"
            "if(!j||typeof j!=='object'||Array.isArray(j))throw Error('Metadata is not an object');"
            "return {exists:true,length:v.length};")
        if (not isinstance(metadata, dict) or type(metadata.get("exists")) is not bool
                or type(metadata.get("length")) is not int
                or not 0 <= metadata["length"] <= MAX_AUDIT_FILE_BYTES
                or not metadata["exists"] and metadata["length"] != 0):
            raise ValueError("Invalid metadata file bounds")
        if not metadata["exists"]:
            if name != "health.json":
                raise ValueError("Listed app metadata disappeared")
            records.append({"file": name, "exists": False})
            continue
        total += metadata["length"]
        if total > MAX_AUDIT_TOTAL_BYTES:
            raise ValueError("Metadata audit total exceeds bounds")
        raw = bytearray()
        for offset in range(0, metadata["length"], BLOCK):
            count = min(BLOCK, metadata["length"] - offset)
            encoded = await ask("return btoa(require('Storage').read(" + js(name) + "," + str(offset) + "," + str(count) + "));")
            chunk = base64.b64decode(encoded, validate=True)
            if len(chunk) != count:
                raise ValueError("Metadata file changed or readback is incomplete")
            raw.extend(chunk)
        preserve_bytes(sources / name, bytes(raw))
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("Metadata source must be a JSON object")
        records.append({"file": name, "exists": True, "length": len(raw),
                        "sha256": hashlib.sha256(raw).hexdigest(), "metadata": parsed})
    save_json(directory / "metadata-audit.json", {"status": "audit_saved", "finished_at": now(),
              "files": records, "watch_writes": False, "measurement_history_read": False,
              "generated_code_read": False, "settings_changed": False})
    return "audit_saved"


async def install_watch(root, profile, controller, raw, directory, *, audit=False, link_monitor=None):
    with watch_operation_lock():
        return await _install_watch(root, profile, controller, raw, directory, audit=audit,link_monitor=link_monitor)


async def _install_watch(root, profile, controller, raw, directory, *, audit=False, link_monitor=None):
    from bleak import BleakClient
    stored_key=security_mode(profile)==STORED_KEY_MODE
    if stored_key!=(link_monitor is not None):
        raise ValueError('Explicit stored-key installer and monitor must agree')
    if not bond_saved_on_nas(root, profile["address"], controller["address"]):
        raise ValueError("An authenticated NAS bond is required before installation")
    def phase(name):
        save_json(directory / "phase.json", {"phase": name, "updated_at": now()})

    phase("finding_profiled_watch")
    device = await find_watch(profile, controller)
    armed=None;rpc=None
    options={'pair':False,'timeout':60,'bluez':{'adapter':controller['name']}}
    if stored_key:
        def disconnected(_client):
            if armed is not None:armed.revoke('disconnected')
        options['disconnected_callback']=disconnected
    client = BleakClient(device, **options)
    try:
        if stored_key:
            from healthdb.bangle_sync import require_disconnected_target
            await require_disconnected_target(profile,controller)
            armed=await link_monitor.arm(root,profile,controller,client)
            await require_disconnected_target(profile,controller)
        rpc=UART(client,directory,link_proof=armed) if stored_key else UART(client,directory)
        phase("connecting")
        logger = logging.getLogger("bleak")
        previous_level = logger.level
        trace = logging.FileHandler(require_nas_path(directory / "connection-debug.log"), encoding="utf-8")
        logger.addHandler(trace)
        logger.setLevel(logging.DEBUG)
        try:
            async with AsyncExitStack() as handshake:
                if not stored_key:
                    await handshake.enter_async_context(reconnect_agent(root,profile,controller,directory))
                await asyncio.wait_for(client.connect(), 60)
                phase("checking_controller")
                await require_identity(controller["name"], controller["address"])
                phase("subscribing_uart")
                await rpc.start()
                phase("checking_live_security")
                expression = "var s=NRF.getSecurityStatus();return {board:process.env.BOARD,firmware:process.env.VERSION,connected:!!s.connected,encrypted:!!s.encrypted,mitm_protected:!!s.mitm_protected,bonded:!!s.bonded" + (",watch_epoch_ms:Math.round(getTime()*1000)" if audit else "") + "};"
                probe=(lambda:rpc.security_metadata(clock=audit)) if stored_key else (lambda:rpc.ask(expression,secure=False))
                status = await wait_authenticated(probe, profile, directory / "handshake",link_proof=armed,client=client)
                if (not isinstance(status, dict) or status.get("board") != "BANGLEJS2"
                        or status.get("firmware") != profile["confirmed_firmware"]
                        or any(status.get(key) is not True for key in ("connected", "encrypted", "mitm_protected"))):
                    raise ValueError("Active authenticated link/model/firmware not proved; no file access attempted")
                validate_link_security(status,profile,armed)
                if stored_key:rpc.set_live_security(status)
                if audit and (type(status.get("watch_epoch_ms")) is not int or abs(status["watch_epoch_ms"]) > 2**53 - 1):
                    raise ValueError("Watch clock metadata must be an exact finite integer")
        finally:
            logger.removeHandler(trace)
            logger.setLevel(previous_level)
            trace.close()
        save_json(directory / "active-link.json", status)
        if audit:
            phase("reading_app_metadata")
            return await audit_metadata(rpc, directory, controller)
        phase("installing_verified_file")
        return await install_file(rpc, raw, directory)
    finally:
        try:
            if rpc is not None:await rpc.close()
        finally:
            with suppress(Exception):
                await asyncio.wait_for(client.disconnect(), 5)
            if armed is not None:await armed.close()


async def run(mode, source=None, *, profile_variant=False,link_monitor=None):
    if mode not in ("plan", "pair", "audit", "install"):
        raise ValueError("Unknown watch operation")
    if profile_variant and mode not in ("plan", "install"):
        raise ValueError("A profile variant applies only to plan or installation")
    root = data_root()
    require_bluetooth_nas_storage(root)
    profile, security = load_profile(root), load_security(root)
    stored_key=security_mode(profile)==STORED_KEY_MODE
    if mode!='plan' and (stored_key!=(link_monitor is not None) or mode=='pair' and stored_key):
        raise ValueError('Stored-key maintenance requires its explicit monitor and never pairs')
    raw = None
    if mode in ("plan", "install"):
        source = require_nas_path(source or Path(__file__).resolve().parents[1] / "devices" / "bangle2" / TARGET)
        if source.name != TARGET:
            raise ValueError("Only the prepared healthmon.boot.js source is allowed")
        raw = source.read_bytes()
        if not 1 <= len(raw) <= MAX_APP_BYTES:
            raise ValueError("Logger source exceeds installer bounds")
        raw.decode("ascii")
        if profile_variant:
            original_hash = hashlib.sha256(raw).hexdigest()
            raw = approved_logger_source(raw, profile,security)
            variant_hash = hashlib.sha256(raw).hexdigest()
            variant = require_nas_path(root / "devices" / "bangle2" / "approved-code" / variant_hash)
            variant.mkdir(parents=True, exist_ok=True)
            target = require_nas_path(variant / TARGET)
            if target.exists():
                if target.read_bytes() != raw:
                    raise ValueError("Approved logger source conflict")
            else:
                preserve_bytes(target, raw)
            save_json(variant / "generation.json", {"original_sha256": original_hash,
                      "approved_sha256": variant_hash, "created_at": now(),
                      "temporary_backlog_enabled": True, "trusted_controller_pinned": True,
                      "clock_sync_enabled": True, "additional_watch_files_written": False})
    if mode == "plan":
        save_json(root / "devices" / "bangle2" / "install-plan.json", {
            "target": TARGET, "source_sha256": hashlib.sha256(raw).hexdigest(),
            "source_length": len(raw), "prepared_at": now(), "radio_touched": False,
            "physical_steps_required": True, "install_performed": False,
        })
        return {"status": "install_plan_prepared", "details_saved_on_nas": True}
    validate_profile(profile, security, pairing=mode == "pair", auditing=mode == "audit")
    controller = await resolve_identity(profile)
    directory = require_nas_path(root / "devices" / "bangle2" / "installations" / uuid.uuid4().hex)
    directory.mkdir(parents=True, exist_ok=False)
    save_json(directory / "operation.json", {"mode": mode, "started_at": now(), "controller": controller,
                                             "address": profile["address"], "status": "started"})
    try:
        with watch_operation_lock() if mode == "pair" else nullcontext():
            operation = (pair_watch(root, profile, security, controller, directory) if mode == "pair"
                         else install_watch(root, profile, controller, raw, directory, audit=mode == "audit",link_monitor=link_monitor))
            result = await asyncio.wait_for(operation, INSTALL_TIMEOUT_SECONDS if mode == "install" else 180)
        save_json(directory / "result.json", {"status": result, "finished_at": now()})
        return {"status": result, "details_saved_on_nas": True}
    except BaseException as error:
        with suppress(Exception):
            save_json(directory / "failure.json", {"failed_at": now(), "error_type": type(error).__name__,
                                                    "dbus_error_type": getattr(error, "type", None),
                                                    "error": str(error), "automatic_rollback": False})
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--plan", action="store_true", help="Prepare a NAS plan without Bluetooth activity (default)")
    modes.add_argument("--pair", action="store_true", help="Explicit physical passkey pairing from NAS-only profiles")
    modes.add_argument("--audit", action="store_true", help="Read authenticated app metadata and Health settings only")
    modes.add_argument("--install", action="store_true", help="Explicit verified one-file installation; does not start logger")
    parser.add_argument("--source", type=Path, help="Generic NAS path to the prepared healthmon.boot.js")
    parser.add_argument("--profile-variant", action="store_true", help="Use approved NAS-only buffering/clock configuration")
    parser.add_argument('--stored-key-proof',action='store_true',help='Explicit reviewed receive-only stored-key maintenance')
    args = parser.parse_args(argv)
    if args.profile_variant and (args.pair or args.audit):
        parser.error("--profile-variant applies only to plan or install")
    if args.stored_key_proof and not (args.install or args.audit):
        parser.error('--stored-key-proof is only for explicit install or audit')
    monitor=None
    try:
        if args.stored_key_proof:
            from healthdb.bangle_link_monitor import open_receive_only_monitor
            monitor=open_receive_only_monitor()
        options = {"profile_variant": True} if args.profile_variant else {}
        if monitor is not None:options['link_monitor']=monitor
        result = asyncio.run(run("pair" if args.pair else "audit" if args.audit else "install" if args.install else "plan",
                                 args.source, **options))
        print(json.dumps(result))
        return 0
    except Exception as error:
        saved = False
        with suppress(Exception):
            save_json(data_root() / "devices" / "bangle2" / "install-last-error.json",
                      {"failed_at": now(), "error_type": type(error).__name__, "error": str(error)})
            saved = True
        print(json.dumps({"status": "install_check_failed", "details_saved_on_nas": saved}))
        return 1
    finally:
        if monitor is not None:monitor.close()


if __name__ == "__main__":
    raise SystemExit(main())
