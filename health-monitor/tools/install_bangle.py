"""NAS-agent-only Bangle bootstrap: explicit authenticated pair and one-file install.

Default prepares/checks a private install plan without radio activity. See
docs/bangle2-install.md for mandatory physical Settings steps. Never run a live
operation without arrival review. No reset, firmware, clock or blanket erase API.
"""

import argparse
import asyncio
import base64
from contextlib import suppress
from datetime import datetime, timezone
import hashlib
import json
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
from healthdb.bluetooth_adapter import require_identity, resolve_identity
from healthdb.storage import data_root, require_nas_path


TARGET = "healthmon.boot.js"
MAX_APP_BYTES = 16384
MAX_PRIOR_BYTES = 32768
BLOCK = 128
PREFIX = b"HMIN1 "
SECURITY = "var q=NRF.getSecurityStatus();if(!q.connected||!q.encrypted||!q.mitm_protected||!q.bonded)throw Error('Authenticated link required');"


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


def validate_profile(profile, security, *, pairing=False):
    if (profile.get("model") != "Bangle.js 2" or profile.get("model_confirmed") is not True
            or not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", profile.get("address") or "")
            or not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", profile.get("adapter_controller_address") or "")):
        raise ValueError("Physical model and stable private watch/controller identities must be confirmed")
    for field in ("physical_passkey_configured", "programmable_enabled_confirmed", "factory_logging_reviewed"):
        if security.get(field) is not True:
            raise ValueError("Physical Settings and logging review gates are incomplete")
    if pairing:
        if not isinstance(security.get("passkey"), str) or not re.fullmatch(r"[0-9]{6}", security["passkey"]):
            raise ValueError("Store the physically configured six-digit passkey only in the NAS security profile")
    elif (security.get("installer_changes_allowed") is not True
          or security.get("official_bootloader_reviewed") is not True
          or not isinstance(profile.get("confirmed_firmware"), str) or not profile["confirmed_firmware"]):
        raise ValueError("Confirm firmware and one-file install permission in the private NAS profiles")


def js(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def rpc_command(expression, request_id, *, secure=True):
    if not re.fullmatch(r"[a-f0-9]{16}", request_id):
        raise ValueError("Invalid installer request identity")
    body = ("\x10(function(){try{" + (SECURITY if secure else "")
            + "var v=(function(){" + expression + "})();Bluetooth.println('HMIN1 '+JSON.stringify({id:"
            + js(request_id) + ",ok:true,value:v}));}catch(e){Bluetooth.println('HMIN1 '+JSON.stringify({id:"
            + js(request_id) + ",ok:false,error:String(e)}));}})();\n")
    return body.encode("ascii")


class UART:
    """Bounded RPC; notifications reach flushed NAS evidence before parsing."""
    def __init__(self, client, directory):
        self.client = client
        self.directory = directory
        self.queue = asyncio.Queue(maxsize=128)
        self.pending = bytearray()
        self.waiting = None
        self.failure = None
        self.received = 0
        self.handle = None
        self.worker = None

    async def start(self):
        self.handle = require_nas_path(self.directory / "uart.jsonl").open("x", encoding="utf-8")
        self.worker = asyncio.create_task(self.consume())

        def notification(_sender, payload):
            try:
                self.queue.put_nowait((now(), time.monotonic_ns(), bytes(payload)))
            except asyncio.QueueFull:
                self.failure = RuntimeError("Installer notification queue overflow")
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
            finally:
                self.queue.task_done()

    async def ask(self, expression, *, secure=True):
        if self.failure:
            raise self.failure
        request_id = uuid.uuid4().hex[:16]
        future = asyncio.get_running_loop().create_future()
        self.waiting = (request_id, future)
        try:
            for part in write_chunks(rpc_command(expression, request_id, secure=secure)):
                await asyncio.wait_for(self.client.write_gatt_char(UART_WRITE, part, response=True), 5)
            done, _ = await asyncio.wait((future, self.worker), timeout=10, return_when=asyncio.FIRST_COMPLETED)
            if self.worker in done:
                self.worker.result()
                raise RuntimeError("Installer receiver stopped")
            if future not in done:
                raise TimeoutError("Installer response deadline exceeded")
            result = future.result()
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


async def pair_watch(root, profile, security, controller):
    """Explicit single-device passkey entry; never becomes the default agent."""
    if bond_saved_on_nas(root, profile["address"], controller["address"]):
        return "already_authenticated"
    await find_watch(profile, controller)
    from dbus_fast import BusType, DBusError
    from dbus_fast.aio import MessageBus
    from dbus_fast.service import ServiceInterface, method
    target = "/org/bluez/" + controller["name"] + "/dev_" + profile["address"].replace(":", "_")
    class Agent(ServiceInterface):
        def __init__(self):
            super().__init__("org.bluez.Agent1")
        @method()
        def Release(self):
            pass
        @method()
        def Cancel(self):
            pass
        @method()
        def RequestPasskey(self, device: "o") -> "u":
            if device != target:
                raise DBusError("org.bluez.Error.Rejected", "Only the selected watch is authorised")
            return int(security["passkey"])
        @method()
        def RequestConfirmation(self, device: "o", passkey: "u"):
            raise DBusError("org.bluez.Error.Rejected", "Numeric confirmation/Just Works is not authorised")
        @method()
        def RequestAuthorization(self, device: "o"):
            raise DBusError("org.bluez.Error.Rejected", "Unauthenticated pairing is not authorised")
        @method()
        def RequestPinCode(self, device: "o") -> "s":
            raise DBusError("org.bluez.Error.Rejected", "Legacy PIN pairing is not authorised")
        @method()
        def AuthorizeService(self, device: "o", uuid: "s"):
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
        await asyncio.wait_for(device.call_pair(), 60)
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


async def install_watch(root, profile, controller, raw, directory):
    from bleak import BleakClient
    if not bond_saved_on_nas(root, profile["address"], controller["address"]):
        raise ValueError("An authenticated NAS bond is required before installation")
    device = await find_watch(profile, controller)
    client = BleakClient(device, pair=False, bluez={"adapter": controller["name"]})
    rpc = UART(client, directory)
    try:
        await asyncio.wait_for(client.connect(), 20)
        await require_identity(controller["name"], controller["address"])
        await rpc.start()
        status = await rpc.ask("var s=NRF.getSecurityStatus();return {board:process.env.BOARD,firmware:process.env.VERSION,connected:!!s.connected,encrypted:!!s.encrypted,mitm_protected:!!s.mitm_protected,bonded:!!s.bonded};", secure=False)
        if (not isinstance(status, dict) or status.get("board") != "BANGLEJS2"
                or status.get("firmware") != profile["confirmed_firmware"]
                or any(status.get(key) is not True for key in ("connected", "encrypted", "mitm_protected", "bonded"))):
            raise ValueError("Active authenticated link/model/firmware not proved; no file access attempted")
        save_json(directory / "active-link.json", status)
        return await install_file(rpc, raw, directory)
    finally:
        try:
            await rpc.close()
        finally:
            with suppress(Exception):
                await asyncio.wait_for(client.disconnect(), 5)


async def run(mode, source=None):
    root = data_root()
    require_bluetooth_nas_storage(root)
    profile, security = load_profile(root), load_security(root)
    source = require_nas_path(source or Path(__file__).resolve().parents[1] / "devices" / "bangle2" / TARGET)
    if source.name != TARGET:
        raise ValueError("Only the prepared healthmon.boot.js source is allowed")
    raw = source.read_bytes()
    if not 1 <= len(raw) <= MAX_APP_BYTES:
        raise ValueError("Logger source exceeds installer bounds")
    raw.decode("ascii")
    if mode == "plan":
        save_json(root / "devices" / "bangle2" / "install-plan.json", {
            "target": TARGET, "source_sha256": hashlib.sha256(raw).hexdigest(),
            "source_length": len(raw), "prepared_at": now(), "radio_touched": False,
            "physical_steps_required": True, "install_performed": False,
        })
        return {"status": "install_plan_prepared", "details_saved_on_nas": True}
    validate_profile(profile, security, pairing=mode == "pair")
    controller = await resolve_identity(profile)
    directory = require_nas_path(root / "devices" / "bangle2" / "installations" / uuid.uuid4().hex)
    directory.mkdir(parents=True, exist_ok=False)
    save_json(directory / "operation.json", {"mode": mode, "started_at": now(), "controller": controller,
                                             "address": profile["address"], "status": "started"})
    try:
        operation = (pair_watch(root, profile, security, controller) if mode == "pair"
                     else install_watch(root, profile, controller, raw, directory))
        result = await asyncio.wait_for(operation, 180)
        save_json(directory / "result.json", {"status": result, "finished_at": now()})
        return {"status": result, "details_saved_on_nas": True}
    except BaseException as error:
        with suppress(Exception):
            save_json(directory / "failure.json", {"failed_at": now(), "error_type": type(error).__name__,
                                                    "error": str(error), "automatic_rollback": False})
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--plan", action="store_true", help="Prepare a NAS plan without Bluetooth activity (default)")
    modes.add_argument("--pair", action="store_true", help="Explicit physical passkey pairing from NAS-only profiles")
    modes.add_argument("--install", action="store_true", help="Explicit verified one-file installation; does not start logger")
    parser.add_argument("--source", type=Path, help="Generic NAS path to the prepared healthmon.boot.js")
    args = parser.parse_args(argv)
    try:
        result = asyncio.run(run("pair" if args.pair else "install" if args.install else "plan", args.source))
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


if __name__ == "__main__":
    raise SystemExit(main())
