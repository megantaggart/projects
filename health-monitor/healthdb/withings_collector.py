"""Continuous NAS-only capture, backlog reconciliation and bounded radio recovery.

Never pairs, provisions, deletes readings or calls a cloud API. Adapter recovery
uses existing permissions and is deferred if another Bluetooth device is in use.
"""

import asyncio
from datetime import datetime, timezone
import json
import os
import sys
import time

from .storage import data_root, require_nas_path
from .gateway_paths import gateway_name, withings_profile
from .withings_import import import_captures
from .withings_probe import supervised_probe
from .withings_recovery import recover_adapter, recovery_due


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def save_status(root, status):
    destination = require_nas_path(root / "devices" / "withings-collector-status.json")
    pending = require_nas_path(destination.with_suffix(".pending"))
    status["updated_at"] = utc_now()
    with pending.open("w") as output:
        json.dump(status, output, indent=2)
        output.flush()
        os.fsync(output.fileno())
    os.replace(pending, destination)


def failure(status, record):
    status.update(health="needs_attention", status="needs_attention", backlog_pending=True,
                  consecutive_failures=status.get("consecutive_failures", 0) + 1,
                  last_failure_at=record.get("advertised_at") or record.get("started_at") or utc_now(),
                  last_failure_stage=record.get("error_stage") or record.get("stage"),
                  last_failure_type=record.get("error_type") or record.get("status"))


def listening(status, progress=None):
    progress = progress or {}
    status["activity"] = progress.get("stage", "discovering")
    status["status"] = "needs_attention" if status.get("health") == "needs_attention" else "listening"
    if progress.get("advertised_at"):
        status["last_seen_at"] = progress["advertised_at"]


def completed(status, record, imported):
    status["last_check"] = record["status"]
    if imported is not None:
        status["last_import"] = imported
        status["capture_sessions"] = status.get("capture_sessions", 0) + 1
        status["last_capture_at"] = utc_now()
    if record["status"] == "capture_complete" and imported is not None and not imported["failed_captures"]:
        status.update(health="ready", status="listening", backlog_pending=False,
                      consecutive_failures=0, last_success_at=status["last_capture_at"])
    elif record["status"] != "not_advertising":
        failure(status, record)


def _read_status(path):
    # Read directly: a cached NAS existence check can outlive the final file.
    # A flushed pending publication is recovery evidence, not a fresh state.
    try:
        content = path.read_text()
    except FileNotFoundError:
        pending = require_nas_path(path.with_suffix(".pending"))
        try:
            content = pending.read_text()
        except FileNotFoundError:
            return {}
    status = json.loads(content)
    if not isinstance(status, dict):
        raise ValueError("Collector status must be a JSON object")
    return status


def restore_status(root):
    path = require_nas_path(root / "devices" / "withings-collector-status.json")
    status = _read_status(path)
    # Recover failures hidden by the old idle status. Restarting cannot clear one.
    since = status.get("last_success_at", "")
    unresolved = []
    for path in require_nas_path(root / "devices" / "discovery").glob("withings-probe-*.json"):
        doc = json.loads(path.read_text())
        if doc.get("started_at", "") > since and doc.get("status") in (
                "connection_check_failed", "worker_timeout", "worker_failed", "hello_reply_timeout"):
            unresolved.append(doc)
    if unresolved:
        latest = max(unresolved, key=lambda doc: doc.get("started_at", ""))
        if status.get("health") != "needs_attention" or latest.get("started_at", "") > status.get("last_failure_at", ""):
            failure(status, latest)
        status["consecutive_failures"] = max(status["consecutive_failures"], len(unresolved))
    status.setdefault("health", "awaiting_first_sync")
    status.pop("controller_settings_unchanged", None)
    status.setdefault("capture_sessions", 0)
    status.update(started_at=utc_now(), activity="starting", automatic_backlog_download=True,
                  deletes_device_readings=False, controller_modes_unchanged=True)
    return status


def main():
    root = data_root()
    if sys.argv[1:] == ["--preflight"]:
        from .withings_auth import local_key
        profile = json.loads(require_nas_path(withings_profile(root)).read_text())
        if local_key(root, profile["address"]) is None:
            raise RuntimeError("A locally provisioned NAS key is required")
        if gateway_name():
            from .withings_agent import bond_saved_on_nas, require_pairing_storage
            from .bluetooth_adapter import resolve_identity
            require_pairing_storage(root)
            controller = asyncio.run(resolve_identity(profile))
            if not bond_saved_on_nas(root, profile['address'], controller['address']):
                raise RuntimeError('The gateway must have its own NAS-backed scale bond before collection')
        return
    status = restore_status(root)
    recovered = import_captures()
    if recovered["failed_captures"]:
        failure(status, {"status": "pending_import_failed"})
    save_status(root, status)
    while True:
        try:
            if recovery_due(status, time.time()):
                status.update(activity="recovering_adapter", last_recovery_epoch=time.time())
                save_status(root, status)
                try:
                    status["last_recovery"] = asyncio.run(recover_adapter(root))
                except Exception as error:
                    status["last_recovery"] = {"status": "recovery_failed", "error_type": type(error).__name__, "error": str(error)}
                save_status(root, status)

            def progress(record):
                listening(status, record)
                save_status(root, status)

            progress({})
            record = supervised_probe(30, capture=True, discard_idle=True, continuous=True, on_progress=progress)
            durable = record.get("buffered_capture_complete") and record.get("buffered_capture_durable")
            imported = import_captures() if durable or record["status"] == "capture_complete" else None
            completed(status, record, imported)
            save_status(root, status)
            if record["status"] == "worker_failed" and not record.get("advertised_at"):
                time.sleep(2)  # Bound restart rate if BlueZ itself is unavailable.
            # Immediately resume discovery while the scale may still be awake.
        except Exception as error:
            failure(status, {"status": "collector_error", "error_type": type(error).__name__})
            status.update(activity="retrying", error_type=type(error).__name__, error=str(error))
            save_status(root, status)  # NAS failure exits; no local fallback.
            time.sleep(2)


if __name__ == "__main__":
    main()
