"""Stable BlueZ adapter selection; identities and inventories stay on NAS."""

import asyncio
import re
from pathlib import Path


def adapter_name(value):
    if not isinstance(value, str) or not re.fullmatch(r'hci\d+', value):
        raise ValueError('Invalid Bluetooth adapter name')
    return value


def choose_adapter(adapters, profile):
    preferred = profile.get('adapter_controller_address')
    if preferred:
        if not isinstance(preferred, str) or not re.fullmatch(r'(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}', preferred):
            raise ValueError('Invalid saved Bluetooth controller identity')
        matches = [item for item in adapters if item['address'].casefold() == preferred.casefold()]
        if len(matches) != 1:
            raise RuntimeError('The selected Bluetooth adapter is unavailable or ambiguous; fallback is disabled')
        return adapter_name(matches[0]['name'])
    return adapter_name(profile.get('adapter', 'hci0'))


async def list_adapters():
    from dbus_fast import BusType
    from dbus_fast.aio import MessageBus
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    try:
        tree = await asyncio.wait_for(bus.introspect('org.bluez', '/'), 5)
        manager = bus.get_proxy_object('org.bluez', '/', tree).get_interface('org.freedesktop.DBus.ObjectManager')
        managed = await asyncio.wait_for(manager.call_get_managed_objects(), 5)
        adapters = []
        for path, interfaces in managed.items():
            properties = interfaces.get('org.bluez.Adapter1')
            if properties is None:
                continue
            name = adapter_name(path.rsplit('/', 1)[-1])
            item = {'name': name, 'address': properties['Address'].value,
                    'powered': properties['Powered'].value, 'usb_vendor': None, 'usb_product': None}
            device = Path('/sys/class/bluetooth', name, 'device').resolve()
            for parent in (device, *device.parents):
                if (parent/'idVendor').is_file() and (parent/'idProduct').is_file():
                    item.update(usb_vendor=(parent/'idVendor').read_text().strip().lower(),
                                usb_product=(parent/'idProduct').read_text().strip().lower(),
                                usb_device_path=str(parent))
                    break
            adapters.append(item)
        return adapters
    finally:
        bus.disconnect()


async def resolve_adapter(profile):
    return choose_adapter(await list_adapters() if profile.get('adapter_controller_address') else [], profile)


async def resolve_identity(profile):
    adapters = await list_adapters()
    name = choose_adapter(adapters, profile)
    matches = [item for item in adapters if item['name'] == name]
    if len(matches) != 1:
        raise RuntimeError('Selected Bluetooth controller is unavailable')
    return matches[0]


async def require_identity(name, expected):
    current = await resolve_identity({'adapter': name})
    if current['address'].casefold() != expected.casefold():
        raise RuntimeError('Bluetooth controller identity changed; operation aborted')
