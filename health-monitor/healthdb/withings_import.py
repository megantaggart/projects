"""Exact, source-preserving weight imports from NAS Body+ WPP captures.

Type 1 and the decimal exponent follow the Withings measurement definition:
https://developer.withings.com/api-reference/
Unmapped types remain in raw evidence; they are not guessed or converted.
"""

from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import struct
import uuid

from .storage import data_root, default_database, require_nas_path
from .withings_session import unpack_tlvs


def metadata(value):
    if len(value) < 10:
        raise ValueError("Incomplete measurement metadata")
    uid = int.from_bytes(value[:4], "big")
    declared = value[4]
    if len(value) >= 11 and len(value) == 11 + 4 * value[5]:
        count, position = value[5], 6
    elif len(value) == 10 + 4 * declared:
        count, position = declared, 5
    else:
        raise ValueError("Unrecognised measurement user-list layout")
    users = [int.from_bytes(value[position + i * 4:position + i * 4 + 4], "big") for i in range(count)]
    position += count * 4
    return {"uid": uid, "declared_user_count": declared, "user_ids": users,
            "attributes": value[position], "device_epoch": int.from_bytes(value[position + 1:position + 5], "big")}


def parse_capture(document, *, address, clock_anchor=None):
    groups, group, issues = [], None, []
    frames = [bytes.fromhex(raw) for raw in document.get("stored_capture_frames", [])]
    values = unpack_tlvs(frames)
    if not any(kind == 256 for kind, _ in values):
        raise ValueError("Capture lacks a completed stored-measurement list")
    for kind, value in values:
        if kind == 278:
            group = {"metadata": metadata(value), "algorithm": None, "values": []}
            groups.append(group)
        elif kind == 299:
            if group is None or len(value) != 1:
                raise ValueError("Invalid algorithm metadata")
            group["algorithm"] = value[0]
        elif kind == 279:
            if group is None or len(value) != 8:
                raise ValueError("Value lacks valid measurement metadata")
            group["values"].append(struct.unpack(">iHh", value))
    observations = []
    # A continuous worker may have started hours before the scale wakes.
    # Validate against actual radio reception, never the idle scanner's start.
    received = datetime.fromisoformat(document.get("advertised_at") or document["started_at"]).timestamp()
    for group in groups:
        meta = group["metadata"]
        epoch = meta["device_epoch"]
        verified_time = clock_anchor is not None and clock_anchor <= received and clock_anchor - 5 <= epoch <= received + 300
        measured_at = datetime.fromtimestamp(epoch, timezone.utc).isoformat() if verified_time else None
        occurrences = {}
        for raw_value, kind, exponent in group["values"]:
            if kind != 1 or not -12 <= exponent <= 12:
                issues.append({"code": "unmapped_withings_value", "message": "Wire value retained without an observation", "type": kind})
                continue
            occurrences[kind] = occurrences.get(kind, 0) + 1
            flags = [] if verified_time else ["device_clock_unverified"]
            if not meta["declared_user_count"] or not any(meta["user_ids"]):
                flags.append("device_user_unrecognised")
            observations.append({
                "record_id": f"{meta['uid']}:{epoch}:{kind}:{occurrences[kind]}",
                "source_kind": "home_measurement", "metric": "Weight",
                "value": format(Decimal(raw_value).scaleb(exponent), "f"), "unit": "kg",
                "measured_at": measured_at, "measurement_method": "Withings Body+ WBS05 weight sensor",
                "value_origin": "direct", "device": {"model": "WBS05", "address": address},
                "context": {"wire_metadata": meta, "wire_value": raw_value, "wire_type": kind,
                            "wire_exponent": exponent, "algorithm": group["algorithm"],
                            "mapping_version": "withings-weight-kg-v1"}, "flags": flags,
            })
    return {"observations": observations, "issues": issues,
            "metadata": {"capture_started_at": document["started_at"], "raw_group_count": len(groups),
                         "verified_prior_clock_anchor": clock_anchor, "parser": "withings_wpp_weight_v1",
                         "time_validation": "withings-advertisement-clock-v2"},
            "provenance": {"acquisition_method": "automatic_device", "source_system": "withings_body_plus_ble",
                           "collection_id": "withings-local-ble", "capture_era": "current", "review_state": "unreviewed"}}


def prior_clock_anchor(anchors, capture_start):
    # A later clock sync does not invalidate measurements retained from before
    # that sync. Keep the earliest verified UTC anchor in the device history.
    prior = [epoch for start, epoch in anchors if start < capture_start]
    return min(prior) if prior else None


def repair_idle_clock_validation(connection, stream, raw, document, parsed):
    """Correct only the proven idle-start validation bug; retain an audit trail.

    Original frames/epochs and source bytes remain untouched. A correction is
    allowed only when every other prepared observation field is identical.
    """
    from . import store
    if not document.get("advertised_at"):
        return 0
    old_received = datetime.fromisoformat(document["started_at"]).timestamp()
    if datetime.fromisoformat(document["advertised_at"]).timestamp() <= old_received:
        return 0
    source = connection.execute("SELECT id FROM sources WHERE sha256=?", (hashlib.sha256(raw).hexdigest(),)).fetchone()
    if source is None:
        return 0
    count = 0
    for item in parsed["observations"]:
        if not item.get("measured_at") or item["context"]["wire_metadata"]["device_epoch"] <= old_received + 300:
            continue
        previous = connection.execute("SELECT * FROM observations WHERE stream=? AND record_id=?", (stream, item["record_id"])).fetchone()
        if previous is None or previous["measured_at"] is not None:
            continue
        columns = list(previous.keys())[2:]
        after = dict(zip(columns, store.prepare(item)))
        expected = dict(after)
        expected.update(measured_at=None, time_precision="unknown", timezone_offset=None,
                        flags_json=store.encode(sorted(set(item["flags"] + ["device_clock_unverified", "measurement_time_unknown"]))))
        if any(previous[key] != expected[key] for key in columns):
            raise ValueError("Clock validation repair conflicts with another observation field")
        connection.execute('''CREATE TABLE IF NOT EXISTS observation_corrections (
            id INTEGER PRIMARY KEY, observation_id INTEGER NOT NULL REFERENCES observations(id),
            source_id INTEGER NOT NULL REFERENCES sources(id), rule TEXT NOT NULL,
            before_json TEXT NOT NULL, after_json TEXT NOT NULL, corrected_at TEXT NOT NULL,
            UNIQUE(observation_id,rule))''')
        connection.execute("INSERT INTO observation_corrections(observation_id,source_id,rule,before_json,after_json,corrected_at) VALUES (?,?,?,?,?,?)",
                           (previous["id"], source[0], "withings-idle-start-clock-validation-v2", store.encode(dict(previous)), store.encode(after), store.now()))
        connection.execute("UPDATE observations SET measured_at=?,time_precision=?,timezone_offset=?,flags_json=? WHERE id=?",
                           (after["measured_at"], after["time_precision"], after["timezone_offset"], after["flags_json"], previous["id"]))
        count += 1
    return count


def import_captures():
    from . import store
    from .gateway_paths import withings_profile
    root = data_root()
    profile = json.loads(require_nas_path(withings_profile(root)).read_text())
    paths = sorted(require_nas_path(root / "devices" / "discovery").glob("withings-probe-*.json"))
    documents = [(require_nas_path(path), path.read_bytes()) for path in paths]
    decoded = [(path, raw, json.loads(raw)) for path, raw in documents]
    anchors = [(doc["started_at"], doc["clock_sync"]["utc_epoch"]) for _, _, doc in decoded
               if doc.get("status") == "setup_complete" and doc.get("clock_sync")]
    database = default_database()
    stream = "withings-body-plus-" + hashlib.sha256(profile["address"].lower().encode()).hexdigest()[:16]
    with closing(store.read_only(database)) as connection:
        known = {row[0] for row in connection.execute("SELECT sha256 FROM sources")}
        unresolved_time = connection.execute("SELECT count(*) FROM observations WHERE stream=? AND measured_at IS NULL", (stream,)).fetchone()[0]
    candidates = [(path, raw, doc) for path, raw, doc in decoded
                  if ((doc.get("stage") == "finished" and doc.get("status") in ("setup_complete", "capture_complete"))
                      or (doc.get("buffered_capture_complete") and doc.get("buffered_capture_durable")))
                  and doc.get("stored_capture_frames") and hashlib.sha256(raw).hexdigest() not in known]
    result = {"captures_imported": 0, "new_observations": 0, "linked_observations": 0, "failed_captures": 0, "clock_validations_corrected": 0}
    if not candidates and not unresolved_time:
        return result
    backup_id = uuid.uuid4().hex
    store.backup(database, require_nas_path(root / "backups" / ("withings-before-" + backup_id + ".sqlite3")))
    reports = []
    with closing(store.connect(database)) as connection:
        if unresolved_time:
            with connection:
                for path, raw, doc in decoded:
                    if not doc.get("advertised_at") or hashlib.sha256(raw).hexdigest() not in known or not doc.get("stored_capture_frames"):
                        continue
                    parsed = parse_capture(doc, address=profile["address"], clock_anchor=prior_clock_anchor(anchors, doc["advertised_at"]))
                    result["clock_validations_corrected"] += repair_idle_clock_validation(connection, stream, raw, doc, parsed)
        for path, raw, doc in candidates:
            try:
                parsed = parse_capture(doc, address=profile["address"], clock_anchor=prior_clock_anchor(anchors, doc.get("advertised_at") or doc["started_at"]))
                parsed['metadata']['session_status'] = doc.get('status')
                imported = store.import_parsed(connection, path, raw, stream, "withings_wpp_weight_v1", parsed)
                for name in ("new_observations", "linked_observations"):
                    result[name] += imported[name]
                result["captures_imported"] += 1
            except Exception as error:
                result["failed_captures"] += 1
                reports.append({"path": str(path), "error_type": type(error).__name__, "error": str(error)})
    report = require_nas_path(root / "review" / ("withings-import-" + backup_id + ".json"))
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps({"summary": result, "issues": reports}, indent=2))
    store.backup(database, require_nas_path(root / "backups" / ("withings-after-" + backup_id + ".sqlite3")))
    return result
