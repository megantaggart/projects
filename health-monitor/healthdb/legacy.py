"""Conservative, source-preserving reader for the existing HealthDBrd CSVs.

This adapter does not call the legacy report parser or its unit converters.
Unknown values survive as text; malformed records remain visible as issues.
"""

from __future__ import annotations

import csv
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
from pathlib import Path
import re


VERSION = "legacy-csv-v1"
_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"


def _issue(row: int | None, code: str, message: str, raw_row=None, original_timestamp=None) -> dict:
    return {"source_row": row, "code": code, "message": message,
            "raw_row": raw_row, "original_timestamp": original_timestamp}


def _timestamp(value: str) -> tuple[str, list[str]]:
    value = value.strip()
    for pattern in ("%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y"):
        try:
            parsed = datetime.strptime(value, pattern)
            if pattern == "%d/%m/%Y":
                return parsed.date().isoformat(), ["date_only", "timezone_unknown"]
            return parsed.isoformat(timespec="minutes" if pattern == "%d/%m/%Y %H:%M" else "seconds"), ["timezone_unknown"]
        except ValueError:
            pass
    # This exact typo occurs in OtherMetrics.csv. The punctuation and four-digit
    # time are explicit; a missing hour/minute or impossible time is not guessed.
    repaired = re.fullmatch(r"(\d{1,2}/\d{1,2}/\d{4})\.\s+(\d{2})(\d{2})", value)
    if repaired:
        parsed = datetime.strptime(" ".join((repaired[1], f"{repaired[2]}:{repaired[3]}")), "%d/%m/%Y %H:%M")
        return parsed.isoformat(timespec="minutes"), ["timestamp_repaired", "timezone_unknown"]
    # Camera timestamps already use ISO. Require the date/time delimiter so
    # ambiguous compact date strings are never interpreted by fromisoformat.
    if re.match(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2})?$", value) or re.match(
        r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}", value
    ):
        if len(value) == 10:
            parsed = datetime.strptime(value, "%Y-%m-%d")
            return parsed.date().isoformat(), ["date_only", "timezone_unknown"]
        parsed = datetime.fromisoformat(value)
        flags = [] if parsed.tzinfo is not None else ["timezone_unknown"]
        timespec = "seconds" if re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}", value) else "minutes"
        return parsed.isoformat(timespec="auto" if parsed.microsecond else timespec), flags
    raise ValueError("date does not match a supported explicit format")


def _numeric(value: str) -> str | None:
    if not re.fullmatch(_NUMBER, value.strip()):
        return None
    try:
        number = Decimal(value.strip())
        if not number.is_finite():
            return None
        return value.strip()
    except (InvalidOperation, ValueError, OverflowError):
        return None


def _value_fields(value: str, header: str, strip: bool) -> dict:
    if strip:
        return {"value_type": "category", "numeric_value": None, "qualifier": None}
    bound = re.fullmatch(rf"\s*(<=|>=|<|>|≤|≥)\s*({_NUMBER})\s*", value)
    if bound:
        return {"value_type": "numeric", "numeric_value": _numeric(bound[2]), "qualifier": {"≤": "<=", "≥": ">="}.get(bound[1], bound[1])}
    if value.strip().upper() in ("HI", "LO"):
        # Definitions belong to this exact column, never a global dictionary.
        definition = re.search(
            rf"\b{value.strip()}\s+is\s*(<=|>=|<|>|≤|≥)\s*({_NUMBER})(?=\s*(?:,|$))",
            header,
            re.IGNORECASE,
        )
        if definition:
            return {"value_type": "numeric", "numeric_value": _numeric(definition[2]), "qualifier": {"≤": "<=", "≥": ">="}.get(definition[1], definition[1])}
        return {"value_type": "category", "numeric_value": None, "qualifier": value.strip().upper()}
    number = _numeric(value)
    return {"value_type": "numeric" if number is not None else "category", "numeric_value": number, "qualifier": None}


def parse_legacy(path: Path, raw: bytes) -> dict:
    """Return observations, issues and static metadata without altering inputs.

    Record identity depends on the row contents, duplicate occurrence and exact
    original column. It remains stable if more records are appended or inserted.
    The caller must scope that identity to a source stream when deduplicating.
    """
    result: dict = {"observations": [], "issues": [], "metadata": {"parser_version": VERSION}}
    issues = result["issues"]
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        issues.append(_issue(None, "invalid_encoding", "Expected UTF-8 CSV; source preserved without parsing."))
        return result
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        headers = next(reader)
    except StopIteration:
        issues.append(_issue(None, "empty_file", "Empty CSV has no records or header."))
        return result
    except csv.Error as exc:
        issues.append(_issue(reader.line_num, "invalid_csv", str(exc)))
        return result
    result["metadata"]["headers"] = headers
    normalized = [h.strip().lower() for h in headers]
    if len(set(normalized)) != len(normalized):
        issues.append(_issue(reader.line_num, "duplicate_headers", "Duplicate CSV headers are ambiguous; no rows parsed.", headers))
        return result
    static = Path(path).stem.lower() == "myinfo"
    strip = {"timestamp", "name", "value", "units"}.issubset(normalized)
    if static:
        if not {"field", "value", "units"}.issubset(normalized):
            issues.append(_issue(reader.line_num, "unknown_layout", "Static metadata requires field,value,units columns.", headers))
            return result
        result["metadata"]["static_rows"] = []
    elif not strip and "date" not in normalized:
        issues.append(_issue(reader.line_num, "unknown_layout", "Expected Date or timestamp,name,value,units columns.", headers))
        return result
    date_column = None if static else normalized.index("timestamp" if strip else "date")
    seen: dict[str, int] = {}
    try:
        for row in reader:
            row_number = reader.line_num
            if not row or all(not cell.strip() for cell in row):
                issues.append(_issue(row_number, "blank_row", "Blank CSV row omitted.", row))
                continue
            original_row = row[:]
            original_timestamp = row[date_column] if date_column is not None and date_column < len(row) else None
            row_flags: list[str] = []
            if len(row) < len(headers) and all(h in ("comments", "comment") for h in normalized[len(row):]):
                row = row + [""] * (len(headers) - len(row))
                row_flags.append("trailing_comments_absent")
                issues.append(_issue(row_number, "trailing_comments_absent", "Absent trailing comments represented as blank; original row retained.", original_row, original_timestamp))
            elif len(row) != len(headers):
                issues.append(_issue(row_number, "row_width", f"Expected {len(headers)} fields, found {len(row)}; row quarantined.", original_row, original_timestamp))
                continue
            if static:
                result["metadata"]["static_rows"].append({"source_row": row_number, "values": dict(zip(headers, row)), "raw_row": original_row})
                continue
            try:
                measured_at, date_flags = _timestamp(row[date_column])
            except ValueError:
                issues.append(_issue(row_number, "invalid_date", "Date is invalid or unsupported; row quarantined.", original_row, original_timestamp))
                continue
            if "timestamp_repaired" in date_flags:
                issues.append(_issue(row_number, "timestamp_repaired", "Explicit dd/mm/yyyy. HHMM timestamp repaired; original retained.", original_row, original_timestamp))
            row_digest = hashlib.sha256(json.dumps(original_row, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
            seen[row_digest] = seen.get(row_digest, 0) + 1
            occurrence = seen[row_digest]
            comments = {headers[i]: row[i] for i, h in enumerate(normalized) if h in ("comments", "comment")}
            if strip:
                cells = [(normalized.index("value"), row[normalized.index("name")], row[normalized.index("units")])]
                if not cells[0][1].strip():
                    issues.append(_issue(row_number, "missing_metric", "Strip metric name is blank; row quarantined.", original_row, original_timestamp))
                    continue
            else:
                cells = [(i, header, (re.search(r"\(([^()]*)\)", header).group(1) if re.search(r"\(([^()]*)\)", header) else None)) for i, header in enumerate(headers) if i != date_column and normalized[i] not in ("comments", "comment")]
            for index, metric, unit in cells:
                value = row[index]
                if not value.strip():
                    continue
                flags = row_flags + date_flags + ["legacy_device_unconfirmed"]
                if strip:
                    flags += ["legacy_camera_estimate", "calibration_and_timing_unverified"]
                if not unit or not unit.strip():
                    flags.append("unit_not_recorded")
                if any(word in metric.lower() for word in ("hemoglobin", "haemoglobin", "hematocrit", "haematocrit")):
                    flags.append("direct_or_device_calculated_unconfirmed")
                result["observations"].append({
                    "record_id": f"{row_digest}:{occurrence}:{headers[index]}",
                    "metric": metric,
                    "value": value,
                    "unit": unit if unit and unit.strip() else None,
                    "measured_at": measured_at,
                    "source_kind": "urine_strip_camera" if strip else "home_measurement",
                    "value_origin": "estimated" if strip else "unknown",
                    "measurement_method": "legacy camera colour classification" if strip else "historical record; device method unconfirmed",
                    "source_row": row_number,
                    "source_column": headers[index],
                    "context": {"raw_row": original_row, "original_header": headers[index], "original_metric": metric, "original_timestamp": row[date_column], "comments": comments},
                    "flags": flags,
                    **_value_fields(value, metric, strip),
                })
    except csv.Error as exc:
        issues.append(_issue(reader.line_num, "invalid_csv", f"Malformed CSV; remaining rows not parsed: {exc}"))
    return result
