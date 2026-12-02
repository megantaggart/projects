"""Read cached cell evidence from an XLSX package without executing its contents.

Only ZIP/XML in the supplied bytes is read. Formulas, macros, connections and
external relationships are never evaluated. Numeric text is never float-cast.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, ROUND_HALF_UP, localcontext
from io import BytesIO
import posixpath
import re
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile


MAX_MEMBERS = 2048
MAX_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
MAX_MEMBER_BYTES = 32 * 1024 * 1024
MAX_CELLS = 250_000
MAX_ROWS = 250_000
MAX_SHARED_STRINGS = 250_000

# Stable, commonly used built-in formats. Unknown/localized built-ins stay
# numeric unless a custom formatCode in the workbook describes their meaning.
BUILTIN_FORMATS = {
    0: "General", 1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00",
    9: "0%", 10: "0.00%", 11: "0.00E+00", 12: "# ?/?", 13: "# ??/?",
    14: "mm-dd-yy", 15: "d-mmm-yy", 16: "d-mmm", 17: "mmm-yy",
    18: "h:mm AM/PM", 19: "h:mm:ss AM/PM", 20: "h:mm", 21: "h:mm:ss",
    22: "m/d/yy h:mm", 45: "mm:ss", 46: "[h]:mm:ss", 47: "mmss.0",
    49: "@",
}


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _children(node, name):
    return [child for child in node if _local(child.tag) == name]


def _child(node, name):
    return next((child for child in node if _local(child.tag) == name), None)


def _xml(archive, name):
    try:
        payload = archive.read(name)
    except KeyError as exc:
        raise ValueError(f"XLSX package is missing {name}") from exc
    if len(payload) > MAX_MEMBER_BYTES:
        raise ValueError("XLSX XML member exceeds the size limit")
    # This reader has no need for XML document types or entities. Reject them
    # before the parser sees expansion declarations, including UTF-16 XML.
    probe = payload.replace(b"\x00", b"").upper()
    if b"<!DOCTYPE" in probe or b"<!ENTITY" in probe:
        raise ValueError("XLSX XML document types/entities are unsupported")
    try:
        return ET.fromstring(payload)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid XML in XLSX member {name}") from exc


def _resolve(base, target):
    target = unquote(target)
    url = urlsplit(target)
    if url.scheme or url.netloc or url.query or url.fragment or "\\" in target or "\x00" in target:
        raise ValueError("External or invalid XLSX relationship target")
    name = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join(posixpath.dirname(base), target))
    if name in ("", ".", "..") or name.startswith("../"):
        raise ValueError("XLSX relationship leaves the package")
    return name


def _relationships(archive, base):
    name = posixpath.join(posixpath.dirname(base), "_rels", posixpath.basename(base) + ".rels") if base else "_rels/.rels"
    if name not in archive.namelist():
        return {}
    result = {}
    for item in _children(_xml(archive, name), "Relationship"):
        identity = item.get("Id")
        if not identity or identity in result:
            raise ValueError("Missing or duplicate XLSX relationship ID")
        result[identity] = dict(item.attrib)
    return result


def _internal_target(base, relationship):
    if relationship.get("TargetMode", "").lower() == "external":
        raise ValueError("External XLSX worksheet/resource is not followed")
    if not relationship.get("Target"):
        raise ValueError("XLSX relationship has no target")
    return _resolve(base, relationship["Target"])


def _rich_text(node):
    if node is None:
        return None
    parts = []
    for item in node:
        if _local(item.tag) == "t":
            parts.append(item.text or "")
        elif _local(item.tag) == "r":
            text = _child(item, "t")
            if text is not None:
                parts.append(text.text or "")
        # Phonetic annotations (rPh) are not cell text.
    return "".join(parts)


def _format_section(format_code, number):
    sections, current = [], []
    quoted = False
    escaped = False
    for character in format_code:
        if escaped:
            current.append(character)
            escaped = False
        elif character == "\\":
            current.append(character)
            escaped = True
        elif character == '"':
            current.append(character)
            quoted = not quoted
        elif character == ";" and not quoted:
            sections.append("".join(current))
            current = []
        else:
            current.append(character)
    sections.append("".join(current))
    # Conditional numeric formats need a format evaluator; do not guess them.
    if any(re.search(r"\[[^\]]*[<>=][^\]]*\]", section) for section in sections):
        return None
    index = 1 if number < 0 and len(sections) > 1 else 2 if number == 0 and len(sections) > 2 else 0
    return sections[index]


def _date_signature(format_code, number):
    section = _format_section(format_code, number)
    if section is None:
        return None
    clean = re.sub(r'"(?:[^"\\]|\\.)*"', "", section.lower())
    clean = re.sub(r"[\\_*].", "", clean)
    elapsed = re.findall(r"\[([hms]+)\]", clean)
    clean = re.sub(r"\[[^\]]*\]", "", clean)
    ampm = "am/pm" in clean or "a/p" in clean
    clean = clean.replace("am/pm", "").replace("a/p", "")
    if re.search(r"[a-z]", re.sub(r"[ymdhs]+", "", clean)):
        return None
    has_date = bool(re.search(r"[yd]", clean)) or ("m" in clean and not re.search(r"[hs]", clean) and not elapsed and not ampm)
    has_time = bool(re.search(r"[hs]", clean)) or bool(elapsed) or ampm
    if not has_date and not has_time:
        return None
    seconds = "s" in clean or any("s" in token for token in elapsed)
    fraction = re.search(r"s+\.([0#]+)", clean)
    digits = len(fraction[1]) if fraction else 0
    return has_date, has_time, seconds, digits, elapsed


def _date_value(raw, format_code, date1904):
    try:
        number = Decimal(raw.strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Date serial is not a decimal number") from exc
    if not number.is_finite():
        raise ValueError("Date serial is not finite")
    signature = _date_signature(format_code, number)
    if signature is None:
        return None
    if number.copy_abs() > Decimal(4_000_000):
        raise ValueError("Date serial is outside the supported calendar range")
    has_date, has_time, seconds, digits, elapsed = signature
    if digits > 9:
        raise ValueError("Date format has unsupported fractional-second precision")
    day = int(number.to_integral_value(rounding=ROUND_FLOOR))
    if not date1904 and day == 60 and has_date:
        raise ValueError("Excel serial 60 represents the fictitious 1900-02-29")
    quantum = Decimal(1).scaleb(-digits) if seconds else Decimal(60)
    with localcontext() as context:
        context.prec = 40
        total_seconds = (number * Decimal(86400) / quantum).quantize(Decimal(1), rounding=ROUND_HALF_UP) * quantum
    if elapsed:
        # Preserve elapsed-time semantics instead of inventing a calendar date.
        sign = "-" if total_seconds < 0 else ""
        absolute = abs(total_seconds)
        if "h" in elapsed[0]:
            hours, remaining = divmod(absolute, Decimal(3600))
            minutes, second = divmod(remaining, Decimal(60))
            return f"{sign}{int(hours)}:{int(minutes):02d}" + (f":{_seconds(second, digits)}" if seconds else "")
        if "m" in elapsed[0]:
            minutes, second = divmod(absolute, Decimal(60))
            return f"{sign}{int(minutes)}:" + _seconds(second, digits)
        return f"{sign}{absolute:.{digits}f}"
    if has_time:
        rounded_day = int((total_seconds / Decimal(86400)).to_integral_value(rounding=ROUND_FLOOR))
        remaining = total_seconds - Decimal(rounded_day * 86400)
        hours, remaining = divmod(remaining, Decimal(3600))
        minutes, second = divmod(remaining, Decimal(60))
        clock = f"{int(hours):02d}:{int(minutes):02d}" + (f":{_seconds(second, digits)}" if seconds else "")
        if not has_date:
            return clock
        day = rounded_day
        if not date1904 and day == 60:
            raise ValueError("Rounded Excel date reaches the fictitious 1900-02-29")
    try:
        calendar = (date(1904, 1, 1) + timedelta(days=day)) if date1904 else (date(1899, 12, 31) + timedelta(days=day - (1 if day > 60 else 0)))
    except (OverflowError, ValueError) as exc:
        raise ValueError("Date serial is outside the supported calendar range") from exc
    return calendar.isoformat() + ("T" + clock if has_time else "")


def _seconds(value, digits):
    return f"{value:0{3 + digits if digits else 2}.{digits}f}"


def _column(number):
    letters = ""
    while number:
        number, digit = divmod(number - 1, 26)
        letters = chr(65 + digit) + letters
    return letters


def _coordinate(reference):
    match = re.fullmatch(r"([A-Z]{1,3})([1-9]\d*)", reference.upper())
    if not match:
        raise ValueError("Invalid XLSX cell coordinate")
    column = 0
    for letter in match[1]:
        column = column * 26 + ord(letter) - 64
    row = int(match[2])
    if column > 16384 or row > 1048576:
        raise ValueError("XLSX cell coordinate exceeds worksheet limits")
    return match[1], column, row


def _styles(archive, name):
    if name not in archive.namelist():
        return ["General"]
    root = _xml(archive, name)
    custom = {}
    formats = _child(root, "numFmts")
    if formats is not None:
        for item in _children(formats, "numFmt"):
            code = item.get("formatCode", "")
            if len(code) > 1024:
                raise ValueError("XLSX number format exceeds the size limit")
            custom[int(item.get("numFmtId"))] = code
    styles = _child(root, "cellXfs")
    if styles is None:
        return ["General"]
    return [custom.get(int(item.get("numFmtId", "0")), BUILTIN_FORMATS.get(int(item.get("numFmtId", "0")), "builtin:" + item.get("numFmtId", "0"))) for item in _children(styles, "xf")] or ["General"]


def _cell(node, shared, styles, date1904):
    kind = node.get("t", "n")
    style = int(node.get("s", "0"))
    if style < 0 or style >= len(styles):
        raise ValueError("XLSX cell references a missing style")
    number_format = styles[style]
    cached = _child(node, "v")
    raw = cached.text if cached is not None else None
    value = raw
    formula = _child(node, "f")
    if kind == "s" and raw is not None:
        index = int(raw)
        if index < 0 or index >= len(shared):
            raise ValueError("XLSX cell references a missing shared string")
        value = shared[index]
    elif kind == "inlineStr":
        value = _rich_text(_child(node, "is"))
    elif kind == "b" and raw is not None:
        if raw not in ("0", "1"):
            raise ValueError("Invalid XLSX boolean cell")
        value = "TRUE" if raw == "1" else "FALSE"
    result = {"value": value, "raw_value": raw, "type": kind,
              "formula": (formula.text or "") if formula is not None else None,
              "number_format": number_format, "date_value": None}
    if kind == "n" and raw is not None:
        try:
            result["date_value"] = _date_value(raw, number_format, date1904)
        except ValueError as exc:
            result["type"] = "date_error"
            result["date_error"] = str(exc)
    elif kind == "d" and raw is not None:
        try:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
                date.fromisoformat(raw)
            else:
                datetime.fromisoformat(raw)
            result["date_value"] = raw
        except ValueError:
            result["type"] = "date_error"
            result["date_error"] = "Invalid ISO date cell"
    return result


def read_workbook(raw: bytes) -> dict:
    """Return sparse cached cells, original numeric strings and date evidence.

    Date decoding adds date_value; raw serials always remain in raw_value/value.
    Invalid date evidence receives type='date_error' plus a date_error message.
    Formula text is recorded exactly as stored, without adding or evaluating '='.
    """
    try:
        archive = ZipFile(BytesIO(raw))
    except BadZipFile as exc:
        raise ValueError("Input is not an XLSX ZIP package") from exc
    with archive:
        members = archive.infolist()
        if len(members) > MAX_MEMBERS or sum(item.file_size for item in members) > MAX_UNCOMPRESSED_BYTES:
            raise ValueError("XLSX package exceeds archive limits")
        names = set()
        for item in members:
            if item.file_size > MAX_MEMBER_BYTES or item.flag_bits & 1:
                raise ValueError("Oversized or encrypted XLSX member")
            if item.filename in names:
                raise ValueError("Duplicate XLSX archive member")
            names.add(item.filename)
            if "\\" in item.filename or "\x00" in item.filename or item.filename.startswith("/") or ".." in item.filename.split("/"):
                raise ValueError("Invalid XLSX archive member path")
        package_relationships = _relationships(archive, "")
        workbook_name = "xl/workbook.xml"
        for relationship in package_relationships.values():
            if relationship.get("Type", "").endswith("/officeDocument"):
                workbook_name = _internal_target("", relationship)
                break
        workbook = _xml(archive, workbook_name)
        properties = _child(workbook, "workbookPr")
        epoch = properties.get("date1904", "0") if properties is not None else "0"
        if epoch.lower() not in ("0", "1", "true", "false"):
            raise ValueError("Invalid XLSX date1904 property")
        date1904 = epoch.lower() in ("1", "true")
        relationships = _relationships(archive, workbook_name)
        shared_name = posixpath.join(posixpath.dirname(workbook_name), "sharedStrings.xml")
        styles_name = posixpath.join(posixpath.dirname(workbook_name), "styles.xml")
        for relationship in relationships.values():
            if relationship.get("Type", "").endswith("/sharedStrings"):
                shared_name = _internal_target(workbook_name, relationship)
            elif relationship.get("Type", "").endswith("/styles"):
                styles_name = _internal_target(workbook_name, relationship)
        shared = []
        if shared_name in names:
            for item in _children(_xml(archive, shared_name), "si"):
                shared.append(_rich_text(item))
                if len(shared) > MAX_SHARED_STRINGS:
                    raise ValueError("XLSX shared string count exceeds the limit")
        styles = _styles(archive, styles_name)
        result = {"date1904": date1904, "sheets": []}
        sheets = _child(workbook, "sheets")
        if sheets is None:
            return result
        cell_count, row_count = 0, 0
        for sheet in _children(sheets, "sheet"):
            identity = next((value for key, value in sheet.attrib.items() if key.endswith("}id")), sheet.get("id"))
            if identity not in relationships:
                raise ValueError("XLSX sheet references a missing relationship")
            relationship = relationships[identity]
            if not relationship.get("Type", "").endswith("/worksheet"):
                # Charts and dialog sheets contain no tabular cell evidence.
                continue
            root = _xml(archive, _internal_target(workbook_name, relationship))
            dimension = _child(root, "dimension")
            output = {"name": sheet.get("name", ""), "rows": [], "dimension": dimension.get("ref") if dimension is not None else None}
            result["sheets"].append(output)
            data = _child(root, "sheetData")
            if data is None:
                continue
            previous_row = 0
            seen_rows = set()
            for row in _children(data, "row"):
                row_number = int(row.get("r", str(previous_row + 1)))
                if row_number < 1 or row_number > 1048576 or row_number in seen_rows:
                    raise ValueError("Invalid or duplicate XLSX row")
                seen_rows.add(row_number)
                previous_row = row_number
                row_count += 1
                if row_count > MAX_ROWS:
                    raise ValueError("XLSX row count exceeds the limit")
                row_output = {"row_number": row_number, "cells": {}}
                output["rows"].append(row_output)
                previous_column = 0
                for cell in _children(row, "c"):
                    letter, column, coordinate_row = _coordinate(cell.get("r", f"{_column(previous_column + 1)}{row_number}"))
                    if coordinate_row != row_number or letter in row_output["cells"]:
                        raise ValueError("Inconsistent or duplicate XLSX cell coordinate")
                    previous_column = column
                    cell_count += 1
                    if cell_count > MAX_CELLS:
                        raise ValueError("XLSX cell count exceeds the limit")
                    row_output["cells"][letter] = _cell(cell, shared, styles, date1904)
        return result
