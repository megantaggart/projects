"""Pure reader for Health Monitor's Bangle.js 2 UART event source.

No I/O, Bluetooth discovery or device operations happen here. Original UART
bytes must be retained on NAS by the caller before importing parsed results.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re


VERSION = "bangle-health-parser-v1"
SCHEMA = "bangle-health-v1"
PREFIX = b"HMON1 "
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_LINE_BYTES = 16384
_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")


class JSONNumber(str):
    """Original JSON number spelling, kept distinct from a JSON string."""


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def decode_json(raw: bytes):
    def constant(_value):
        raise ValueError("nonfinite_json_number")
    return json.loads(raw.decode("utf-8"), parse_int=JSONNumber, parse_float=JSONNumber,
                      parse_constant=constant, object_pairs_hook=_unique)


def _numeric(value):
    if not isinstance(value, JSONNumber) or not _NUMBER.fullmatch(value):
        return None
    try:
        result = Decimal(value)
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def _issue(row, code):
    return {"source_row": row, "code": code,
            "message": "Bangle source requires review; original UART bytes retained."}


def _verified_time(event, evidence):
    """Only use an explicit session/sequence-scoped host clock check.

    The caller supplies evidence already preserved on NAS, not a blanket trust
    boolean. This never changes a clock, applies an offset or backfills times.
    """
    if not isinstance(evidence, dict) or evidence.get("verified") is not True:
        return None
    required = ("evidence_id", "checked_at_utc", "watch_epoch_ms", "first_seq", "last_seq", "max_skew_ms")
    if any(key not in evidence for key in required):
        return None
    if not isinstance(evidence["evidence_id"], str) or not evidence["evidence_id"].strip():
        return None
    if type(evidence["first_seq"]) is not int or type(evidence["last_seq"]) is not int:
        return None
    try:
        first, last = int(evidence["first_seq"]), int(evidence["last_seq"])
        sequence = int(event["seq"])
        allowed = Decimal(str(evidence["max_skew_ms"]))
        checked_watch = Decimal(str(evidence["watch_epoch_ms"]))
        observed = datetime.fromisoformat(str(evidence["checked_at_utc"]).replace("Z", "+00:00"))
        if observed.utcoffset() != timedelta(0) or not (0 <= allowed <= 60000):
            return None
        elapsed = observed - datetime(1970, 1, 1, tzinfo=timezone.utc)
        host_ms = Decimal(elapsed.days * 86400000 + elapsed.seconds * 1000) + Decimal(elapsed.microseconds) / 1000
        if abs(checked_watch - host_ms) > allowed or not (0 <= first <= sequence <= last):
            return None
        wire_ms = _numeric(event.get("device_time_ms"))
        if wire_ms is None or wire_ms != wire_ms.to_integral_value():
            return None
        parsed = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=int(wire_ms))
        return parsed.isoformat(timespec="milliseconds")
    except (ValueError, TypeError, OverflowError, InvalidOperation):
        return None


def parse_bangle(raw: bytes, *, collection_id: str = "bangle2", clock_evidence: dict | None = None) -> dict:
    """Parse preserved live UART bytes or optional exported backlog bytes.

    ``clock_evidence`` is keyed by ephemeral watch session ID. Sequence scope and
    the full clock check are retained as provenance. Without it, device epochs
    remain in context and measurement time is unknown. Events remain distinct
    even if timestamps or numerical values happen to agree.
    """
    if not isinstance(raw, bytes) or len(raw) > MAX_SOURCE_BYTES:
        raise ValueError("Bangle source must be bytes within the size limit")
    if not isinstance(collection_id, str) or not collection_id.strip():
        raise ValueError("A collection ID is required")
    evidence = clock_evidence or {}
    result = {"observations": [], "issues": [],
              "metadata": {"parser_version": VERSION, "schema": SCHEMA,
                           "source_sha256": hashlib.sha256(raw).hexdigest(),
                           "clock_evidence": evidence, "events": 0, "duplicate_events": 0,
                           "transport_info": []},
              "provenance": {"acquisition_method": "automatic_device",
                             "source_system": "banglejs2_healthmon", "collection_id": collection_id,
                             "capture_era": "current", "review_state": "unreviewed"}}
    seen, last_sequence = {}, {}
    for row, line in enumerate(raw.splitlines(keepends=True), 1):
        if not line.strip():
            continue
        if len(line) > MAX_LINE_BYTES:
            result["issues"].append(_issue(row, "line_too_long"))
            continue
        if not line.endswith(b"\n"):
            result["issues"].append(_issue(row, "incomplete_uart_line"))
            continue
        start = line.find(PREFIX)
        if start < 0:
            result["issues"].append(_issue(row, "unrecognised_uart_line"))
            continue
        try:
            frame = decode_json(line[start + len(PREFIX):].strip())
        except (UnicodeDecodeError, ValueError, TypeError):
            result["issues"].append(_issue(row, "invalid_json"))
            continue
        if not isinstance(frame, dict):
            result["issues"].append(_issue(row, "invalid_frame"))
            continue
        if frame.get("kind") in ("info", "manifest", "chunk", "error", "security", "link_authorized"):
            if frame.get("kind") in ("info", "error", "security", "link_authorized"):
                result["metadata"]["transport_info"].append(frame)
            continue  # Transport evidence is preserved, not a health reading.
        event = frame.get("record")
        if frame.get("kind") != "event" or not isinstance(event, dict) or event.get("schema") != SCHEMA:
            result["issues"].append(_issue(row, "unsupported_event"))
            continue
        session, sequence = event.get("session_id"), event.get("seq")
        if not isinstance(session, str) or not re.fullmatch(r"[0-9a-f]{16}", session) or not isinstance(sequence, JSONNumber) or not re.fullmatch(r"\d{1,16}", sequence):
            result["issues"].append(_issue(row, "invalid_event_identity"))
            continue
        if int(sequence) > 9007199254740991:  # JavaScript's exact integer limit.
            result["issues"].append(_issue(row, "invalid_event_identity"))
            continue
        if event.get("hardware") != "BANGLEJS2" or not isinstance(event.get("firmware"), str):
            result["issues"].append(_issue(row, "unconfirmed_device_model"))
            continue
        if _numeric(event.get("device_time_ms")) is None:
            result["issues"].append(_issue(row, "invalid_device_epoch"))
            continue
        identity = (session, sequence)
        # Compare exact record evidence while allowing harmless UART whitespace.
        # The exact emitted frame distinguishes JSON numbers from strings and
        # retains numeric spelling. UART prefixes/newlines do not affect identity.
        encoded = line[start + len(PREFIX):].strip().decode("utf-8")
        if identity in seen:
            if seen[identity] == encoded:
                result["metadata"]["duplicate_events"] += 1
            else:
                result["issues"].append(_issue(row, "conflicting_event_identity"))
            continue
        seen[identity] = encoded
        number = int(sequence)
        if session in last_sequence and number != last_sequence[session] + 1:
            result["issues"].append(_issue(row, "sequence_gap_or_reordering"))
        last_sequence[session] = number
        result["metadata"]["events"] += 1
        if event.get("type") == "start":
            continue
        if event.get("type") != "health" or not isinstance(event.get("payload"), dict):
            result["issues"].append(_issue(row, "unsupported_event_type"))
            continue
        payload = event["payload"]
        measured_at = _verified_time(event, evidence.get(session))
        base_flags = ["device_summary", "summary_event_receipt_time", "summary_window_bounds_unverified",
                      "hrm_source_unverified", "not_a_raw_ppg_recording"]
        if measured_at is None:
            base_flags.append("device_clock_unverified")
        confidence = _numeric(payload.get("bpmConfidence"))
        quality = []
        if confidence is None or not 0 <= confidence <= 100:
            quality.append("heart_rate_confidence_unknown")
        elif confidence < 90:
            quality.append("heart_rate_confidence_below_90")
        if payload.get("activity") == "NOT_WORN":
            quality.append("device_reports_not_worn")
        fields = (("bpm", "Pulse", "bpm"), ("steps", "Steps", "steps"),
                  ("movement", "Bangle movement counter", None))
        for field, metric, unit in fields:
            if field not in payload:
                continue
            value = payload[field]
            numeric = _numeric(value)
            if numeric is None or numeric < 0 or (field in ("steps", "movement") and numeric != numeric.to_integral_value()):
                result["issues"].append(_issue(row, "invalid_" + field))
                continue
            if field == "bpm" and numeric == 0:
                result["issues"].append(_issue(row, "no_heart_rate_estimate"))
                continue
            flags = base_flags + (quality if field == "bpm" else [])
            if field == "movement":
                flags += ["firmware_counter_semantics", "counter_can_wrap", "unit_not_normalised"]
            result["observations"].append({
                "record_id": f"bangle2:{session}:{sequence}:{field}", "metric": metric,
                "value": value, "numeric_value": value, "unit": unit, "value_type": "numeric",
                "measured_at": measured_at, "source_kind": "home_measurement",
                "measurement_method": "Bangle.js firmware ten-minute health summary",
                "value_origin": "device_calculated", "source_row": row, "source_column": field,
                "device": {"model": "Bangle.js 2", "firmware": event["firmware"],
                           "logger_version": event.get("logger_version")},
                "context": {"event": event, "event_sha256": hashlib.sha256(encoded.encode()).hexdigest(),
                            "summary_period_seconds": 600, "sample_instant_unknown": True,
                            "timestamp_role": "summary_event_receipt", "clock_evidence": evidence.get(session),
                            "bpm_confidence": payload.get("bpmConfidence")},
                "flags": flags,
            })
    if result["issues"]:
        result["provenance"]["review_state"] = "needs_review"
    return result
