"""Exact Bluetooth SIG 0x2A35 blood-pressure evidence, without device I/O.

UA-651BLE arrival preparation targets the standard Blood Pressure Service.
No model-specific clock command, AFib inference or physiological range is used.
"""

from collections import Counter
from datetime import datetime
from decimal import Decimal
import hashlib
import struct


PARSER_VERSION = "bluetooth-blood-pressure-v1"
SERVICE_UUID = "00001810-0000-1000-8000-00805f9b34fb"
MEASUREMENT_UUID = "00002a35-0000-1000-8000-00805f9b34fb"
FEATURE_UUID = "00002a49-0000-1000-8000-00805f9b34fb"
SPECIAL = {0x07FE: "positive_infinity", 0x07FF: "nan", 0x0800: "not_at_resolution",
           0x0801: "reserved", 0x0802: "negative_infinity"}
FEATURE_NAMES = ("body_movement", "cuff_fit", "irregular_pulse", "pulse_rate_range",
                 "measurement_position", "multiple_bonds", "e2e_crc", "user_data_service", "user_facing_time")


def decode_sfloat(raw: bytes) -> dict:
    """Decode signed 12-bit mantissa / signed 4-bit decimal exponent exactly."""
    if len(raw) != 2:
        raise ValueError("SFLOAT requires exactly two bytes")
    word = int.from_bytes(raw, "little")
    mantissa = word & 0x0FFF
    if mantissa & 0x0800:
        mantissa -= 0x1000
    exponent = word >> 12
    if exponent & 0x08:
        exponent -= 0x10
    special = SPECIAL.get(word)
    return {"raw_hex": raw.hex(), "raw_uint16": word, "mantissa": mantissa,
            "exponent": exponent, "special": special,
            "value": None if special else format(Decimal(mantissa).scaleb(exponent), "f")}


def parse_features(raw: bytes) -> dict:
    if len(raw) != 2:
        raise ValueError("Blood Pressure Feature requires exactly two bytes")
    bits = int.from_bytes(raw, "little")
    return {"raw_hex": raw.hex(), "raw_uint16": bits,
            "supported": {name: bool(bits & (1 << index)) for index, name in enumerate(FEATURE_NAMES)},
            "reserved_bits": bits & 0xFE00}


def _timestamp(raw):
    year, month, day, hour, minute, second = struct.unpack("<H5B", raw)
    result = {"raw_hex": raw.hex(), "year": year, "month": month, "day": day,
              "hour": hour, "minute": minute, "second": second, "iso": None, "error": None}
    if year == 0:
        result["error"] = "unknown_year"
        return result
    try:
        if year < 1582:
            raise ValueError("year precedes Bluetooth Date Time range")
        result["iso"] = datetime(year, month, day, hour, minute, second).isoformat(timespec="seconds")
    except ValueError:
        result["error"] = "invalid_device_timestamp"
    return result


def parse_measurement(raw: bytes, *, features: dict | None = None) -> dict:
    """Decode only a complete classic 0x2A35 indication; reject extensions."""
    if not isinstance(raw, bytes) or len(raw) < 7:
        raise ValueError("Blood Pressure Measurement requires at least seven bytes")
    flags = raw[0]
    if flags & 0xE0:
        raise ValueError("Reserved Blood Pressure Measurement flag bits are set")
    expected = 7 + (7 if flags & 2 else 0) + (2 if flags & 4 else 0) + (1 if flags & 8 else 0) + (2 if flags & 16 else 0)
    if len(raw) != expected:
        raise ValueError("Blood Pressure Measurement length disagrees with its flags")
    result = {"raw_hex": raw.hex(), "flags": flags, "unit": "kPa" if flags & 1 else "mmHg",
              "systolic": decode_sfloat(raw[1:3]), "diastolic": decode_sfloat(raw[3:5]),
              "mean_arterial_pressure": decode_sfloat(raw[5:7]), "timestamp": None,
              "pulse_rate": None, "user_id": None, "measurement_status": None, "quality_flags": []}
    position = 7
    if flags & 2:
        result["timestamp"] = _timestamp(raw[position:position + 7])
        position += 7
        if result["timestamp"]["error"]:
            result["quality_flags"].append(result["timestamp"]["error"])
    else:
        result["quality_flags"].append("device_timestamp_absent")
    if flags & 4:
        result["pulse_rate"] = decode_sfloat(raw[position:position + 2])
        position += 2
    if flags & 8:
        result["user_id"] = raw[position]
        position += 1
        if result["user_id"] == 255:
            result["quality_flags"].append("device_user_unknown")
    if flags & 16:
        bits = int.from_bytes(raw[position:position + 2], "little")
        pulse_range = (bits >> 3) & 3
        result["measurement_status"] = {
            "raw_hex": raw[position:position + 2].hex(), "raw_uint16": bits,
            "body_movement": bool(bits & 1), "cuff_too_loose": bool(bits & 2),
            "irregular_pulse": bool(bits & 4),
            "pulse_rate_range": ("within", "above", "below", "reserved")[pulse_range],
            "improper_position": bool(bits & 32), "reserved_bits": bits & 0xFFC0,
            "feature_support": features.get("supported") if features else None,
        }
        for bit, label in ((1, "body_movement_detected"), (2, "cuff_too_loose"),
                           (4, "irregular_pulse_reported"), (32, "improper_measurement_position")):
            if bits & bit:
                result["quality_flags"].append(label)
        if pulse_range:
            result["quality_flags"].append("pulse_rate_range_" + ("within", "above", "below", "reserved")[pulse_range])
        if bits & 0xFFC0:
            result["quality_flags"].append("reserved_status_bits")
        if features is None:
            result["quality_flags"].append("status_feature_support_unknown")
        else:
            for name, mask in (("body_movement", 1), ("cuff_fit", 2), ("irregular_pulse", 4),
                               ("pulse_rate_range", 24), ("measurement_position", 32)):
                if bits & mask and not features["supported"].get(name, False):
                    result["quality_flags"].append("status_feature_conflict_" + name)
    else:
        result["quality_flags"].append("measurement_status_absent")
    for name in ("systolic", "diastolic", "mean_arterial_pressure", "pulse_rate"):
        value = result[name]
        if value and value["special"]:
            result["quality_flags"].append(name + "_" + value["special"])
    return result


def parse_capture(document: dict, *, clock_verified: bool = False) -> dict:
    """Adapt preserved indications to imports; receiver time never fills device time.

    Captures retain a known device clock as naive wall time only. Verification is
    per capture, after the actual model/time behaviour has been checked. Without
    it measured_at stays unknown and original device components remain in context.
    """
    capture_id = document["capture_id"]
    device = document["device"]
    if not isinstance(capture_id, str) or not capture_id or not device.get("device_id"):
        raise ValueError("Capture and private stable device identities are required")
    observations, issues = [], []
    feature_raw = document.get("feature_hex")
    features = parse_features(bytes.fromhex(feature_raw)) if feature_raw is not None else None
    occurrences = Counter()
    for index, frame in enumerate(document.get("frames", []), 1):
        raw = bytes.fromhex(frame["payload_hex"])
        try:
            value = parse_measurement(raw, features=features)
        except ValueError as error:
            issues.append({"code": "invalid_blood_pressure_packet", "source_row": index, "message": str(error)})
            continue
        timestamp = value["timestamp"]
        known_device_time = timestamp["iso"] if timestamp else None
        measured_at = known_device_time if clock_verified else None
        base_flags = list(value["quality_flags"])
        if not clock_verified:
            base_flags.append("device_clock_unverified")
        if known_device_time:
            # Classic BLS has no sequence number. Same timestamp/payload copies
            # are candidates for replay deduplication, never guaranteed unique.
            identity = hashlib.sha256(raw).hexdigest()
            base_flags.append("classic_bls_record_identity_inferred")
        else:
            identity = f"{capture_id}:{index}"
            base_flags.append("cross_capture_deduplication_unavailable")
        occurrences[identity] += 1
        for field, metric in (("systolic", "Systolic"), ("diastolic", "Diastolic"),
                              ("mean_arterial_pressure", "MeanArterialPressure"), ("pulse_rate", "Pulse")):
            number = value[field]
            if number is None:
                continue
            if number["value"] is None:
                issues.append({"code": "unavailable_blood_pressure_value", "source_row": index,
                               "metric": metric, "special": number["special"]})
                continue
            observations.append({
                "record_id": f"{identity}:{occurrences[identity]}:{field}",
                "source_kind": "home_measurement", "metric": metric, "value": number["value"],
                "unit": "bpm" if field == "pulse_rate" else value["unit"], "value_type": "numeric",
                "measured_at": measured_at, "measurement_method": "A&D UA-651BLE oscillometric cuff / Bluetooth BLS",
                "value_origin": "device_calculated" if field == "mean_arterial_pressure" else "direct",
                "device": device,
                # Keep reception metadata on the evidence/capture, not this stable
                # context, so identical replayed device records can be linked.
                "context": {"wire": value, "wire_field": field, "mapping_version": PARSER_VERSION},
                "flags": base_flags, "source_row": index, "source_column": field,
            })
    return {"observations": observations, "issues": issues,
            "metadata": {"capture_id": capture_id, "frames_received": len(document.get("frames", [])),
                         "clock_verified_for_this_capture": clock_verified, "parser_version": PARSER_VERSION,
                         "backlog_completeness": "not_proven_by_classic_bls"},
            "provenance": {"acquisition_method": "automatic_device", "source_system": "and_ua651ble_bls",
                           "collection_id": "ua651ble-local-ble", "capture_era": "current", "review_state": "unreviewed"}}
