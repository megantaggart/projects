"""Optional gateway-scoped device configuration; shared readings stay on NAS."""
import os
from pathlib import Path
import re


def gateway_name():
    value = os.environ.get('HEALTHDB_GATEWAY')
    if value is not None and not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', value):
        raise ValueError('Invalid health Bluetooth gateway name')
    return value


def device_directory(root):
    gateway = gateway_name()
    return Path(root) / 'devices' / 'gateways' / gateway if gateway else Path(root) / 'devices'


def withings_profile(root):
    return device_directory(root) / 'withings-scale.json'


def bluetooth_receipt(root):
    return device_directory(root) / 'bluetooth-storage-setup.json'


def bluetooth_directory(root):
    gateway = gateway_name()
    return Path(root) / 'bluetooth-gateways' / gateway if gateway else Path(root) / 'bluetooth'
