"""Body+ discovery/GATT/hello check; output evidence stays on NAS.

Protocol reference: https://github.com/totruok/openwithings
No mode deletes readings, resets the scale or contacts servers. Explicit setup
options capture stored readings, configure Bluetooth-only mode and, when requested,
provision a new local application key retained exclusively on NAS.
"""

import asyncio
import argparse
from contextlib import suppress
from datetime import datetime, timezone
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
import uuid

from .storage import data_root, require_nas_path
from .gateway_paths import gateway_name, withings_profile


def tlv(kind, payload):
    return struct.pack(">HH", kind, len(payload)) + payload


def hello():
    body = tlv(298, struct.pack(">BBI", 1, 1, 7050201)) + tlv(2344, struct.pack(">H", 35))
    return b"\x01" + struct.pack(">HH", 257, len(body)) + body


async def probe(run_id, scan_seconds=30, allow_pairing=False, complete_setup=False, provision_local=False, capture=False, continuous=False):
    from bleak import BleakClient, BleakScanner
    root = data_root()
    profile = json.loads(require_nas_path(withings_profile(root)).read_text())
    from .bluetooth_adapter import resolve_identity, require_identity
    controller = await resolve_identity(profile)
    adapter = controller['name']
    record = {"started_at": datetime.now(timezone.utc).isoformat(), "model": profile["model"], "status": "discovering", "device_info": {}, "frames": []}
    if gateway_name():
        record['gateway'] = gateway_name()
    destination = require_nas_path(root / "devices" / "discovery" / ("withings-probe-" + run_id + ".json"))
    destination.parent.mkdir(parents=True, exist_ok=True)

    write_lock = threading.Lock()
    sequence = 0
    last_written = 0

    def write_record(payload, number):
        nonlocal last_written
        with write_lock:
            if number < last_written:
                return
            pending = require_nas_path(destination.with_name(destination.name + ".pending-" + uuid.uuid4().hex))
            try:
                with pending.open("w") as output:
                    output.write(payload)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(pending, destination)
                last_written = number
            finally:
                pending.unlink(missing_ok=True)

    async def checkpoint(stage=None):
        nonlocal sequence
        if stage:
            record["stage"] = stage
            record["stage_started_at"] = datetime.now(timezone.utc).isoformat()
            record.setdefault("stage_history", []).append({"stage": stage, "at": record["stage_started_at"]})
        record["updated_at"] = datetime.now(timezone.utc).isoformat()
        sequence += 1
        await asyncio.to_thread(write_record, json.dumps(record, indent=2), sequence)

    async def heartbeat():
        while True:
            await asyncio.sleep(10)
            await checkpoint()

    client = None
    agent = None
    keep_alive = None
    connecting = None
    await checkpoint("discovering")
    try:
        if continuous:
            keep_alive = asyncio.create_task(heartbeat())
        found = asyncio.get_running_loop().create_future()
        seen_monotonic = None

        def advertisement(device, data):
            nonlocal seen_monotonic
            if device.address.lower() != profile["address"].lower() or found.done():
                return
            record["advertised_at"] = datetime.now(timezone.utc).isoformat()
            record["rssi_dbm"] = data.rssi
            seen_monotonic = time.monotonic()
            found.set_result(device)

        async with BleakScanner(detection_callback=advertisement, bluez={"adapter": adapter}):
            try:
                device = await found if continuous else await asyncio.wait_for(found, scan_seconds)
            except TimeoutError:
                device = None
        if device is None:
            record["status"] = "not_advertising"
            return record
        await require_identity(adapter, controller['address'])
        if allow_pairing:
            from .withings_agent import pairing_agent, require_pairing_storage
            require_pairing_storage(root)
            context = pairing_agent("/org/bluez/" + adapter + "/dev_" + device.address.replace(":", "_"))
            await context.__aenter__()
            agent = context
        connect_seconds = 30 if allow_pairing else 12
        client = BleakClient(device, timeout=connect_seconds)
        record["status"] = "connecting"
        record["advertisement_to_connect_seconds"] = time.monotonic() - seen_monotonic
        connecting = asyncio.create_task(client.connect())
        await checkpoint("connecting")
        await asyncio.wait_for(connecting, connect_seconds)
        record["status"] = "gatt_connected"
        await checkpoint("gatt_connected")
        if allow_pairing:
            await checkpoint("adjusting_link_timing")
            record["link_timing"] = await asyncio.to_thread(adjust_link_timing, device.address, adapter, controller['address'])
        record["services"] = [service.uuid for service in client.services]
        record["characteristics"] = [
            {"uuid": characteristic.uuid, "properties": list(characteristic.properties)}
            for service in client.services for characteristic in service.characteristics
        ]
        for short, label in (("2a24", "model_number"), ("2a26", "firmware_revision"), ("2a29", "manufacturer")):
            identifier = "0000" + short + "-0000-1000-8000-00805f9b34fb"
            if client.services.get_characteristic(identifier):
                await checkpoint("reading_" + label)
                value = await asyncio.wait_for(client.read_gatt_char(identifier), 5)
                record["device_info"][label] = bytes(value).decode(errors="replace").strip("\x00")
        characteristic = "00000024-5749-5448-0005-000000000000"
        if not client.services.get_characteristic(characteristic):
            record["status"] = "withings_characteristic_not_found"
            return record
        received = asyncio.Event()
        buffer = bytearray()
        queue = asyncio.Queue()

        def notification(_, value):
            buffer.extend(value)
            while len(buffer) >= 5:
                if buffer[0] != 1:
                    record["status"] = "unexpected_frame"
                    received.set()
                    return
                size = struct.unpack(">H", buffer[3:5])[0] + 5
                if len(buffer) < size:
                    return
                frame = bytes(buffer[:size])
                del buffer[:size]
                record["frames"].append(frame.hex())
                queue.put_nowait(frame)
                command = struct.unpack(">H", frame[1:3])[0] & 0x3FFF
                record["reply_command"] = command
                if record.get("stage") in ("sending_hello", "waiting_for_reply"):
                    record["status"] = "authentication_key_required" if command == 296 else "hello_reply_received" if command == 257 else "other_protocol_reply"
                    received.set()

        await checkpoint("subscribing")
        await asyncio.wait_for(client.start_notify(characteristic, notification), 25 if allow_pairing else 5)
        await checkpoint("sending_hello")
        # The default ATT MTU allows 20 payload bytes. WPP messages can span writes.
        payload = hello()
        for offset in range(0, len(payload), 20):
            await asyncio.wait_for(client.write_gatt_char(characteristic, payload[offset:offset + 20], response=True), 5)
        await checkpoint("waiting_for_reply")
        try:
            await asyncio.wait_for(received.wait(), 12)
        except TimeoutError:
            record["status"] = "hello_reply_timeout"
        from .withings_session import WPPExchange
        exchange = WPPExchange(client, characteristic, queue)
        if record["status"] == "authentication_key_required":
            if provision_local:
                raise RuntimeError("Local provisioning requires the physical setup window")
            from .withings_auth import local_key, authenticate
            value = await asyncio.to_thread(local_key, root, device.address)
            if value is not None:
                await checkpoint("authenticating_with_local_key")
                await authenticate(exchange, [bytes.fromhex(raw) for raw in record["frames"]], value, device.address)
                record["status"] = "authenticated"
                record["authentication_method"] = "locally_provisioned_key"
        if complete_setup and record["status"] == "hello_reply_received":
            from .withings_agent import bond_saved_on_nas
            for attempt in range(10):
                if bond_saved_on_nas(root, device.address, controller['address']):
                    record["bond_saved_on_nas"] = True
                    break
                await asyncio.sleep(0.2)
            if not record.get("bond_saved_on_nas"):
                raise RuntimeError("Pairing key was not found in NAS storage; setup acknowledgement withheld")
            from .withings_session import finish_setup
            await require_identity(adapter, controller['address'])
            provision_key = None
            if provision_local:
                from .withings_auth import provision
                async def provision_key():
                    await provision(exchange, record, checkpoint, root, device.address)
            await finish_setup(exchange, record, checkpoint, provision_key)
        elif capture and record["status"] in ("hello_reply_received", "authenticated"):
            from .withings_session import capture_measurements
            await capture_measurements(exchange, record, checkpoint)
    except Exception as error:
        record["error_stage"] = record.get("stage")
        record["error_type"] = type(error).__name__
        record["error"] = str(error)
        record["status"] = "connection_check_failed"
    finally:
        if keep_alive is not None:
            keep_alive.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await keep_alive
        if connecting is not None and not connecting.done():
            connecting.cancel()
        if client is not None:
            try:
                await asyncio.wait_for(client.disconnect(), 5)
            except Exception:
                record["disconnect_failed"] = True
        if agent is not None:
            await agent.__aexit__(None, None, None)
        await checkpoint("finished")
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scan-seconds", type=int, default=30)
    parser.add_argument("--allow-pairing", action="store_true", help="Accept Just Works pairing only after verifying NAS key storage")
    parser.add_argument("--complete-setup", action="store_true", help="Preserve stored readings, select Bluetooth-only mode, set UTC clock and acknowledge setup")
    parser.add_argument("--provision-local-key", action="store_true", help="In physical setup mode, set a newly generated NAS-only application key")
    parser.add_argument("--capture", action="store_true", help="Capture stored measurements and finish a normal sync without deletion")
    parser.add_argument("--continuous", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--run-id", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 1 <= args.scan_seconds <= 120:
        parser.error("scan-seconds must be between 1 and 120")
    if args.complete_setup and not args.allow_pairing:
        parser.error("complete-setup requires allow-pairing and verified NAS storage")
    if args.provision_local_key and not args.complete_setup:
        parser.error("provision-local-key requires complete-setup")
    if args.worker:
        # Restrict the identifier before using it in a path.
        uuid.UUID(hex=args.run_id)
        asyncio.run(probe(args.run_id, args.scan_seconds, args.allow_pairing, args.complete_setup, args.provision_local_key, args.capture, args.continuous))
        return
    record = supervised_probe(args.scan_seconds, args.allow_pairing, args.complete_setup, args.provision_local_key, args.capture)
    print(json.dumps({"status": record["status"], "firmware_available": bool(record["device_info"].get("firmware_revision")), "reply_received": bool(record["frames"]), "details_saved_on_nas": True}))


def worker_stalled(record, started, now, active_limit=180):
    """An idle scanner is allowed to wait; a dead heartbeat/session is not."""
    if not record or not record.get('updated_at'):
        return now - started > 45
    updated = datetime.fromisoformat(record['updated_at']).timestamp()
    if now - updated > 45:
        return True
    advertised = record.get('advertised_at')
    return bool(advertised and now - datetime.fromisoformat(advertised).timestamp() > active_limit)


def supervised_probe(scan_seconds, allow_pairing=False, complete_setup=False, provision_local=False, capture=False, discard_idle=False, continuous=False, on_progress=None):
    """The parent kills a stuck BLE worker even if cancellation itself stalls."""
    root = data_root()
    if allow_pairing:
        from .withings_agent import require_pairing_storage
        require_pairing_storage(root)
    run_id = uuid.uuid4().hex
    destination = require_nas_path(root / "devices" / "discovery" / ("withings-probe-" + run_id + ".json"))
    destination.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-m", "healthdb.withings_probe", "--worker", "--run-id", run_id,
               "--scan-seconds", str(scan_seconds)]
    if allow_pairing:
        command.append("--allow-pairing")
    if complete_setup:
        command.append("--complete-setup")
    if provision_local:
        command.append("--provision-local-key")
    if capture:
        command.append("--capture")
    if continuous:
        command.append("--continuous")
    # Errors may contain device addresses. Keep them off the console and local disk.
    diagnostic = require_nas_path(destination.with_suffix(".log"))
    timed_out = False
    with diagnostic.open("wb") as output:
        child = subprocess.Popen(command, stdout=output, stderr=output)
        try:
            if continuous:
                started = time.time()
                while True:
                    try:
                        child.wait(timeout=5)
                        break
                    except subprocess.TimeoutExpired:
                        progress = json.loads(destination.read_text()) if destination.exists() else {}
                        if on_progress:
                            on_progress(progress)
                        if worker_stalled(progress, started, time.time(), 300 if complete_setup else 180):
                            raise
            else:
                child.wait(timeout=scan_seconds + (240 if complete_setup else 120))
        except subprocess.TimeoutExpired:
            timed_out = True
            child.kill()
            child.wait(timeout=10)
        except BaseException:
            child.kill()
            child.wait(timeout=10)
            raise
    record = json.loads(destination.read_text()) if destination.exists() else {
        "status": "worker_failed", "device_info": {}, "frames": [], "stage": "worker_start"}
    if timed_out or child.returncode:
        record["status"] = "worker_timeout" if timed_out else "worker_failed"
        record["worker_exit_code"] = child.returncode
        destination.write_text(json.dumps(record, indent=2) + "\n")
    require_nas_path(root / "devices" / "withings-probe.json").write_text(json.dumps(record, indent=2) + "\n")
    if discard_idle and record.get("status") == "not_advertising" and not record.get("frames") and not record.get("stored_capture_frames"):
        # An empty discovery window is a replaceable status check, not a source
        # capture. Preserve every run that actually received device data.
        destination.unlink()
        if diagnostic.stat().st_size == 0:
            diagnostic.unlink()
    return record


def adjust_link_timing(address, adapter="hci0", expected_controller=None):
    """Adjust only this active link; no global defaults or other links change."""
    from .bluetooth_adapter import adapter_name, require_identity
    adapter_name(adapter)
    if expected_controller:
        asyncio.run(require_identity(adapter, expected_controller))
    connections = subprocess.run(["sudo", "-n", "hcitool", "-i", adapter, "con"], capture_output=True, text=True, timeout=3)
    for line in connections.stdout.splitlines():
        if address.upper() not in line.upper():
            continue
        match = re.search(r"\bhandle (\d+)\b", line)
        if match:
            if expected_controller:
                asyncio.run(require_identity(adapter, expected_controller))
            result = subprocess.run(
                ["sudo", "-n", "hcitool", "-i", adapter, "lecup", "--handle", match.group(1),
                 "--min", "24", "--max", "40", "--latency", "0", "--timeout", "500"],
                capture_output=True, text=True, timeout=3,
            )
            return {"status": "updated" if result.returncode == 0 else "update_failed",
                    "stdout": result.stdout, "stderr": result.stderr}
    return {"status": "active_handle_not_found"}


if __name__ == "__main__":
    main()
