"""SQLite storage and atomic imports; original bytes are part of every backup."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from . import PARSER_VERSION
from .storage import require_nas_path, require_nas_source
from .measures import SCHEMA as MEASURE_SCHEMA, sync_mappings

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL UNIQUE,
    original_bytes BLOB NOT NULL, first_imported_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_names (
    source_id INTEGER NOT NULL REFERENCES sources(id), name TEXT NOT NULL,
    PRIMARY KEY (source_id, name)
);
CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
    stream TEXT NOT NULL, parser TEXT NOT NULL, parser_version TEXT NOT NULL,
    imported_at TEXT NOT NULL, metadata_json TEXT NOT NULL,
    acquisition_method TEXT NOT NULL DEFAULT 'unspecified'
        CHECK (acquisition_method IN ('historical_import','pasted_report','automatic_device','manual_entry','unspecified')),
    source_system TEXT NOT NULL DEFAULT 'unspecified' CHECK (length(trim(source_system)) > 0),
    collection_id TEXT NOT NULL DEFAULT 'unspecified' CHECK (length(trim(collection_id)) > 0),
    capture_era TEXT NOT NULL DEFAULT 'unspecified' CHECK (capture_era IN ('historical','current','unspecified')),
    review_state TEXT NOT NULL DEFAULT 'unreviewed' CHECK (review_state IN ('unreviewed','source_checked','needs_review')),
    UNIQUE (source_id, stream, parser, parser_version, collection_id)
);
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY, stream TEXT NOT NULL, record_id TEXT NOT NULL,
    source_kind TEXT NOT NULL, metric TEXT NOT NULL, original_value TEXT NOT NULL,
    original_unit TEXT, value_type TEXT NOT NULL, numeric_value TEXT, qualifier TEXT,
    measured_at TEXT, time_precision TEXT NOT NULL, timezone_offset TEXT,
    specimen_at TEXT, report_id TEXT, reference_interval_json TEXT,
    report_issued_at TEXT, specimen_type TEXT, measurement_method TEXT, value_origin TEXT NOT NULL,
    device_json TEXT NOT NULL, context_json TEXT NOT NULL, flags_json TEXT NOT NULL,
    UNIQUE (stream, record_id)
);
CREATE INDEX IF NOT EXISTS observation_metric_time ON observations(metric, measured_at);
CREATE TABLE IF NOT EXISTS evidence (
    import_id INTEGER NOT NULL REFERENCES imports(id),
    observation_id INTEGER NOT NULL REFERENCES observations(id),
    source_row INTEGER, source_column TEXT,
    PRIMARY KEY (import_id, observation_id)
);
CREATE TABLE IF NOT EXISTS issues (
    id INTEGER PRIMARY KEY, import_id INTEGER NOT NULL REFERENCES imports(id),
    detail_json TEXT NOT NULL
);
CREATE VIEW IF NOT EXISTS observation_provenance AS
SELECT observations.id AS observation_id, observations.stream, observations.record_id,
    observations.source_kind, observations.metric, observations.original_value,
    observations.original_unit, observations.measured_at,
    imports.id AS import_id, imports.source_id, imports.imported_at, imports.acquisition_method,
    imports.source_system, imports.collection_id, imports.capture_era, imports.review_state,
    evidence.source_row, evidence.source_column
FROM observations JOIN evidence ON evidence.observation_id = observations.id
JOIN imports ON imports.id = evidence.import_id;
"""

_PROVENANCE_DEFAULTS = {
    "acquisition_method": "unspecified",
    "source_system": "unspecified",
    "collection_id": "unspecified",
    "capture_era": "unspecified",
    "review_state": "unreviewed",
}
_PROVENANCE_CHOICES = {
    "acquisition_method": {"historical_import", "pasted_report", "automatic_device", "manual_entry", "unspecified"},
    "capture_era": {"historical", "current", "unspecified"},
    "review_state": {"unreviewed", "source_checked", "needs_review"},
}


SCHEMA += MEASURE_SCHEMA


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def prepare_provenance(value=None, *, issues=()):
    """Validate independent import provenance axes, without inferring origin."""
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ValueError("provenance must be an object")
    if set(value) - _PROVENANCE_DEFAULTS.keys():
        raise ValueError("Unknown provenance field")
    result = _PROVENANCE_DEFAULTS | value
    for field, field_value in result.items():
        if not isinstance(field_value, str) or not field_value.strip():
            raise ValueError(f"provenance {field} must be a nonempty string")
        if field in _PROVENANCE_CHOICES and field_value not in _PROVENANCE_CHOICES[field]:
            raise ValueError(f"Unsupported provenance {field}")
    if issues:
        result["review_state"] = "needs_review"
    return result


def _migrate_v1(connection):
    """Replace only imports; retain IDs and dependent evidence unchanged in RAM."""
    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        connection.execute("BEGIN")
        connection.execute("""
            CREATE TABLE imports_v2 (
                id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
                stream TEXT NOT NULL, parser TEXT NOT NULL, parser_version TEXT NOT NULL,
                imported_at TEXT NOT NULL, metadata_json TEXT NOT NULL,
                acquisition_method TEXT NOT NULL DEFAULT 'unspecified'
                    CHECK (acquisition_method IN ('historical_import','pasted_report','automatic_device','manual_entry','unspecified')),
                source_system TEXT NOT NULL DEFAULT 'unspecified' CHECK (length(trim(source_system)) > 0),
                collection_id TEXT NOT NULL DEFAULT 'unspecified' CHECK (length(trim(collection_id)) > 0),
                capture_era TEXT NOT NULL DEFAULT 'unspecified' CHECK (capture_era IN ('historical','current','unspecified')),
                review_state TEXT NOT NULL DEFAULT 'unreviewed' CHECK (review_state IN ('unreviewed','source_checked','needs_review')),
                UNIQUE (source_id, stream, parser, parser_version, collection_id)
            )
        """)
        connection.execute("""
            INSERT INTO imports_v2
                (id, source_id, stream, parser, parser_version, imported_at, metadata_json, review_state)
            SELECT id, source_id, stream, parser, parser_version, imported_at, metadata_json,
                CASE WHEN EXISTS (SELECT 1 FROM issues WHERE issues.import_id = imports.id)
                    THEN 'needs_review' ELSE 'unreviewed' END
            FROM imports
        """)
        connection.execute("DROP TABLE imports")
        connection.execute("ALTER TABLE imports_v2 RENAME TO imports")
        # Finish the RAM-only DDL transaction before re-enabling foreign keys.
        # The caller saves one complete v2 snapshot only after schema validation.
        sqlite3.Connection.commit(connection)
    except BaseException:
        sqlite3.Connection.rollback(connection)
        raise
    finally:
        connection.execute("PRAGMA foreign_keys = ON")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("Database foreign-key check failed after provenance migration")


def _save_snapshot(path, payload, before_publish=None):
    path = require_nas_path(path)
    temporary = require_nas_path(path.with_name(path.name + ".pending-" + uuid4().hex))
    try:
        with temporary.open("xb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if before_publish is not None:
            if before_publish() is False:
                raise ValueError('Snapshot ownership guard rejected publication.')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class _NasConnection(sqlite3.Connection):
    """RAM-only SQLite with atomic NAS snapshots and an exclusive NAS lease."""

    snapshot_path = None
    lease_path = None
    lease_token = None
    closed = False
    committed_snapshot = None
    snapshot_failed = False
    before_publish = None

    def commit(self):
        if self.snapshot_failed:
            raise ValueError("NAS snapshot recovery failed; close and reopen the writer.")
        super().commit()
        if self.snapshot_path is not None:
            try:
                payload = self.serialize()
                if self.before_publish is None:
                    _save_snapshot(self.snapshot_path, payload)
                else:
                    _save_snapshot(self.snapshot_path, payload, self.before_publish)
            except BaseException:
                # RAM commit has completed; rollback alone cannot undo it.
                # Restore the last durable version before allowing another import.
                if self.committed_snapshot is None:
                    self.snapshot_failed = True
                else:
                    try:
                        self.deserialize(self.committed_snapshot)
                        self.execute("PRAGMA foreign_keys = ON")
                        self.execute("PRAGMA temp_store = MEMORY")
                        self.execute("PRAGMA journal_mode = MEMORY")
                    except BaseException:
                        self.snapshot_failed = True
                raise
            self.committed_snapshot = payload

    def __enter__(self):
        return self

    def __exit__(self, exception_type, exception, traceback):
        if exception_type is None:
            try:
                self.commit()
            except BaseException:
                self.rollback()
                raise
        else:
            self.rollback()
        return False

    def close(self):
        if self.closed:
            return
        try:
            super().close()
        finally:
            self.closed = True
            if self.lease_path is not None:
                owner = self.lease_path / "owner.json"
                # Never release a lease that another process replaced.
                if owner.exists() and json.loads(owner.read_text())["token"] == self.lease_token:
                    owner.unlink()
                    self.lease_path.rmdir()


def connect(path: Path, *, before_publish=None):
    if before_publish is not None and not callable(before_publish):
        raise ValueError('Snapshot ownership guard must be callable.')
    path = require_nas_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lease = require_nas_path(path.with_name(path.name + ".writer-lock"))
    try:
        lease.mkdir()
    except FileExistsError as exc:
        raise ValueError("A NAS writer lease already exists; verify the other writer has stopped before recovering a stale lease.") from exc
    connection = None
    try:
        token = uuid4().hex
        (lease / "owner.json").write_text(encode({"token": token, "pid": os.getpid(), "started_at": now()}), encoding="utf-8")
        connection = sqlite3.connect(":memory:", factory=_NasConnection)
        connection.before_publish = before_publish
        connection.lease_path, connection.lease_token = lease, token
        if path.exists() and path.stat().st_size:
            connection.committed_snapshot = path.read_bytes()
            connection.deserialize(connection.committed_snapshot)
        connection.snapshot_path = path
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA temp_store = MEMORY")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = MEMORY")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2):
            raise ValueError(f"Unsupported database schema version: {version}")
        if version == 1:
            _migrate_v1(connection)
        with connection:
            connection.executescript(SCHEMA)
            sync_mappings(connection)
            connection.execute("PRAGMA user_version = 2")
        return connection
    except BaseException:
        if connection is not None:
            connection.close()
        else:
            (lease / "owner.json").unlink(missing_ok=True)
            lease.rmdir()
        raise


def read_only(path: Path):
    path = require_nas_path(path)
    payload = path.read_bytes()
    connection = sqlite3.connect(":memory:")
    try:
        connection.deserialize(payload)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA temp_store = MEMORY")
        connection.execute("PRAGMA query_only = ON")
        return connection
    except BaseException:
        connection.close()
        raise


def timestamp_details(value):
    if value is None or value == "":
        return None, "unknown", None
    if not isinstance(value, str):
        raise ValueError("measured_at must be an ISO date or datetime string")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        date.fromisoformat(value)
        return value, "date", None
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?", value):
        raise ValueError("Timestamp must use ISO YYYY-MM-DD or YYYY-MM-DDTHH:MM[:SS][offset]")
    parsed = datetime.fromisoformat(value)
    precision = "second" if value[16:17] == ":" else "minute"
    offset = parsed.strftime("%z") if parsed.utcoffset() is not None else None
    if offset:
        offset = offset[:3] + ":" + offset[3:]
    return value, precision, offset


def prepare(observation):
    if not isinstance(observation, dict):
        raise ValueError("Every observation must be an object")
    required = ("record_id", "metric", "value", "source_kind")
    for key in required:
        if not isinstance(observation.get(key), str) or not observation[key].strip():
            raise ValueError(f"Observation {key} must be a nonempty string")
    original = observation["value"]
    if observation.get("unit") is not None and not isinstance(observation["unit"], str):
        raise ValueError("unit must be a string or null")
    value_type = observation.get("value_type", "numeric")
    if value_type not in ("numeric", "category", "text"):
        raise ValueError("value_type must be numeric, category, or text")
    number, qualifier = None, observation.get("qualifier")
    qualifier = {"≤": "<=", "≥": ">="}.get(qualifier, qualifier)
    if qualifier not in (None, "<", "<=", ">", ">=", "=", "HI", "LO"):
        raise ValueError("Unsupported value qualifier")
    if value_type == "numeric":
        match = re.fullmatch(r"\s*(<=|>=|<|>|=|≤|≥)?\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*", original)
        if match:
            inline = {"≤": "<=", "≥": ">="}.get(match[1], match[1])
            if qualifier in ("HI", "LO") or (inline and qualifier and inline != qualifier):
                raise ValueError("Conflicting numeric qualifiers")
            qualifier = inline or qualifier or "="
            number = match[2]
        elif qualifier in ("<", "<=", ">", ">=", "=") and observation.get("numeric_value") is not None:
            number = str(observation["numeric_value"])
        else:
            # Unknown HI/LO thresholds remain text, never an invented boundary.
            value_type = "text"
        if number is not None:
            try:
                if not Decimal(number).is_finite():
                    raise ValueError("Numeric value must be finite")
                if observation.get("numeric_value") is not None and Decimal(str(observation["numeric_value"])) != Decimal(number):
                    raise ValueError("numeric_value conflicts with the original value")
            except InvalidOperation as exc:
                raise ValueError("Invalid numeric value") from exc
    measured_at, precision, offset = timestamp_details(observation.get("measured_at"))
    specimen_at = observation.get("specimen_at")
    if specimen_at is not None:
        timestamp_details(specimen_at)
    report_issued_at = observation.get("report_issued_at")
    if report_issued_at is not None:
        timestamp_details(report_issued_at)
    value_origin = observation.get("value_origin", "unknown")
    if value_origin not in ("direct", "estimated", "device_calculated", "unknown"):
        raise ValueError("value_origin must be direct, estimated, device_calculated, or unknown")
    for key in ("report_id", "specimen_type", "measurement_method"):
        if observation.get(key) is not None and not isinstance(observation[key], str):
            raise ValueError(f"{key} must be a string or null")
    flags = observation.get("flags", [])
    if not isinstance(flags, list) or not all(isinstance(flag, str) for flag in flags):
        raise ValueError("flags must be a list of strings")
    flags = list(flags)
    if precision == "unknown":
        flags.append("measurement_time_unknown")
    elif precision != "date" and offset is None:
        flags.append("timezone_unknown")
    if not observation.get("unit"):
        flags.append("unit_unknown")
    return (
        observation["record_id"], observation["source_kind"], observation["metric"],
        original, observation.get("unit"), value_type, number, qualifier,
        measured_at, precision, offset, specimen_at, observation.get("report_id"),
        encode(observation["reference_interval"]) if observation.get("reference_interval") is not None else None,
        report_issued_at, observation.get("specimen_type"), observation.get("measurement_method"), value_origin,
        encode(observation.get("device", {})), encode(observation.get("context", {})),
        encode(sorted(set(flags))),
    )


def import_parsed(connection, path: Path, raw: bytes, stream: str, parser: str, parsed: dict):
    path = require_nas_source(path)
    if not stream.strip():
        raise ValueError("A nonempty source stream is required")
    provenance = prepare_provenance(parsed.get("provenance"), issues=parsed.get("issues", []))
    prepared = [(item, prepare(item)) for item in parsed["observations"]]
    digest = hashlib.sha256(raw).hexdigest()
    added, linked = 0, 0
    # An invalid record or conflicting stable ID rolls back the whole file.
    with connection:
        connection.execute("INSERT OR IGNORE INTO sources(sha256, original_bytes, first_imported_at) VALUES (?, ?, ?)", (digest, raw, now()))
        source_id = connection.execute("SELECT id FROM sources WHERE sha256 = ?", (digest,)).fetchone()[0]
        connection.execute("INSERT OR IGNORE INTO source_names VALUES (?, ?)", (source_id, str(Path(path).resolve())))
        existing = connection.execute("SELECT id FROM imports WHERE source_id=? AND stream=? AND parser=? AND parser_version=? AND collection_id=?", (source_id, stream, parser, PARSER_VERSION, provenance["collection_id"])).fetchone()
        if existing:
            return {"status": "already_imported", "new_observations": 0, "linked_observations": 0, "issues": len(parsed.get("issues", [])), "sha256": digest}
        cursor = connection.execute("INSERT INTO imports(source_id,stream,parser,parser_version,imported_at,metadata_json,acquisition_method,source_system,collection_id,capture_era,review_state) VALUES (?,?,?,?,?,?,?,?,?,?,?)", (source_id, stream, parser, PARSER_VERSION, now(), encode(parsed.get("metadata", {})), *(provenance[field] for field in _PROVENANCE_DEFAULTS)))
        import_id = cursor.lastrowid
        for item, values in prepared:
            previous = connection.execute("SELECT * FROM observations WHERE stream=? AND record_id=?", (stream, values[0])).fetchone()
            if previous:
                comparable = tuple(previous)[2:]
                if comparable != values:
                    raise ValueError("Stable record ID conflicts with a previous observation; review the NAS source.")
                observation_id = previous["id"]
                linked += 1
            else:
                placeholders = ",".join("?" for _ in range(1 + len(values)))
                observation_id = connection.execute(f"INSERT INTO observations(stream,record_id,source_kind,metric,original_value,original_unit,value_type,numeric_value,qualifier,measured_at,time_precision,timezone_offset,specimen_at,report_id,reference_interval_json,report_issued_at,specimen_type,measurement_method,value_origin,device_json,context_json,flags_json) VALUES ({placeholders})", (stream, *values)).lastrowid
                added += 1
            connection.execute("INSERT INTO evidence VALUES (?, ?, ?, ?)", (import_id, observation_id, item.get("source_row"), item.get("source_column")))
        for issue in parsed.get("issues", []):
            connection.execute("INSERT INTO issues(import_id,detail_json) VALUES (?,?)", (import_id, encode(issue)))
        sync_mappings(connection)
    return {"status": "imported", "new_observations": added, "linked_observations": linked, "issues": len(parsed.get("issues", [])), "sha256": digest}


def parse_json(raw: bytes):
    def reject_constant(value):
        raise ValueError(f"Nonfinite JSON number: {value}")
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON field: {key}")
            result[key] = value
        return result
    document = json.loads(raw.decode("utf-8-sig"), parse_constant=reject_constant, object_pairs_hook=unique_object)
    if not isinstance(document, dict) or not isinstance(document.get("observations"), list):
        raise ValueError("JSON must be an object containing an observations list")
    provenance = document.get("provenance", {})
    if not isinstance(provenance, dict):
        raise ValueError("provenance must be an object")
    prepare_provenance(provenance)
    # Requiring strings avoids losing source decimal precision before storage.
    for item in document["observations"]:
        prepare(item)
    ids = [item["record_id"] for item in document["observations"]]
    if len(set(ids)) != len(ids):
        raise ValueError("record_id must be unique within a JSON import")
    return {"observations": document["observations"], "metadata": document.get("metadata", {}), "issues": [], "provenance": provenance}


def backup(database: Path, destination: Path):
    database = require_nas_path(database)
    destination = require_nas_path(destination)
    if database.resolve() == destination.resolve():
        raise ValueError("Backup destination must differ from the live database")
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Read a complete committed snapshot; SQLite never opens the network file.
    payload = database.read_bytes()
    with closing(sqlite3.connect(":memory:")) as verification:
        verification.execute("PRAGMA temp_store = MEMORY")
        verification.deserialize(payload)
        if verification.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Source snapshot integrity check failed")
    created = False
    try:
        with destination.open("xb") as handle:
            created = True
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if hashlib.sha256(destination.read_bytes()).digest() != hashlib.sha256(payload).digest():
            raise ValueError("Backup byte verification failed")
    except BaseException:
        if created:
            destination.unlink(missing_ok=True)
        raise
