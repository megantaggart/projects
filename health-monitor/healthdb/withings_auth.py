"""Provision and use a newly generated key for the owner's local-only scale.

No old credentials are inspected. Keys are generated and retained only on NAS.
"""

from datetime import datetime, timezone
import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import struct

from .storage import require_nas_path
from .withings_session import tlv, unpack_tlvs, mark


def canonical_address(value):
    if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}|[0-9a-fA-F]{12}", value):
        raise ValueError("Invalid device address")
    return value.replace(":", "").lower()


def protocol_address(frames):
    addresses = set()
    for kind, value in unpack_tlvs(frames):
        if kind != 257:
            continue
        position = 4  # vendor and product IDs
        if len(value) <= position:
            raise ValueError("Incomplete identification reply")
        position += 1 + value[position]  # name
        if len(value) <= position:
            raise ValueError("Identification reply lacks protocol address")
        size = value[position]
        address = value[position + 1:position + 1 + size].decode("ascii")
        if len(address) != size:
            raise ValueError("Incomplete protocol address")
        canonical_address(address)
        addresses.add(address)
    if len(addresses) != 1:
        raise ValueError("One verified protocol identity was expected")
    return addresses.pop()


def local_key(root, address, *, create=False, protocol_identity=None):
    path = require_nas_path(root / "devices" / "withings-local-auth.json")
    if not path.exists():
        if not create:
            return None
        value = {"purpose": "generated_local_scale_key", "device_address": address,
                 "account_id": secrets.randbelow(2**31 - 1) + 1,
                 "account_key": secrets.token_hex(16), "advertising_key": secrets.token_hex(16),
                 "created_at": datetime.now(timezone.utc).isoformat()}
        if protocol_identity is not None:
            canonical_address(protocol_identity)
            value["protocol_address"] = protocol_identity
        # Durably retain the exact key before sending anything to the device.
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "w") as output:
            json.dump(value, output, indent=2)
            output.flush()
            os.fsync(output.fileno())
    value = json.loads(path.read_text())
    if value.get("purpose") != "generated_local_scale_key" or canonical_address(value["device_address"]) != canonical_address(address):
        raise ValueError("Local key belongs to another purpose or device")
    for field in ("account_key", "advertising_key"):
        if not re.fullmatch(r"[0-9a-f]{32}", value.get(field, "")):
            raise ValueError("Invalid locally generated key")
    if not isinstance(value.get("account_id"), int) or not 1 <= value["account_id"] < 2**31:
        raise ValueError("Invalid local account identifier")
    if protocol_identity is not None:
        if value.get("protocol_address") is not None and canonical_address(value["protocol_address"]) != canonical_address(protocol_identity):
            raise ValueError("Verified protocol identity changed")
        if "protocol_address" not in value:
            value["protocol_address"] = protocol_identity
            pending = require_nas_path(path.with_suffix(".pending"))
            with pending.open("w") as output:
                json.dump(value, output, indent=2)
                output.flush()
                os.fsync(output.fileno())
            os.replace(pending, path)
    return value


def counted(value):
    if len(value) > 255:
        raise ValueError("Counted value too long")
    return bytes([len(value)]) + value


async def provision(exchange, record, checkpoint, root, address):
    identity = protocol_address([bytes.fromhex(raw) for raw in record["frames"]])
    value = await asyncio.to_thread(local_key, root, address, create=True, protocol_identity=identity)
    await mark(checkpoint, "provisioning_local_application_key")
    payload = tlv(309, struct.pack(">I", value["account_id"]) + counted(value["account_key"].encode("ascii")))
    payload += tlv(310, counted(value["advertising_key"].encode("ascii")))
    await exchange(308, payload)
    record["local_key_provisioned"] = True
    await mark(checkpoint, "local_application_key_configured")


async def authenticate(exchange, frames, value, address):
    challenges = [raw for kind, raw in unpack_tlvs(frames) if kind == 290]
    if len(challenges) != 1:
        raise ValueError("One authentication challenge was expected")
    data = challenges[0]
    if not data or len(data) < data[0] + 2:
        raise ValueError("Incomplete authentication challenge")
    size = data[0]
    mac = data[1:1 + size].decode("ascii")
    expected = value.get("protocol_address", address)
    if "device_address" in value and canonical_address(value["device_address"]) != canonical_address(address):
        raise ValueError("Local key is bound to a different radio device")
    if canonical_address(mac) != canonical_address(expected):
        raise ValueError("Authentication challenge is for a different device")
    challenge = data[2 + size:]
    if data[1 + size] != 16 or len(challenge) != 16:
        raise ValueError("Invalid challenge length")
    key = value["account_key"].encode("ascii")
    own_challenge = secrets.token_bytes(16)
    response = hashlib.sha1(challenge + mac.encode("ascii") + key).digest()
    payload = tlv(291, counted(response)) + tlv(290, counted(mac.encode("ascii")) + counted(own_challenge))
    replies = await exchange(296, payload, response_command=257)
    values = dict(unpack_tlvs(replies))
    expected = counted(hashlib.sha1(own_challenge + mac.encode("ascii") + key).digest())
    if 257 not in values or not hmac.compare_digest(values.get(291, b""), expected):
        raise ValueError("Scale did not authenticate with the locally provisioned key")
    return replies
