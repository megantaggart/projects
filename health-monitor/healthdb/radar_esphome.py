"""Metadata-only MR60BHA2 ESPHome identification; no sensor subscription or writes.

Private profiles/results are NAS-only. This is not a health collector and never
opens a USB serial port, provides device time, flashes, or changes device state.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
import enum
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import sys
from uuid import uuid4

from .storage import data_root, require_nas_path


SCHEMA = "mr60bha2-esphome-identification-v1"
PROJECT = "seeedstudio.mr60bha2_kit"
MAC = re.compile(r"[0-9a-f]{12}")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
REPORTED_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,62}")
REPORTED_MAC = re.compile(r"(?:[0-9A-Fa-f]{12}|(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}|(?:[0-9A-Fa-f]{2}-){5}[0-9A-Fa-f]{2})")
LAN = tuple(ipaddress.ip_network(value) for value in
            ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))


def profile_template():
    """No identifier, credential, physical confirmation or network permission."""
    return {"schema": SCHEMA, "model": "MR60BHA2", "model_confirmed": False,
            "controller": "XIAO ESP32C6", "factory_esphome_confirmed": False,
            "metadata_identification_allowed": False, "host": "", "port": 6053,
            "connection_mode": "encrypted", "api_noise_psk": "",
            "plaintext_metadata_allowed": False, "expected_name": "",
            "expected_mac": "", "timeout_seconds": 10}


def valid_host(value):
    """Use literal private LAN addresses, avoiding DNS rebind/Internet discovery."""
    if not isinstance(value, str) or value != value.strip() or "%" in value:
        return False
    try:
        address = ipaddress.ip_address(value)
        return any(address.version == network.version and address in network for network in LAN)
    except ValueError:
        return False


def valid_key(value):
    if not isinstance(value, str) or len(value) != 44:
        return False
    try:
        raw = base64.b64decode(value, validate=True)
        # ESPHome's all-zero Noise key is a public unprovisioned key. It cannot
        # support this checker's claim that a per-device PSK authenticates peer.
        return len(raw) == 32 and any(raw) and base64.b64encode(raw).decode() == value
    except (ValueError, binascii.Error):
        return False


def profile_gates(profile):
    """Only fixed gate labels may leave the private runtime."""
    if not isinstance(profile, dict):
        return {"profile_shape": False}
    mode = profile.get("connection_mode")
    timeout = profile.get("timeout_seconds")
    key = profile.get("api_noise_psk")
    return {
        "profile_schema": profile.get("schema") == SCHEMA,
        "physical_model": profile.get("model") == "MR60BHA2" and profile.get("model_confirmed") is True,
        "controller_transport": profile.get("controller") == "XIAO ESP32C6" and profile.get("factory_esphome_confirmed") is True,
        "metadata_permission": profile.get("metadata_identification_allowed") is True,
        "private_literal_address": valid_host(profile.get("host")),
        "standard_api_port": type(profile.get("port")) is int and profile["port"] == 6053,
        "bounded_timeout": type(timeout) in (int, float) and math.isfinite(timeout) and 1 <= timeout <= 30,
        "identity_name": isinstance(profile.get("expected_name"), str) and
                         bool(NAME.fullmatch(profile["expected_name"])),
        "identity_mac": isinstance(profile.get("expected_mac"), str) and
                        bool(MAC.fullmatch(profile["expected_mac"])),
        "transport_security": (mode == "encrypted" and valid_key(key)) or
                              (mode == "plaintext-identification-only" and key == "" and
                               profile.get("plaintext_metadata_allowed") is True),
    }


def protect_runtime():
    """Fail before private profile reads unless the Linux process cannot dump/swap."""
    if sys.platform != "linux" or os.geteuid() == 0:
        raise RuntimeError("Metadata identification requires an ordinary Linux account")
    from .runtime_guard import protect_process
    protect_process()
    relative = next(line.split(":", 2)[2] for line in Path("/proc/self/cgroup").read_text().splitlines()
                    if line.startswith("0::"))
    group = (Path("/sys/fs/cgroup") / relative.lstrip("/")).resolve()
    if (not group.is_relative_to(Path("/sys/fs/cgroup")) or
            (group / "memory.swap.max").read_text().strip() != "0" or
            (group / "memory.swap.current").read_text().strip() != "0"):
        raise RuntimeError("Metadata identification requires a verified zero-swap cgroup")


def save_json(path, value):
    """Create one immutable NAS result; no local temporary file or overwrite."""
    payload = (json.dumps(value, sort_keys=True, allow_nan=False) + "\n").encode()
    if len(payload) > 1048576:
        raise ValueError("Metadata result exceeded the bounded report size")
    path = require_nas_path(path)
    require_nas_path(path.parent).mkdir(parents=True, exist_ok=True)
    with require_nas_path(path).open("xb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())


def load_profile(path=None):
    path = require_nas_path(path or data_root() / "devices" / "mr60bha2" / "esphome-profile.json")
    if not path.exists():
        save_json(path, profile_template())
    with require_nas_path(path).open("rb") as handle:
        payload = handle.read(32769)
    if len(payload) > 32768:
        raise ValueError("Metadata profile exceeded its bounded size")
    return json.loads(payload)


def metadata_value(value):
    """Keep the API model fields, not a repr that could invoke console logging."""
    if is_dataclass(value) and not isinstance(value, type):
        return metadata_value(asdict(value))
    if isinstance(value, enum.Enum):
        return metadata_value(value.value)
    if isinstance(value, dict):
        return {str(key): metadata_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [metadata_value(item) for item in value]
    if isinstance(value, bytes):
        return {"bytes_hex": value.hex()}
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float:
        return value if math.isfinite(value) else {"nonfinite_float": str(value)}
    raise TypeError("Unsupported metadata model field")


def normalized_mac(value):
    """Accept only bounded conventional MAC forms, without trimming garbage."""
    if not isinstance(value, str) or len(value) not in (12, 17) or not REPORTED_MAC.fullmatch(value):
        return None
    return value.replace(":", "").replace("-", "").lower()


def normalized_name(value):
    """Canonical ASCII device name; whitespace/control/trailing data is invalid."""
    if not isinstance(value, str) or not 1 <= len(value) <= 63 or not REPORTED_NAME.fullmatch(value):
        return None
    return value.lower()


def validate_device_identity(info, profile):
    # Upstream expected_mac is checked during a Noise handshake, not a
    # plaintext session. Always recheck the returned metadata in both modes
    # before requesting entity descriptions. This is matching evidence only;
    # plaintext peers remain unauthenticated and can forge their own metadata.
    if (not isinstance(info, dict) or
            normalized_mac(info.get("mac_address")) != profile["expected_mac"] or
            normalized_name(info.get("name")) != profile["expected_name"]):
        raise ValueError("Returned device identity is missing, invalid or does not match")


async def identify_metadata(profile, *, client_factory=None):
    """One bounded metadata session. There is deliberately no plaintext retry."""
    if not all(profile_gates(profile).values()):
        raise ValueError("Metadata identification gates are incomplete")
    if client_factory is None:
        from aioesphomeapi import APIClient
        client_factory = APIClient
    client = client_factory(profile["host"], profile["port"],
                            noise_psk=profile["api_noise_psk"] or None,
                            expected_name=profile["expected_name"],
                            expected_mac=profile["expected_mac"],
                            provide_time=False, outgoing_connection_target=False,
                            client_info="health-monitor-metadata-only")
    try:
        async with asyncio.timeout(profile["timeout_seconds"]):
            await client.connect(login=True, log_errors=False)
            info = metadata_value(await client.device_info())
            validate_device_identity(info, profile)
            entities, services = await client.list_entities_services()
            return {"schema": SCHEMA, "kind": "metadata_identification",
                    "host_receipt_utc": datetime.now(timezone.utc).isoformat(),
                    "connection_mode": profile["connection_mode"],
                    "peer_authenticated_by_psk": profile["connection_mode"] == "encrypted",
                    "states_subscribed": False, "logs_subscribed": False,
                    "device_time_provided": False, "device_settings_changed": False,
                    "api_version": metadata_value(client.api_version),
                    "device_info": info,
                    "published_project_matches": info.get("project_name") == PROJECT,
                    "entities": metadata_value(entities), "services": metadata_value(services),
                    "health_capture_enabled": False}
    finally:
        # Synchronous force close also covers failed/cancelled handshakes. No
        # server-supplied exception or cleanup detail is printed to a terminal.
        client.force_disconnect()


def preflight(path=None):
    """No sockets, discovery, serial, API client import or sensor access."""
    protect_runtime()
    profile = load_profile(path)
    ready = all(profile_gates(profile).values())
    return {"status": "metadata_preflight_ready" if ready else "metadata_preflight_incomplete",
            "identification_ready": ready, "network_opened": False,
            "health_capture_enabled": False}


async def identify_from_profile(path=None):
    protect_runtime()
    profile = load_profile(path)
    if not all(profile_gates(profile).values()):
        return {"status": "metadata_preflight_incomplete", "identification_ready": False,
                "network_opened": False, "health_capture_enabled": False}
    directory = require_nas_path(data_root() / "devices" / "mr60bha2" / "identification")
    directory.mkdir(parents=True, exist_ok=True)
    # Verify and flush NAS availability before any remote device contact.
    session = uuid4().hex
    save_json(directory / (session + "-started.json"),
              {"schema": SCHEMA, "operation": "metadata_only", "health_capture_enabled": False})
    try:
        result = await identify_metadata(profile)
    except Exception as error:
        save_json(directory / (session + "-failed.json"),
                  {"schema": SCHEMA, "error_type": type(error).__name__, "details": str(error)})
        return {"status": "metadata_identification_failed", "details_saved_on_nas": True,
                "health_capture_enabled": False}
    save_json(directory / (session + "-metadata.json"), result)
    return {"status": "metadata_saved_on_nas", "details_saved_on_nas": True,
            "health_capture_enabled": False}
