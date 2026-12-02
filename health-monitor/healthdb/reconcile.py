"""Read-only, conservative comparison of workbook rows with historical CSV rows.

This module performs no I/O and never merges or changes observations.  Its result
contains source detail and belongs on the NAS when used with real measurements.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
import re

from .legacy import _timestamp


VERSION = "workbook-csv-comparison-v1"
_PROFILES = {
    "blood_pressure": (
        ("h", "pulse", "bpm", True),
        ("s", "systolic", "mmHg", True),
        ("d", "diastolic", "mmHg", True),
    ),
    "body_composition": (
        ("Weight (kg)", "weight", "kg", False),
        ("Fat mass(kg)", "fat mass", "kg", False),
        ("Bone mass(kg)", "bone mass", "kg", False),
        ("Muscle mass(kg)", "muscle mass", "kg", False),
        ("Hydration(kg)", "water mass", "kg", True),
    ),
}
_STATUSES = (
    "header", "blank", "already_present", "probable_duplicate",
    "date_only_match", "conflict", "not_found", "needs_review",
)


def _label(value) -> str:
    """Only harmless case/spacing differences are normalised, never units."""
    text = " ".join(str(value).split()).casefold()
    return re.sub(r"\s*\(\s*([^()]*)\s*\)\s*", r"(\1)", text)


def _value(cell: dict | None):
    return None if cell is None else cell.get("value")


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _formula(cell: dict) -> bool:
    return cell.get("formula") is not None or cell.get("type") == "formula"


def _number(value) -> Decimal | None:
    if _blank(value) or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    return number if number.is_finite() else None


def _time(value) -> dict:
    timestamp, flags = _timestamp(str(value))
    date_only = "date_only" in flags
    if date_only:
        return {"value": timestamp, "day": timestamp, "precision": "day", "key": timestamp}
    parsed = datetime.fromisoformat(timestamp)
    precision = "microsecond" if parsed.microsecond else (
        "second" if re.search(r"[T ]\d{2}:\d{2}:\d{2}", timestamp) else "minute"
    )
    # Keep the explicit offset in the key. Different zones are not silently
    # treated as the same recorded local measurement time.
    return {"value": timestamp, "day": timestamp[:10], "precision": precision,
            "key": parsed.replace(tzinfo=None).isoformat(),
            "offset": str(parsed.utcoffset()) if parsed.tzinfo is not None else None}


def _same_time(first: dict, second: dict) -> bool:
    return (first["precision"] != "day" and second["precision"] != "day"
            and first["key"] == second["key"]
            and first.get("offset") == second.get("offset")) or (
                first["precision"] == second["precision"] == "day"
                and first["day"] == second["day"])


def _source_metric(metric) -> str:
    text = str(metric).strip()
    explicit_unit = re.fullmatch(r"(.*?)\s*\([^()]*\)\s*", text)
    return _label(explicit_unit[1] if explicit_unit else text)


def _source_rows(collections: list[dict]) -> tuple[list[dict], list[dict]]:
    rows = []
    issues = []
    for collection in collections:
        grouped = {}
        for observation in collection.get("observations", []):
            key = (observation.get("source_row"), observation.get("measured_at"))
            grouped.setdefault(key, []).append(observation)
        for (source_row, measured_at), observations in grouped.items():
            try:
                stamp = _time(measured_at)
            except (TypeError, ValueError, OverflowError):
                issues.append({"collection_id": collection.get("collection_id"),
                               "source_row": source_row, "reason": "invalid_source_timestamp",
                               "record_ids": [o.get("record_id") for o in observations]})
                continue
            rows.append({"collection_id": collection.get("collection_id"),
                         "source_row": source_row, "timestamp": stamp,
                         "observations": observations})
    return rows, issues


def _header(cells: dict) -> dict | None:
    columns = {}
    duplicates = []
    for column, cell in cells.items():
        if _blank(_value(cell)):
            continue
        label = _label(_value(cell))
        if label in columns:
            duplicates.append(label)
        columns[label] = column
    if "date" not in columns:
        return None
    scores = {name: sum(_label(field[0]) in columns for field in fields)
              for name, fields in _PROFILES.items()}
    best = max(scores, key=scores.get)
    if not scores[best]:
        return None
    fields = _PROFILES[best]
    missing = [field[0] for field in fields if _label(field[0]) not in columns]
    known = {"date", "comments", "comment"} | {_label(field[0]) for field in fields}
    return {"profile": best, "columns": columns, "missing_columns": missing,
            "duplicate_columns": duplicates,
            "formula_header": any(_formula(cell) for cell in cells.values()),
            "unknown_columns": {label: column for label, column in columns.items() if label not in known}}


def _compare(measurements: list[dict], source: dict, comments: dict) -> dict:
    comparisons = []
    reasons = []
    equal = True
    uncertain = False
    for measurement in measurements:
        candidates = [o for o in source["observations"]
                      if _source_metric(o.get("metric", "")) == measurement["source_metric"]]
        comparison = {"column": measurement["column"], "header": measurement["header"],
                      "inferred_mapping": measurement["inferred_mapping"],
                      "source_records": [{"record_id": o.get("record_id"), "metric": o.get("metric"),
                                          "unit": o.get("unit"), "value": o.get("value"),
                                          "context": o.get("context"), "flags": o.get("flags", [])}
                                         for o in candidates]}
        if len(candidates) > 1:
            comparison["status"] = "ambiguous_source_metric"
            uncertain = True
            equal = False
        elif not candidates:
            comparison["status"] = "equal_blank" if measurement["blank"] else "missing_source_metric"
            equal = equal and measurement["blank"]
        else:
            original = candidates[0]
            # Compare explicit units exactly; do not convert or infer from a
            # matching-looking metric name.
            if original.get("unit") != measurement["source_unit"]:
                comparison["status"] = "different_units"
                equal = False
                uncertain = True
            elif measurement["blank"]:
                comparison["status"] = "blank_vs_value"
                equal = False
            elif original.get("qualifier") or _number(original.get("value")) is None:
                comparison["status"] = "source_not_exact_numeric"
                equal = False
                uncertain = True
            elif measurement["number"] == _number(original.get("value")):
                comparison["status"] = "equal"
            else:
                comparison["status"] = "different_value"
                equal = False
        if comparison["status"] not in ("equal", "equal_blank"):
            reasons.append(comparison["status"])
        comparisons.append(comparison)
    # Blank/absent comments are equivalent. Any nonblank context difference is
    # retained and prevents an explicit-name match becoming already_present.
    workbook_comments = tuple(value for value in comments.values() if not _blank(value))
    source_comments = {tuple(value for value in (o.get("context") or {}).get("comments", {}).values()
                             if not _blank(value)) for o in source["observations"]}
    comments_match = source_comments == {workbook_comments}
    if not comments_match:
        reasons.append("different_comments")
    return {"collection_id": source["collection_id"], "source_row": source["source_row"],
            "record_ids": [o.get("record_id") for o in source["observations"]],
            "measured_at": source["timestamp"]["value"],
            "time_precision": source["timestamp"]["precision"],
            "values_match": equal, "comments_match": comments_match, "requires_review": uncertain,
            "reasons": sorted(set(reasons)), "comparisons": comparisons}


def compare_workbook(workbook: dict, collections: list[dict]) -> dict:
    """Return every workbook row's classification without changing any input.

    ``already_present`` means all known workbook fields agree with a historical
    source row by explicit name/unit/time. It is evidence for human review, never
    an instruction to remove or merge anything. Abbreviated BP and hydration
    mappings always remain probable duplicates when their active values match.
    """
    sources, source_issues = _source_rows(collections)
    results = []
    for sheet in workbook.get("sheets", []):
        layout = None
        for row in sheet.get("rows", []):
            cells = row.get("cells", {})
            result = {"sheet": sheet.get("name"), "row": row.get("row_number"),
                      "status": "needs_review", "reasons": [], "matched_sources": []}
            results.append(result)
            if not any(not _blank(_value(cell)) or _formula(cell) for cell in cells.values()):
                result["status"] = "blank"
                continue
            discovered = _header(cells)
            if discovered is not None:
                layout = discovered
                result.update({"status": "header", "profile": layout["profile"],
                               "missing_columns": layout["missing_columns"],
                               "duplicate_columns": layout["duplicate_columns"],
                               "unknown_columns": layout["unknown_columns"]})
                if any(_formula(cell) for cell in cells.values()):
                    result["status"] = "needs_review"
                    result["reasons"].append("formula")
                continue
            if layout is None:
                result["reasons"].append("unknown_layout")
                continue
            result["profile"] = layout["profile"]
            if layout["missing_columns"]:
                result["reasons"].append("missing_columns")
                result["missing_columns"] = layout["missing_columns"]
            if layout["duplicate_columns"]:
                result["reasons"].append("duplicate_columns")
            if layout["formula_header"]:
                result["reasons"].append("formula_header")
            if any(_formula(cell) for cell in cells.values()):
                result["reasons"].append("formula")
            if any(cell.get("type") in ("e", "date_error") for cell in cells.values()):
                result["reasons"].append("invalid_cell_evidence")
            populated_unknown = [column for column in layout["unknown_columns"].values()
                                 if not _blank(_value(cells.get(column)))]
            if populated_unknown:
                result["reasons"].append("unmapped_columns")
                result["unmapped_columns"] = populated_unknown
            mapped_columns = set(layout["columns"].values())
            extra_columns = [column for column, cell in cells.items()
                             if column not in mapped_columns and not _blank(_value(cell))]
            if extra_columns:
                result["reasons"].append("unheaded_columns")
                result["unheaded_columns"] = extra_columns
            date_cell = cells.get(layout["columns"]["date"], {})
            date_value = date_cell.get("date_value")
            if _blank(date_value):
                date_value = _value(date_cell)
            result["original_date"] = _value(date_cell)
            try:
                stamp = _time(date_value)
                result["measured_at"] = stamp["value"]
                result["time_precision"] = stamp["precision"]
            except (TypeError, ValueError, OverflowError):
                result["reasons"].append("invalid_date")
                stamp = None
            measurements = []
            for header, metric, unit, inferred in _PROFILES[layout["profile"]]:
                column = layout["columns"].get(_label(header))
                if column is None:
                    continue
                value = _value(cells.get(column))
                if not _blank(cells.get(column, {}).get("date_value")):
                    result["reasons"].append("date_formatted_measurement")
                number = _number(value)
                measurements.append({"column": column, "header": header,
                                     "value": value, "blank": _blank(value), "number": number,
                                     "source_metric": metric, "source_unit": unit,
                                     "inferred_mapping": inferred})
                if not _blank(value) and number is None:
                    result["reasons"].append("nonnumeric_measurement")
            # Decimal instances remain internal; report values preserve the
            # original input type and spelling for JSON serialization.
            result["measurements"] = [{k: v for k, v in m.items() if k != "number"} for m in measurements]
            result["comments"] = {label: _value(cells.get(column))
                                  for label, column in layout["columns"].items()
                                  if label in ("comment", "comments")}
            if not any(not m["blank"] for m in measurements):
                result["reasons"].append("no_measurements")
            if result["reasons"]:
                result["reasons"] = sorted(set(result["reasons"]))
                continue
            relevant_metrics = {m["source_metric"] for m in measurements}
            same_day = [source for source in sources if source["timestamp"]["day"] == stamp["day"]
                        and any(_source_metric(o.get("metric", "")) in relevant_metrics
                                for o in source["observations"])]
            exact = [source for source in same_day if _same_time(stamp, source["timestamp"])]
            date_only = [source for source in same_day
                         if "day" in (stamp["precision"], source["timestamp"]["precision"])
                         and not _same_time(stamp, source["timestamp"])]
            selected = exact if exact else date_only
            result["matched_sources"] = [_compare(measurements, source, result["comments"]) for source in selected]
            if not selected:
                result["status"] = "not_found"
                if same_day:
                    result["reasons"].append("different_recorded_time")
            elif not exact:
                result["status"] = "date_only_match"
                result["reasons"].append("timestamp_precision_requires_review")
            elif any(match["requires_review"] for match in result["matched_sources"]):
                result["status"] = "needs_review"
                result["reasons"].append("source_comparison_requires_review")
            elif not all(match["values_match"] for match in result["matched_sources"]):
                result["status"] = "conflict"
                result["reasons"].append("same_time_different_measurements")
            elif any(m["inferred_mapping"] and not m["blank"] for m in measurements):
                result["status"] = "probable_duplicate"
                result["reasons"].append("inferred_metric_mapping")
            elif not all(match["comments_match"] for match in result["matched_sources"]):
                result["status"] = "probable_duplicate"
                result["reasons"].append("different_comments")
            else:
                result["status"] = "already_present"
            if len(selected) > 1:
                result["reasons"].append("multiple_source_rows")
    counts = Counter(row["status"] for row in results)
    return {"version": VERSION,
            "summary": {"total_rows": len(results), **{status: counts[status] for status in _STATUSES}},
            "rows": results, "source_issues": source_issues}
