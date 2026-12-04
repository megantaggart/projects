"""Bounded NAS-only Bangle arrival checks. Never pair, flash, erase or import DB.

The default operation is an idle preflight. Actual discovery/capture is explicit
and uses a stable NAS-profiled controller and an already authenticated NAS bond.
"""

from __future__ import annotations

import argparse
import asyncio
import configparser
from contextlib import AsyncExitStack, suppress
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid

from .bangle import SCHEMA, parse_bangle
from .bangle_transport import (ExportAssembler, FrameDecoder, UART_NOTIFY, UART_SERVICE,
                               UART_WRITE, command, security_command, write_chunks)
from .bangle_agent import reconnect_agent, wait_authenticated, watch_operation_lock, security_mode, validate_link_security, STORED_KEY_MODE
from .bluetooth_adapter import require_identity, resolve_identity
from .gateway_paths import bluetooth_directory, bluetooth_receipt, gateway_name
from .storage import data_root, require_nas_path


MAX_BYTES = 1024 * 1024
MAX_NOTIFICATIONS = 8192
QUEUE_SIZE = 128
MAX_CAPTURE_SECONDS = 1200


def bounded_capture_seconds(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError('capture-seconds must be an integer between 1 and 1200') from None
    if not 1 <= number <= MAX_CAPTURE_SECONDS:
        raise argparse.ArgumentTypeError('capture-seconds must be between 1 and 1200')
    return number


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def save_json(path, document):
    path = require_nas_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = require_nas_path(path.with_name(path.name + ".pending-" + uuid.uuid4().hex))
    try:
        with pending.open("x", encoding="utf-8") as handle:
            json.dump(document, handle, ensure_ascii=True, allow_nan=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        require_nas_path(path)
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def preserve_bytes(path, raw):
    path = require_nas_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())


def require_bluetooth_nas_storage(root):
    record = json.loads(require_nas_path(bluetooth_receipt(root)).read_text(encoding="utf-8"))
    gateway = gateway_name()
    if gateway and (record.get("gateway") != gateway
                    or record.get("bluez_directory") != str(bluetooth_directory(root))):
        raise RuntimeError("Bluetooth storage receipt belongs to another gateway")
    service = subprocess.run(["systemctl", "show", "bluetooth", "--property=MainPID", "--value"],
                             capture_output=True, text=True, timeout=5)
    try:
        live_pid = int(service.stdout.strip() or "0")
    except ValueError:
        live_pid = 0
    if (record.get("status") != "nas_bluetooth_storage_active" or service.returncode
            or type(record.get("service_pid")) is not int or record["service_pid"] <= 0
            or live_pid <= 0 or live_pid != record["service_pid"]):
        raise RuntimeError("NAS Bluetooth storage is not verified for the running service")
    require_nas_path(bluetooth_directory(root))


def bond_saved_on_nas(root, address, controller_address):
    for value in (address, controller_address):
        if not isinstance(value, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", value):
            raise ValueError("Invalid private Bluetooth identity")
    directory = require_nas_path(bluetooth_directory(root))
    for path in directory.glob(controller_address.upper() + "/" + address.upper() + "/info"):
        config = configparser.ConfigParser(interpolation=None)
        config.read_string(require_nas_path(path).read_text(encoding="utf-8"))
        key = config.get("LongTermKey", "Key", fallback="")
        if re.fullmatch(r"[0-9a-fA-F]{32}", key) and config.get("LongTermKey", "Authenticated", fallback="0") == "1":
            return True
    return False


def load_profile(root):
    return json.loads(require_nas_path(root / "devices" / "bangle2" / "profile.json").read_text(encoding="utf-8"))


def prepare_profile():
    root = data_root()
    require_bluetooth_nas_storage(root)
    path = require_nas_path(root / "devices" / "bangle2" / "profile.json")
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        document = {"model": "Bangle.js 2", "model_confirmed": False, "device_id": uuid.uuid4().hex,
                    "address": None, "adapter": "hci0", "adapter_controller_address": None,
                    "confirmed_firmware": None, "confirmed_logger_version": None,
                    "temporary_backlog_allowed": False, "clock_evidence": {}, "prepared_at": utc_now()}
        with path.open("x", encoding="utf-8") as handle:
            json.dump(document, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
    return {"status": "profile_prepared", "details_saved_on_nas": True}


async def preflight():
    root = data_root()
    require_bluetooth_nas_storage(root)
    missing = [name for name in ("bleak", "dbus_fast") if importlib.util.find_spec(name) is None]
    path = require_nas_path(root / "devices" / "bangle2" / "profile.json")
    detail = {"checked_at": utc_now(), "missing_dependencies": missing,
              "profile_exists": path.exists(), "radio_changed": False, "scanned": False}
    if path.exists() and not missing:
        profile = load_profile(root)
        if profile.get("adapter_controller_address"):
            detail["controller"] = await resolve_identity(profile)
    save_json(root / "devices" / "bangle2" / "preflight.json", detail)
    return {"status": "dependencies_missing" if missing else "preflight_ready", "details_saved_on_nas": True}


async def discover(seconds):
    root = data_root()
    require_bluetooth_nas_storage(root)
    profile = load_profile(root)
    if not profile.get("adapter_controller_address"):
        raise ValueError("Select a stable private controller identity before discovery")
    controller = await resolve_identity(profile)
    from bleak import BleakScanner
    candidates = {}
    def advertisement(device, data):
        services = [value.lower() for value in (data.service_uuids or [])]
        if UART_SERVICE in services or "bangle" in (data.local_name or "").lower():
            candidates[device.address] = {"address": device.address, "local_name": data.local_name,
                                          "service_uuids": services, "rssi_dbm": data.rssi, "seen_at": utc_now()}
    await require_identity(controller["name"], controller["address"])
    async with BleakScanner(detection_callback=advertisement, bluez={"adapter": controller["name"]}):
        await asyncio.sleep(seconds)
    save_json(root / "devices" / "bangle2" / ("discovery-" + uuid.uuid4().hex + ".json"),
              {"finished_at": utc_now(), "controller": controller,
               "candidates": list(candidates.values()), "paired": False})
    return {"status": "discovery_saved", "details_saved_on_nas": True}


def validate_info(info, profile, link_proof=None):
    security = info.get("link_security", {}) if isinstance(info, dict) else {}
    if (not isinstance(info, dict) or info.get("schema") != SCHEMA or info.get("hardware") != "BANGLEJS2"
            or info.get("firmware") != profile["confirmed_firmware"]
            or info.get("logger_version") != profile["confirmed_logger_version"]
            or not isinstance(security, dict)
            or info.get('security_proof_mode','bonded') != security_mode(profile)):
        raise ValueError("Actual logger, firmware or authenticated link differs from the confirmed profile")
    validate_link_security(security,profile,link_proof)
    if security_mode(profile)==STORED_KEY_MODE and (info.get('link_authorized') is not True or info.get('pairing_locked') is not True):
        raise ValueError('Stored-key watch authorization and pairing lock are required')
    if (info.get("mode") not in ("live_only", "bounded_backlog_and_live")
            or (profile.get("temporary_backlog_allowed") is not True and info.get("mode") != "live_only")):
        raise ValueError("Actual watch storage mode differs from the private storage choice")


async def capture_connection(client, directory, profile, seconds, *, export_backlog=False,
                             queue_size=QUEUE_SIZE, disconnected=None, handshake_complete=None):
    """Capture one connected UART; fake clients can exercise this without radio."""
    directory = require_nas_path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    document = {"started_at": utc_now(), "status": "subscribing", "notifications": [],
                "overflow_count": 0, "received_bytes": 0, "raw_durable_before_decode": True,
                "clock_written": False, "paired": False, "database_written": False, "exports": []}
    save_json(directory / "capture.json", document)
    decoder, pending, expired = FrameDecoder(), {}, set()
    queue, failed = asyncio.Queue(maxsize=queue_size), asyncio.Event()
    disconnected = disconnected or asyncio.Event()
    raw_parts = []
    deadline = asyncio.get_running_loop().time() + seconds

    def notification(_characteristic, payload):
        raw = bytes(payload)
        if (len(raw) > 4096 or document["received_bytes"] + len(raw) > MAX_BYTES
                or len(document["notifications"]) + queue.qsize() >= MAX_NOTIFICATIONS):
            document["capture_error"] = "notification_limit"
            document["overflow_count"] += 1
            failed.set()
            return
        try:
            queue.put_nowait((utc_now(), raw))
            document["received_bytes"] += len(raw)
        except asyncio.QueueFull:
            document["capture_error"] = "notification_queue_overflow"
            document["overflow_count"] += 1
            failed.set()

    def persist(index, arrived, raw):
        # Both raw evidence and its receive clock are durable before the decoder.
        preserve_bytes(directory / f"notification-{index:05d}.bin", raw)
        save_json(directory / f"notification-{index:05d}.json",
                  {"sequence": index, "received_at": arrived, "length": len(raw), "characteristic": UART_NOTIFY})

    async def consume():
        while True:
            entry = await queue.get()
            try:
                if entry is None:
                    return
                arrived, raw = entry
                index = len(document["notifications"]) + 1
                await asyncio.to_thread(persist, index, arrived, raw)
                document["notifications"].append({"sequence": index, "received_at": arrived, "length": len(raw)})
                raw_parts.append(raw)
                for frame in decoder.feed(raw):
                    request_id = frame.get("request_id")
                    if request_id is not None:
                        if request_id in expired:
                            document["late_reply_count"] = document.get("late_reply_count", 0) + 1
                            continue
                        if request_id not in pending or pending[request_id][1].done():
                            raise ValueError("Unexpected or repeated Bangle reply identity")
                        expected, future = pending[request_id]
                        if frame.get("kind") not in (expected, "error"):
                            raise ValueError("Bangle reply kind differs from request")
                        future.set_result(frame)
            except Exception:
                failed.set()
                raise
            finally:
                queue.task_done()

    worker = asyncio.create_task(consume())
    async def request(action, **kwargs):
        if failed.is_set() or worker.done():
            raise RuntimeError("Notification persistence or decoding failed")
        request_id = uuid.uuid4().hex
        kind = {"info": "info", "list": "manifest", "read": "chunk", "security": "security"}[action]
        future = asyncio.get_running_loop().create_future()
        pending[request_id] = (kind, future)
        try:
            payload = security_command(request_id) if action == "security" else command(action, request_id, **kwargs)
            for part in write_chunks(payload):
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError("Bounded Bangle capture deadline reached")
                await asyncio.wait_for(client.write_gatt_char(UART_WRITE, part, response=True), min(3, remaining))
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError("Bounded Bangle capture deadline reached")
            done, _ = await asyncio.wait([future, worker], timeout=min(5, remaining), return_when=asyncio.FIRST_COMPLETED)
            if worker in done:
                await worker
                raise RuntimeError("Notification consumer stopped")
            if future not in done:
                raise TimeoutError("Bangle reply deadline reached")
            frame = future.result()
            if frame.get("kind") == "error":
                raise ValueError("Watch rejected a read-only request")
            return frame
        finally:
            pending.pop(request_id, None)
            if not future.done():
                expired.add(request_id)
                future.cancel()

    try:
        await asyncio.wait_for(client.start_notify(UART_NOTIFY, notification), 5)
        await wait_authenticated(lambda: request("security"), profile, directory / "handshake")
        before = utc_now()
        started = time.monotonic()
        info = await request("info")
        validate_info(info, profile)
        if handshake_complete is not None:
            await handshake_complete()
        document["info"] = info
        document["clock_check"] = {"request_started_utc": before, "reply_durable_utc": utc_now(),
                                    "round_trip_seconds": time.monotonic() - started,
                                    "watch_epoch_ms": info.get("watch_epoch_ms"),
                                    "validates_prior_events": False}
        document["status"] = "capturing"
        if export_backlog:
            if profile.get("temporary_backlog_allowed") is not True:
                raise ValueError("Temporary watch buffering/export has not been enabled in the private profile")
            manifest = await request("list")
            files = manifest.get("files")
            if not isinstance(files, list) or len(files) > 64:
                raise ValueError("Invalid bounded watch manifest")
            total = 0
            for item in files:
                length = int(item["length"])
                total += length
                if total > MAX_BYTES:
                    raise ValueError("Watch export exceeds capture limit")
                assembler = ExportAssembler(item["name"], length)
                try:
                    while not assembler.complete:
                        frame = await request("read", name=assembler.name, offset=assembler.next_offset,
                                              length=min(256, assembler.length - assembler.next_offset))
                        assembler.add(frame)
                    raw = assembler.finish()
                    preserve_bytes(directory / (assembler.name + ".uart"), raw)
                    exported = parse_bangle(raw, collection_id=directory.name + ":" + assembler.name,
                                            clock_evidence=profile.get("clock_evidence", {}))
                    save_json(directory / (assembler.name + ".review.json"), exported)
                    document["exports"].append({"name": assembler.name, "length": length, "complete": True})
                except Exception:
                    preserve_bytes(directory / (assembler.name + ".partial"), bytes(assembler.data))
                    document["exports"].append({"name": assembler.name, "length": len(assembler.data), "complete": False})
                    raise
        remaining = max(0, deadline - asyncio.get_running_loop().time())
        waits = [asyncio.create_task(failed.wait()), asyncio.create_task(disconnected.wait())]
        try:
            await asyncio.wait(waits, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in waits:
                task.cancel()
            await asyncio.gather(*waits, return_exceptions=True)
        if failed.is_set():
            raise RuntimeError("Notification overflow or persistence failure")
        document["status"] = "disconnected" if disconnected.is_set() else "capture_saved"
    except Exception as error:
        document.update(status="capture_failed", error_type=type(error).__name__, error=str(error))
    finally:
        with suppress(Exception):
            await asyncio.wait_for(client.stop_notify(UART_NOTIFY), 3)
        try:
            if not worker.done():
                await asyncio.wait_for(queue.put(None), 2)
            await asyncio.wait_for(worker, 10)
        except Exception as error:
            document.update(status="capture_failed", error_type=type(error).__name__,
                            error=str(error), unpersisted_queued_notifications=queue.qsize())
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        for _expected, future in pending.values():
            future.cancel()
        source = b"".join(raw_parts)
        if source:
            preserve_bytes(directory / "uart-source.log", source)
            # All source bytes were flushed independently and as a complete source.
            parsed = parse_bangle(source, collection_id=directory.name,
                                  clock_evidence=profile.get("clock_evidence", {}))
            save_json(directory / "parsed-review.json", parsed)
            document["parsed_observations"] = len(parsed["observations"])
            document["parsing_issues"] = len(parsed["issues"])
            if document["status"] == "capture_saved" and not parsed["observations"]:
                document["status"] = "idle_identified"
            document["import_eligible"] = bool(parsed["observations"] and document.get("info")
                and document["status"] != "capture_failed" and not parsed["issues"]
                and all(item.get("measured_at") for item in parsed["observations"]))
        else:
            document["import_eligible"] = False
        document["finished_at"] = utc_now()
        save_json(directory / "capture.json", document)
    return document


async def capture(scan_seconds=15, capture_seconds=30, *, export_backlog=False, reconnects=1):
    data_root()  # Missing NAS storage is refused before taking a local radio lock.
    with watch_operation_lock():
        return await _capture(scan_seconds, capture_seconds, export_backlog=export_backlog, reconnects=reconnects)


async def _capture(scan_seconds=15, capture_seconds=30, *, export_backlog=False, reconnects=1):
    root = data_root()
    require_bluetooth_nas_storage(root)
    profile = load_profile(root)
    if (profile.get("model") != "Bangle.js 2" or profile.get("model_confirmed") is not True
            or not profile.get("device_id") or not profile.get("confirmed_firmware")
            or not profile.get("confirmed_logger_version") or not profile.get("adapter_controller_address")
            or not isinstance(profile.get("address"), str)
            or not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", profile["address"])):
        raise ValueError("Confirm physical model, installed logger, firmware and private adapter/device profile first")
    if export_backlog and profile.get("temporary_backlog_allowed") is not True:
        raise ValueError("Temporary device backlog/export requires an explicit private profile choice")
    controller = await resolve_identity(profile)
    if not bond_saved_on_nas(root, profile["address"], controller["address"]):
        raise ValueError("Selected watch requires an existing authenticated bond on this controller's NAS storage")
    from bleak import BleakClient, BleakScanner
    directory = require_nas_path(root / "devices" / "bangle2" / "captures" / uuid.uuid4().hex)
    directory.mkdir(parents=True, exist_ok=False)
    document = {"started_at": utc_now(), "controller": controller, "device_id": profile["device_id"],
                "address": profile["address"], "status": "discovering", "connections": [], "database_written": False}
    try:
        for attempt in range(reconnects + 1):
            await require_identity(controller["name"], controller["address"])
            if not bond_saved_on_nas(root, profile["address"], controller["address"]):
                raise RuntimeError("Authenticated NAS bond disappeared")
            found = asyncio.get_running_loop().create_future()
            def advertisement(device, _data):
                if device.address.casefold() == profile["address"].casefold() and not found.done():
                    found.set_result(device)
            async with BleakScanner(detection_callback=advertisement, bluez={"adapter": controller["name"]}):
                device = await asyncio.wait_for(found, scan_seconds)
            await require_identity(controller["name"], controller["address"])
            disconnected = asyncio.Event()
            client = BleakClient(device, pair=False, timeout=60, bluez={"adapter": controller["name"]},
                                 disconnected_callback=lambda _: disconnected.set())
            try:
                async with AsyncExitStack() as handshake:
                    await handshake.enter_async_context(reconnect_agent(root, profile, controller, directory / f"agent-{attempt + 1}"))
                    await asyncio.wait_for(client.connect(), 60)
                    notify = client.services.get_characteristic(UART_NOTIFY)
                    write = client.services.get_characteristic(UART_WRITE)
                    if not notify or not write or "notify" not in notify.properties or "write" not in write.properties:
                        raise ValueError("Expected Nordic UART notify/write characteristics are unavailable")
                    detail = await capture_connection(client, directory / f"connection-{attempt + 1}", profile,
                                                      capture_seconds, export_backlog=export_backlog,
                                                      disconnected=disconnected,
                                                      handshake_complete=handshake.aclose)
                document["connections"].append({"directory": f"connection-{attempt + 1}", "status": detail["status"],
                                                 "import_eligible": detail.get("import_eligible", False)})
                document["status"] = detail["status"]
                if detail["status"] != "disconnected":
                    break
            finally:
                with suppress(Exception):
                    await asyncio.wait_for(client.disconnect(), 5)
        if document["status"] == "disconnected":
            document["status"] = "reconnect_limit_reached"
    except Exception as error:
        document.update(status="capture_failed", error_type=type(error).__name__, error=str(error))
    finally:
        document["finished_at"] = utc_now()
        save_json(directory / "session.json", document)
    return {"status": document["status"], "details_saved_on_nas": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--prepare-profile", action="store_true")
    modes.add_argument("--discover", action="store_true")
    modes.add_argument("--capture", action="store_true")
    parser.add_argument("--export-backlog", action="store_true")
    parser.add_argument("--scan-seconds", type=int, default=15, choices=range(1, 121))
    parser.add_argument("--capture-seconds", type=bounded_capture_seconds, default=30, metavar="1..1200")
    parser.add_argument("--reconnects", type=int, default=1, choices=range(0, 2))
    args = parser.parse_args(argv)
    if args.export_backlog and not args.capture:
        parser.error("--export-backlog requires --capture")
    if args.prepare_profile:
        result = prepare_profile()
    elif args.discover:
        result = asyncio.run(discover(args.scan_seconds))
    elif args.capture:
        result = asyncio.run(capture(args.scan_seconds, args.capture_seconds,
                                     export_backlog=args.export_backlog, reconnects=args.reconnects))
    else:
        result = asyncio.run(preflight())
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        saved = False
        try:
            save_json(data_root() / "devices" / "bangle2" / "last-error.json",
                      {"failed_at": utc_now(), "error_type": type(error).__name__, "error": str(error)})
            saved = True
        except Exception:
            pass
        print(json.dumps({"status": "check_failed", "details_saved_on_nas": saved}))
        raise SystemExit(1)
