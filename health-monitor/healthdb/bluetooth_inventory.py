"""Explicit arrival diagnostics, kept on NAS; never changes Bluetooth state.

This is intentionally separate from normal collector adapter discovery. Commands
are bounded, read-only info/version queries. Missing tools or permissions leave
capabilities unknown, and USB IDs never establish a product model on their own.
"""

from datetime import datetime, timezone
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import uuid

from .bluetooth_adapter import adapter_name
from .storage import data_root, require_nas_path


USB_SYSFS = Path("/sys/bus/usb/devices")
BLUETOOTH_SYSFS = Path("/sys/class/bluetooth")
COMMAND_TIMEOUT = 8
MAX_DIAGNOSTIC_TEXT = 32768
_PERMISSION = re.compile(r"permission denied|operation not permitted|unable to open mgmt_socket|must be root|access denied|password is required|not allowed to", re.IGNORECASE)


def _read(directory, name):
    try:
        return (directory / name).read_text(encoding="utf-8", errors="replace").strip()
    except (OSError, ValueError):
        return None


def _driver(directory):
    link = directory / "driver"
    try:
        if not link.is_symlink():
            return None
        return link.resolve(strict=True).name
    except (OSError, ValueError, RuntimeError):
        return None


def _usb_inventory():
    """Read USB descriptors/sysfs only, including devices without an HCI driver.

    Serial-number files are deliberately not read. bcdDevice is the device's
    descriptor revision; it is not asserted to be TP-Link's printed HW version.
    """
    devices = []
    try:
        entries = sorted(USB_SYSFS.iterdir(), key=lambda item: item.name)
    except OSError:
        return {"status": "sysfs_unavailable", "devices": []}
    for entry in entries:
        vendor, product = _read(entry, "idVendor"), _read(entry, "idProduct")
        if vendor is None or product is None:
            continue  # USB interfaces have no device idVendor/idProduct pair.
        if not re.fullmatch(r"[0-9a-fA-F]{4}", vendor) or not re.fullmatch(r"[0-9a-fA-F]{4}", product):
            continue
        interfaces = []
        for interface in entries:
            if not interface.name.startswith(entry.name + ":"):
                continue
            interfaces.append({"name": interface.name, "driver": _driver(interface),
                               "class": _read(interface, "bInterfaceClass"),
                               "subclass": _read(interface, "bInterfaceSubClass"),
                               "protocol": _read(interface, "bInterfaceProtocol")})
        devices.append({
            "sysfs_name": entry.name, "sysfs_path": str(entry.resolve()),
            "usb_vendor": vendor.lower(), "usb_product": product.lower(),
            "bcd_device": _read(entry, "bcdDevice"), "bcd_usb": _read(entry, "bcdUSB"),
            "device_class": _read(entry, "bDeviceClass"), "manufacturer": _read(entry, "manufacturer"),
            "product_label": _read(entry, "product"), "driver": _driver(entry),
            "interfaces": interfaces, "model_identification": "requires_physical_label",
            "printed_hardware_revision": None,
        })
    return {"status": "read", "devices": devices}


def _diagnostic(binary, arguments):
    executable = shutil.which(binary)
    if executable is None:
        return {"status": "tool_missing", "available": False, "attempts": []}
    command = [executable, *arguments]
    attempts = []

    def run(value):
        try:
            completed = subprocess.run(value, capture_output=True, text=True, timeout=COMMAND_TIMEOUT,
                                       check=False, errors="replace")
            stdout, stderr = completed.stdout or "", completed.stderr or ""
            record = {"command": value, "returncode": completed.returncode,
                      "stdout": stdout[:MAX_DIAGNOSTIC_TEXT], "stderr": stderr[:MAX_DIAGNOSTIC_TEXT],
                      "truncated": len(stdout) > MAX_DIAGNOSTIC_TEXT or len(stderr) > MAX_DIAGNOSTIC_TEXT}
            attempts.append(record)
            return completed.returncode == 0, bool(_PERMISSION.search(stdout + "\n" + stderr))
        except subprocess.TimeoutExpired:
            attempts.append({"command": value, "status": "timeout"})
            return False, False
        except OSError as error:
            attempts.append({"command": value, "status": "unavailable", "error_type": type(error).__name__})
            return False, isinstance(error, PermissionError)

    succeeded, permission_denied = run(command)
    if permission_denied:
        sudo = shutil.which("sudo")
        if sudo:
            succeeded, denied_again = run([sudo, "-n", *command])
            permission_denied = not succeeded and (permission_denied or denied_again)
    status = "read" if succeeded else "permission_unavailable" if permission_denied else "command_unavailable"
    return {"status": status, "available": succeeded, "attempts": attempts}


def _successful_output(diagnostic):
    if not diagnostic["available"]:
        return None
    return next((attempt.get("stdout", "") for attempt in reversed(diagnostic["attempts"])
                 if attempt.get("returncode") == 0 and not attempt.get("truncated")), None)


def _settings(output, label):
    if output is None:
        return None
    match = re.search(r"^\s*" + re.escape(label) + r":\s*(.*)$", output, re.MULTILINE)
    return set(match[1].split()) if match else None


def _controller_inventory(adapter, usb_devices):
    name = adapter_name(adapter["name"])
    index = str(int(name[3:]))
    management = _diagnostic("btmgmt", ["--index", index, "info"])
    # BlueZ hcitool has no `version` command. hciconfig's version command reads
    # local controller revision information without changing settings.
    version = _diagnostic("hciconfig", [name, "version"])
    management_text, version_text = _successful_output(management), _successful_output(version)
    observed = re.search(r"^\s*addr\s+((?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2})\b", management_text or "", re.MULTILINE)
    identity_match = (observed[1].casefold() == adapter.get("address", "").casefold()) if observed else None
    if identity_match is not True:
        # A hotplug can reuse hciN during inspection. Preserve the raw replies,
        # but do not attach another radio's capabilities to this controller.
        management_text = version_text = None
    supported, current = _settings(management_text, "supported settings"), _settings(management_text, "current settings")
    device_path = BLUETOOTH_SYSFS / name / "device"
    try:
        resolved = device_path.resolve(strict=True)
        path_text = str(resolved)
    except (OSError, ValueError, RuntimeError):
        resolved, path_text = None, None
    matching_usb = next((item for item in usb_devices if resolved is not None
                         and resolved.is_relative_to(Path(item["sysfs_path"]))), None)
    # Prefer the closest USB device if a hub also prefixes the controller path.
    if matching_usb:
        matching_usb = max((item for item in usb_devices
                            if resolved.is_relative_to(Path(item["sysfs_path"]))),
                           key=lambda item: len(item["sysfs_path"]))
    driver = _driver(resolved) if resolved is not None else None
    if driver is None and matching_usb:
        driver = next((item["driver"] for item in matching_usb["interfaces"] if item["driver"]), matching_usb["driver"])
    def version_field(label):
        if version_text is None:
            return None
        match = re.search(r"\b" + re.escape(label) + r":\s*([^\r\n]+)", version_text)
        return match[1].strip() if match else None
    return {
        **adapter, "sysfs_device_path": path_text, "driver": driver,
        "controller_identity_match": identity_match,
        "usb_bcd_device": matching_usb["bcd_device"] if matching_usb else None,
        "usb_sysfs_name": matching_usb["sysfs_name"] if matching_usb else None,
        "le_supported": None if supported is None else "le" in supported,
        "le_enabled": None if current is None else "le" in current,
        "powered_reported": None if current is None else "powered" in current,
        "hci_version_reported": version_field("HCI Version"),
        "lmp_version_reported": version_field("LMP Version"),
        "firmware_version_verified": False,
        "btmgmt_info": management, "hciconfig_version": version,
    }


def save_inventory(report):
    import json
    path = require_nas_path(data_root() / "devices" / "bluetooth-adapter-arrival-inventory.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = require_nas_path(path.with_name(path.name + ".pending-" + uuid.uuid4().hex))
    try:
        with pending.open("x", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, allow_nan=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        require_nas_path(path)
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def inspect_bluetooth(adapters):
    """Inspect only after NAS validation, persist private report, return it locally.

    The return value is private evidence for NAS-side callers. Console callers
    must use safe_summary(), never serialize the complete report to stdout.
    """
    root = data_root()
    require_nas_path(root / "devices" / "bluetooth-adapter-arrival-inventory.json")
    usb = _usb_inventory()
    report = {"checked_at": datetime.now(timezone.utc).isoformat(), "status": "inventory_saved",
              "kernel": {"release": platform.release(), "version": platform.version(), "machine": platform.machine()},
              "usb_inventory_status": usb["status"], "usb_devices": usb["devices"],
              "adapters": [_controller_inventory(item, usb["devices"]) for item in adapters],
              "hcitool_utility_version": _diagnostic("hcitool", ["--help"]),
              "active_profile_unchanged": True, "controller_state_changed": False,
              "usb_revision_semantics": "bcdDevice descriptor value; physical printed hardware revision unconfirmed",
              "model_confirmed": False}
    save_inventory(report)
    return report


def safe_summary(report):
    adapters = report["adapters"]
    status = report["status"] if report["status"] in ("inventory_saved", "candidate_staged_not_activated") else "inventory_failed"
    return {"status": status, "adapter_count": len(adapters),
            "usb_device_count": len(report["usb_devices"]),
            "tplink_usb_radio_count": sum(item.get("usb_vendor") == "2357" for item in adapters),
            "le_capability_reported": any(item["le_supported"] is not None for item in adapters),
            "diagnostics_complete": bool(adapters) and all(item["btmgmt_info"]["available"]
                                                          and item["hciconfig_version"]["available"]
                                                          and item["le_supported"] is not None
                                                          and item["hci_version_reported"] is not None for item in adapters),
            "active_profile_unchanged": True, "details_saved_on_nas": True}
