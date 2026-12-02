"""Bounded UA-651BLE arrival checks; every identifier/payload stays on NAS.

No controller settings, clocks, proprietary characteristics, RACP records or
services are changed. --pair is an explicit physical-setup operation for one
NAS-profiled device; normal capture requires its existing NAS bond.
"""

import argparse
import asyncio
import configparser
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import uuid

from .blood_pressure import FEATURE_UUID, MEASUREMENT_UUID, SERVICE_UUID, parse_features, parse_measurement
from .bluetooth_adapter import require_identity, resolve_identity
from .storage import data_root, require_nas_path


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def save_json(path, document):
    path = require_nas_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = require_nas_path(path.with_name(path.name + ".pending-" + uuid.uuid4().hex))
    try:
        with pending.open("x", encoding="utf-8") as handle:
            json.dump(document, handle, ensure_ascii=False, allow_nan=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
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
    """Read-only check of the existing NAS-only BlueZ deployment, not setup."""
    record = json.loads(require_nas_path(root / "devices" / "bluetooth-storage-setup.json").read_text(encoding="utf-8"))
    service = subprocess.run(["systemctl", "show", "bluetooth", "--property=MainPID", "--value"],
                             capture_output=True, text=True, timeout=5)
    if (record.get("status") != "nas_bluetooth_storage_active" or service.returncode
            or int(service.stdout.strip() or "0") != record.get("service_pid") or not record.get("service_pid")):
        raise RuntimeError("NAS Bluetooth storage needs verification for the running service")
    require_nas_path(root / "bluetooth")


def bond_saved_on_nas(root, address, controller_address):
    if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", address):
        raise ValueError("Invalid private device profile address")
    if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", controller_address):
        raise ValueError("Invalid private controller identity")
    for path in require_nas_path(root / "bluetooth").glob(controller_address.upper() + "/" + address.upper() + "/info"):
        configuration = configparser.ConfigParser(interpolation=None)
        configuration.read_string(require_nas_path(path).read_text(encoding="utf-8"))
        key = configuration.get("LongTermKey", "Key", fallback="")
        if re.fullmatch(r"[0-9a-fA-F]{32}", key):
            return True
    return False


def prepare_profile():
    root = data_root()
    require_bluetooth_nas_storage(root)
    path = require_nas_path(root / "devices" / "blood-pressure" / "profile.json")
    if not path.exists():
        document = {"model": "UA-651BLE", "model_confirmed": False, "device_id": uuid.uuid4().hex,
                    "address": None, "adapter": "hci0", "adapter_controller_address": None, "manual_variant": None,
                    "clock_validation": None, "prepared_at": utc_now()}
        # Never overwrite an established private profile.
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as handle:
            json.dump(document, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
    return {"status": "profile_prepared", "details_saved_on_nas": True}


def preflight():
    root = data_root()
    require_bluetooth_nas_storage(root)
    missing = [name for name in ("bleak", "dbus_fast") if importlib.util.find_spec(name) is None]
    save_json(root / "devices" / "blood-pressure" / "preflight.json",
              {"checked_at": utc_now(), "missing_dependencies": missing, "radio_changed": False,
               "profile_exists": require_nas_path(root / "devices" / "blood-pressure" / "profile.json").exists()})
    return {"status": "dependencies_missing" if missing else "preflight_ready", "details_saved_on_nas": True}


async def discover(seconds):
    root = data_root()
    require_bluetooth_nas_storage(root)
    from bleak import BleakScanner
    profile_path = require_nas_path(root / "devices" / "blood-pressure" / "profile.json")
    profile = json.loads(profile_path.read_text(encoding="utf-8")) if profile_path.exists() else {}
    controller = await resolve_identity(profile)
    adapter = controller["name"]
    candidates = {}
    def advertisement(device, data):
        services = [identifier.lower() for identifier in (data.service_uuids or [])]
        if SERVICE_UUID not in services and not re.search(r"ua[-_ ]?651ble", data.local_name or "", re.IGNORECASE):
            return
        candidates[device.address] = {"address": device.address, "local_name": data.local_name,
                                      "service_uuids": services, "rssi_dbm": data.rssi, "seen_at": utc_now()}
    async with BleakScanner(detection_callback=advertisement, bluez={"adapter": adapter}):
        await asyncio.sleep(seconds)
    save_json(root / "devices" / "blood-pressure" / ("discovery-" + uuid.uuid4().hex + ".json"),
              {"finished_at": utc_now(), "controller": controller, "candidates": list(candidates.values()), "pairing_attempted": False})
    return {"status": "discovery_saved", "details_saved_on_nas": True}


@asynccontextmanager
async def pairing_agent(device_path):
    from dbus_fast import BusType, DBusError
    from dbus_fast.aio import MessageBus
    from dbus_fast.service import ServiceInterface, method

    class MonitorAgent(ServiceInterface):
        def __init__(self):
            super().__init__("org.bluez.Agent1")

        def target(self, device):
            if device != device_path:
                raise DBusError("org.bluez.Error.Rejected", "Only the selected blood pressure monitor is permitted")

        @method()
        def Release(self):
            pass

        @method()
        def Cancel(self):
            pass

        @method()
        def RequestAuthorization(self, device: "o"):
            self.target(device)

        @method()
        def RequestConfirmation(self, device: "o", passkey: "u"):
            self.target(device)

        @method()
        def AuthorizeService(self, device: "o", uuid: "s"):
            self.target(device)

        @method()
        def RequestPinCode(self, device: "o") -> "s":
            raise DBusError("org.bluez.Error.Rejected", "Unexpected PIN request requires model review")

        @method()
        def RequestPasskey(self, device: "o") -> "u":
            raise DBusError("org.bluez.Error.Rejected", "Unexpected passkey request requires model review")

    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    path = "/health_monitor/blood_pressure_agent"
    manager = None
    registered = False
    try:
        bus.export(path, MonitorAgent())
        description = await bus.introspect("org.bluez", "/org/bluez")
        manager = bus.get_proxy_object("org.bluez", "/org/bluez", description).get_interface("org.bluez.AgentManager1")
        await manager.call_register_agent(path, "NoInputNoOutput")
        registered = True
        await manager.call_request_default_agent(path)
        yield
    finally:
        if registered:
            with suppress(Exception):
                await asyncio.wait_for(manager.call_unregister_agent(path), 3)
        bus.unexport(path)
        bus.disconnect()


async def capture(scan_seconds=60, capture_seconds=45, *, allow_pairing=False):
    root = data_root()
    require_bluetooth_nas_storage(root)
    profile = json.loads(require_nas_path(root / "devices" / "blood-pressure" / "profile.json").read_text(encoding="utf-8"))
    if (profile.get("model") != "UA-651BLE" or profile.get("model_confirmed") is not True
            or not profile.get("manual_variant") or not profile.get("device_id")
            or not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", profile.get("address") or "")):
        raise ValueError("Confirm the physical model/manual and private device profile before capture")
    controller = await resolve_identity(profile)
    adapter, controller_address = controller["name"], controller["address"]
    if not allow_pairing and not bond_saved_on_nas(root, profile["address"], controller_address):
        raise ValueError("Normal capture requires this monitor's existing NAS bond")
    from bleak import BleakClient, BleakScanner
    capture_id = uuid.uuid4().hex
    directory = require_nas_path(root / "devices" / "blood-pressure" / "captures" / capture_id)
    directory.mkdir(parents=True, exist_ok=False)
    destination = require_nas_path(directory / "capture.json")
    document = {"capture_id": capture_id, "started_at": utc_now(), "device": {
                    "device_id": profile["device_id"], "model": profile["model"],
                    "address": profile["address"], "manual_variant": profile["manual_variant"]},
                "adapter": adapter, "adapter_controller_address": controller_address,
                "status": "discovering", "feature_hex": None, "frames": [], "device_info": {},
                "clock_written": False, "radio_settings_changed": False,
                "att_confirmation": "managed_by_bluez_before_application_durability_can_be_guaranteed"}
    save_json(destination, document)
    found = asyncio.get_running_loop().create_future()
    failed = asyncio.Event()
    disconnected = asyncio.Event()
    active_agent = None
    client = None

    def advertisement(device, data):
        if device.address.lower() == profile["address"].lower() and not found.done():
            document["advertised_at"] = utc_now()
            found.set_result(device)

    def indication(characteristic, payload):
        # Deliberately synchronous: flush raw evidence before parsing or returning
        # from this callback. BlueZ's earlier ATT ACK is outside this guarantee.
        try:
            if len(document["frames"]) >= 256:
                raise ValueError("Bounded capture indication limit reached")
            index = len(document["frames"]) + 1
            raw = bytes(payload)
            frame_path = require_nas_path(directory / f"measurement-{index:04d}.bin")
            preserve_bytes(frame_path, raw)
            entry = {"sequence": index, "received_at": utc_now(), "characteristic": MEASUREMENT_UUID,
                     "payload_hex": raw.hex(), "raw_file": frame_path.name}
            document["frames"].append(entry)
            try:
                feature = parse_features(bytes.fromhex(document["feature_hex"])) if document["feature_hex"] else None
                entry["decoded"] = parse_measurement(raw, features=feature)
            except ValueError as error:
                entry["parse_error"] = str(error)
            save_json(destination, document)
        except BaseException as error:
            document["error_type"] = type(error).__name__
            document["error"] = str(error)
            failed.set()

    try:
        async with BleakScanner(detection_callback=advertisement, bluez={"adapter": adapter}):
            device = await asyncio.wait_for(found, scan_seconds)
        await require_identity(adapter, controller_address)
        if allow_pairing:
            active_agent = pairing_agent("/org/bluez/" + adapter + "/dev_" + profile["address"].replace(":", "_"))
            await active_agent.__aenter__()
        client = BleakClient(device, timeout=20, bluez={"adapter": adapter}, disconnected_callback=lambda _: disconnected.set())
        await asyncio.wait_for(client.connect(), 25)
        if allow_pairing:
            await asyncio.wait_for(client.pair(), 30)
        if not bond_saved_on_nas(root, profile["address"], controller_address):
            raise RuntimeError("NAS bond was not verified; measurement subscription withheld")
        document["bond_verified_on_nas"] = True
        document["services"] = [service.uuid for service in client.services]
        document["characteristics"] = [{"uuid": characteristic.uuid, "properties": list(characteristic.properties)}
                                       for service in client.services for characteristic in service.characteristics]
        measurement = client.services.get_characteristic(MEASUREMENT_UUID)
        if measurement is None or "indicate" not in measurement.properties:
            raise ValueError("Expected standard blood-pressure indication characteristic is missing")
        # Attach the indication handler before optional identity/feature reads;
        # a bonded device can begin sending its backlog as soon as subscribed.
        document["status"] = "subscribing"
        save_json(destination, document)
        await asyncio.wait_for(client.start_notify(MEASUREMENT_UUID, indication), 10)
        for short, name in (("2a29", "manufacturer"), ("2a24", "model"), ("2a26", "firmware")):
            identifier = "0000" + short + "-0000-1000-8000-00805f9b34fb"
            if client.services.get_characteristic(identifier):
                raw = bytes(await asyncio.wait_for(client.read_gatt_char(identifier), 5))
                preserve_bytes(directory / (name + ".bin"), raw)
                document["device_info"][name] = {"raw_hex": raw.hex(), "text": raw.decode("utf-8", errors="replace").strip("\x00")}
        if client.services.get_characteristic(FEATURE_UUID):
            raw = bytes(await asyncio.wait_for(client.read_gatt_char(FEATURE_UUID), 5))
            preserve_bytes(directory / "features.bin", raw)
            document["feature_hex"] = raw.hex()
            document["features"] = parse_features(raw)
        document["status"] = "capturing"
        save_json(destination, document)
        waits = [asyncio.create_task(failed.wait()), asyncio.create_task(disconnected.wait())]
        try:
            await asyncio.wait(waits, timeout=capture_seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in waits:
                task.cancel()
            await asyncio.gather(*waits, return_exceptions=True)
        if failed.is_set():
            raise RuntimeError("Raw indication persistence or capture failed; see NAS diagnostics")
        document["status"] = "capture_saved" if document["frames"] else "no_measurement_received"
    except Exception as error:
        document["status"] = "capture_failed"
        document["error_type"] = type(error).__name__
        document["error"] = str(error)
    finally:
        if client is not None:
            with suppress(Exception):
                await asyncio.wait_for(client.stop_notify(MEASUREMENT_UUID), 3)
            with suppress(Exception):
                await asyncio.wait_for(client.disconnect(), 5)
        if active_agent is not None:
            await active_agent.__aexit__(None, None, None)
        document["finished_at"] = utc_now()
        save_json(destination, document)
    return {"status": document["status"], "details_saved_on_nas": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare-profile", action="store_true")
    mode.add_argument("--discover", action="store_true")
    mode.add_argument("--capture", action="store_true")
    parser.add_argument("--pair", action="store_true", help="Explicit physical setup for the one confirmed NAS-profiled monitor")
    parser.add_argument("--scan-seconds", type=int, default=60, choices=range(1, 121), metavar="1..120")
    parser.add_argument("--capture-seconds", type=int, default=45, choices=range(1, 121), metavar="1..120")
    args = parser.parse_args(argv)
    if args.pair and not args.capture:
        parser.error("--pair requires --capture and a confirmed private device profile")
    if args.prepare_profile:
        result = prepare_profile()
    elif args.discover:
        result = asyncio.run(discover(args.scan_seconds))
    elif args.capture:
        result = asyncio.run(capture(args.scan_seconds, args.capture_seconds, allow_pairing=args.pair))
    else:
        result = preflight()
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # The outer NAS runner retains stderr privately, never dump a BLE address
        # or a measurement into this machine's console on failure.
        saved = False
        try:
            root = data_root()
            save_json(root / "devices" / "blood-pressure" / "last-error.json",
                      {"failed_at": utc_now(), "error_type": type(error).__name__, "error": str(error)})
            saved = True
        except Exception:
            pass
        print(json.dumps({"status": "check_failed", "details_saved_on_nas": saved}))
        raise SystemExit(1)
