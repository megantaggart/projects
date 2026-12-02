"""Temporary BlueZ Just Works agent restricted to one already identified scale."""

import asyncio
import configparser
from contextlib import asynccontextmanager
import json
import subprocess

from .storage import require_nas_path
from .gateway_paths import bluetooth_directory, bluetooth_receipt, gateway_name, withings_profile


def bond_saved_on_nas(root, address, controller_address):
    if len(address) != 17 or any(c not in "0123456789abcdefABCDEF:" for c in address):
        raise ValueError("Invalid scale address")
    directory = require_nas_path(bluetooth_directory(root))
    controller = controller_address.upper() if isinstance(controller_address, str) else ''
    if len(controller) != 17 or any(c not in '0123456789ABCDEF:' for c in controller):
        raise ValueError('Invalid controller address')
    for candidate in directory.glob(controller + "/" + address.upper() + "/info"):
        config = configparser.ConfigParser(interpolation=None)
        config.read_string(require_nas_path(candidate).read_text())
        for section in ("LongTermKey", "LinkKey"):
            key = config.get(section, "Key", fallback="")
            if len(key) == 32 and all(c in "0123456789abcdefABCDEF" for c in key):
                return True
    return False


def require_pairing_storage(root):
    """Pair only while the exact NAS-verified Bluetooth process is running."""
    record = json.loads(require_nas_path(bluetooth_receipt(root)).read_text())
    if gateway_name() and (record.get('gateway') != gateway_name()
                           or record.get('bluez_directory') != str(bluetooth_directory(root))):
        raise RuntimeError('Bluetooth storage receipt belongs to another gateway')
    result = subprocess.run(
        ["systemctl", "show", "bluetooth", "--property=MainPID", "--value"],
        capture_output=True, text=True, timeout=5,
    )
    if (record.get("status") != "nas_bluetooth_storage_active" or result.returncode
            or int(result.stdout.strip() or "0") != record.get("service_pid")
            or not record.get("service_pid")):
        raise RuntimeError("NAS Bluetooth storage must be verified for the running service before pairing")


@asynccontextmanager
async def pairing_agent(device_path):
    # Optional dependencies are needed only on the collector, never in the DB.
    from dbus_fast import BusType, DBusError
    from dbus_fast.aio import MessageBus
    from dbus_fast.service import ServiceInterface, method

    class ScaleAgent(ServiceInterface):
        def __init__(self):
            super().__init__("org.bluez.Agent1")

        def require_target(self, path):
            if path != device_path:
                raise DBusError("org.bluez.Error.Rejected", "This agent accepts only the selected scale")

        @method()
        def Release(self):
            pass

        @method()
        def Cancel(self):
            pass

        @method()
        def RequestAuthorization(self, device: "o"):
            self.require_target(device)

        @method()
        def RequestConfirmation(self, device: "o", passkey: "u"):
            self.require_target(device)

        @method()
        def AuthorizeService(self, device: "o", uuid: "s"):
            self.require_target(device)

        @method()
        def RequestPinCode(self, device: "o") -> "s":
            raise DBusError("org.bluez.Error.Rejected", "PIN entry is not supported by this scale agent")

        @method()
        def RequestPasskey(self, device: "o") -> "u":
            raise DBusError("org.bluez.Error.Rejected", "Passkey entry is not supported by this scale agent")

    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    agent_path = "/health_monitor/withings_agent"
    registered = False
    manager = None
    try:
        bus.export(agent_path, ScaleAgent())
        introspection = await bus.introspect("org.bluez", "/org/bluez")
        manager = bus.get_proxy_object("org.bluez", "/org/bluez", introspection).get_interface("org.bluez.AgentManager1")
        await manager.call_register_agent(agent_path, "NoInputNoOutput")
        registered = True
        await manager.call_request_default_agent(agent_path)
        yield
    finally:
        if registered:
            try:
                await asyncio.wait_for(manager.call_unregister_agent(agent_path), 3)
            except Exception:
                pass
        bus.unexport(agent_path)
        bus.disconnect()


async def preflight():
    from .storage import data_root
    root = data_root()
    require_pairing_storage(root)
    profile = json.loads(require_nas_path(withings_profile(root)).read_text())
    from .bluetooth_adapter import resolve_identity
    controller = await resolve_identity(profile)
    path = "/org/bluez/" + controller['name'] + "/dev_" + profile["address"].replace(":", "_")
    async with pairing_agent(path):
        await asyncio.sleep(0)
    print(json.dumps({"status": "pairing_agent_ready", "details_saved_on_nas": True}))


if __name__ == "__main__":
    asyncio.run(preflight())
