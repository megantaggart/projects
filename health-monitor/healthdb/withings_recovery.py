"""Bounded adapter recovery using existing D-Bus permissions, with device guards."""

import asyncio
import json

from .storage import require_nas_path
from .gateway_paths import withings_profile


def other_connections(managed, target):
    adapter_path = target.rsplit('/dev_', 1)[0] + '/'
    return [path for path, interfaces in managed.items()
            if path.startswith(adapter_path) and path != target
            and 'Connected' in interfaces.get('org.bluez.Device1', {})
            and interfaces['org.bluez.Device1']['Connected'].value]


async def recover_adapter(root):
    from dbus_fast import BusType, Variant
    from dbus_fast.aio import MessageBus
    profile = json.loads(require_nas_path(withings_profile(root)).read_text())
    from .bluetooth_adapter import resolve_identity
    controller = await resolve_identity(profile)
    adapter_path = '/org/bluez/' + controller['name']
    target = adapter_path + '/dev_' + profile['address'].replace(':', '_')
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    properties = None
    powered_off = False
    try:
        tree = await asyncio.wait_for(bus.introspect('org.bluez', '/'), 5)
        objects = bus.get_proxy_object('org.bluez', '/', tree).get_interface('org.freedesktop.DBus.ObjectManager')
        managed = await asyncio.wait_for(objects.call_get_managed_objects(), 5)
        others = other_connections(managed, target)
        if others:
            return {'status': 'deferred_other_devices_connected', 'other_devices': len(others)}
        tree = await asyncio.wait_for(bus.introspect('org.bluez', adapter_path), 5)
        properties = bus.get_proxy_object('org.bluez', adapter_path, tree).get_interface('org.freedesktop.DBus.Properties')
        async def same_controller():
            current = await asyncio.wait_for(properties.call_get('org.bluez.Adapter1', 'Address'), 5)
            if current.value.casefold() != controller['address'].casefold():
                raise RuntimeError('Bluetooth controller identity changed; recovery aborted')
        await same_controller()
        await asyncio.wait_for(properties.call_set('org.bluez.Adapter1', 'Powered', Variant('b', False)), 5)
        powered_off = True
        await asyncio.sleep(0.3)
        await same_controller()
        await asyncio.wait_for(properties.call_set('org.bluez.Adapter1', 'Powered', Variant('b', True)), 5)
        powered_off = False
        current = await asyncio.wait_for(properties.call_get('org.bluez.Adapter1', 'Powered'), 5)
        return {'status': 'adapter_recovered' if current.value else 'adapter_still_off'}
    finally:
        if powered_off and properties is not None:
            try:
                await same_controller()
                await asyncio.wait_for(properties.call_set('org.bluez.Adapter1', 'Powered', Variant('b', True)), 5)
            except Exception:
                pass
        bus.disconnect()


def recovery_due(status, now):
    return status.get('consecutive_failures', 0) >= 2 and now - status.get('last_recovery_epoch', 0) >= 300
