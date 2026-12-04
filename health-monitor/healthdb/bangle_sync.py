"""Automatic authenticated watch backlog sync; permanent evidence stays on NAS.

The logger must already be installed, pinned to this gateway, and explicitly
enabled in its private NAS profile. This module never pairs or resets a radio.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
from contextlib import AsyncExitStack, closing, contextmanager, suppress
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import uuid
import zlib

from . import store
from .bangle import JSONNumber, SCHEMA, VERSION, decode_json, parse_bangle
from .bangle_capture import (bond_saved_on_nas, load_profile, preserve_bytes,
                             require_bluetooth_nas_storage, save_json)
from .bangle_transport import FrameDecoder, UART_NOTIFY, UART_WRITE, security_command, write_chunks
from .bangle_agent import (reconnect_agent, wait_authenticated, watch_operation_lock,
                           security_mode, validate_link_security, STORED_KEY_MODE)
from .bluetooth_adapter import require_identity, resolve_identity
from .gateway_paths import gateway_name
from .storage import data_root, default_database, require_nas_path


MAX_FILES = 64
MAX_FILE_BYTES = 1048576
MAX_WIRE_BYTES = 8 * 1048576
MAX_SEQUENCE = 9007199254740991
NAME = re.compile(r"hmon-([0-9a-f]{16})\.log")
SESSION = re.compile(r"[0-9a-f]{16}")
ADDRESS = re.compile(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}")
LOGGER_VERSION = "healthmon-2"
MAX_CLOCK_WINDOW_MS = 15000
BASE_CLOCK_ERROR_MS = 2000
_NO_BACKUP_RECEIPT = object()


class HostClockWindowError(ValueError):
    """An unverified/stepped host interval must stop all clock mutations."""


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def integer(value, *, maximum=MAX_SEQUENCE, minimum=0):
    if isinstance(value, JSONNumber) and re.fullmatch(r"-?\d+", value):
        value = int(value)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("Protocol integer is outside its exact bounds")
    return value


def protect_runtime():
    """Fail before reading private files unless this process cannot dump/swap."""
    if sys.platform != "linux" or os.geteuid() == 0:
        raise RuntimeError("The watch reader requires an ordinary Linux account")
    from .runtime_guard import protect_process
    protect_process()
    relative = next(line.split(":", 2)[2] for line in Path("/proc/self/cgroup").read_text().splitlines()
                    if line.startswith("0::"))
    group = Path("/sys/fs/cgroup") / relative.lstrip("/")
    if (not group.resolve().is_relative_to(Path("/sys/fs/cgroup"))
            or (group / "memory.swap.max").read_text().strip() != "0"
            or (group / "memory.swap.current").read_text().strip() != "0"):
        raise RuntimeError("The watch reader requires a verified zero-swap cgroup")
    if not gateway_name():
        raise ValueError("Automatic watch sync requires a scoped gateway")


def validate_profile(profile):
    if (not isinstance(profile, dict) or profile.get("model") != "Bangle.js 2"
            or profile.get("model_confirmed") is not True
            or not isinstance(profile.get("device_id"), str) or not profile["device_id"].strip()
            or not isinstance(profile.get("confirmed_firmware"), str) or not profile["confirmed_firmware"]
            or profile.get("confirmed_logger_version") != LOGGER_VERSION
            or not ADDRESS.fullmatch(profile.get("address") or "")
            or not ADDRESS.fullmatch(profile.get("adapter_controller_address") or "")
            or any(profile.get(key) is not True for key in
                   ("automatic_sync_allowed", "temporary_backlog_allowed", "clock_sync_allowed"))):
        raise ValueError("Confirmed watch, gateway, logger and explicit sync/storage/clock permissions are required")
    security_mode(profile)


def validate_info(info, profile, link_proof=None):
    security = info.get("link_security", {}) if isinstance(info, dict) else {}
    if (not isinstance(info, dict) or info.get("kind") != "info"
            or info.get("schema") != SCHEMA or info.get("hardware") != "BANGLEJS2"
            or info.get("firmware") != profile["confirmed_firmware"]
            or info.get("logger_version") != LOGGER_VERSION
            or info.get("mode") != "bounded_backlog_and_live"
            or info.get("trusted_host_configured") is not True
            or info.get("time_sync_enabled") is not True
            or not isinstance(security, dict)
            or info.get('security_proof_mode','bonded') != security_mode(profile)
            or not SESSION.fullmatch(info.get("session_id") or "")):
        raise ValueError("Actual authenticated logger, trusted host or storage mode is not verified")
    validate_link_security(security,profile,link_proof)
    if security_mode(profile)==STORED_KEY_MODE and (info.get('link_authorized') is not True or info.get('pairing_locked') is not True):
        raise ValueError('Stored-key watch authorization and pairing lock are required')
    integer(info.get("watch_epoch_ms"), minimum=0)
    integer(info.get("next_seq"))
    integer(info.get("max_files"), minimum=1, maximum=MAX_FILES)
    maximum = integer(info.get("max_backlog_bytes"), minimum=1, maximum=MAX_FILE_BYTES)
    integer(info.get("backlog_bytes"), maximum=maximum)
    integer(info.get("file_count"), maximum=MAX_FILES)
    integer(info.get("backlog_unstored_events"))
    if type(info.get("backlog_stopped")) is not bool:
        raise ValueError("Watch backlog state is not explicit")


def host_time_status(*, run=subprocess.run, clock=time.time):
    """Require a selected chrony source and a synchronized, bounded clock."""
    results = {}
    for name, command in (("tracking", ["chronyc", "-n", "tracking"]),
                          ("sources", ["chronyc", "-n", "sources"])):
        result = run(command, capture_output=True, text=True, timeout=5)
        if result.returncode:
            raise RuntimeError("Host clock synchronization is unavailable")
        results[name] = result.stdout
    fields = dict((line.split(":", 1)[0].strip(), line.split(":", 1)[1].strip())
                  for line in results["tracking"].splitlines() if ":" in line)
    try:
        stratum = int(fields["Stratum"])
        offset = abs(Decimal(fields["System time"].split()[0]))
        dispersion = Decimal(fields["Root dispersion"].split()[0])
        synchronized = (fields["Leap status"] == "Normal" and 1 <= stratum <= 15
                        and offset.is_finite() and offset <= Decimal("1")
                        and dispersion.is_finite() and 0 <= dispersion <= Decimal("2")
                        and any(re.match(r"^[\^#]\*\s", line) for line in results["sources"].splitlines()))
    except (KeyError, ValueError, InvalidOperation):
        synchronized = False
    epoch = clock()
    if not synchronized or not isinstance(epoch, (int, float)) or not math.isfinite(epoch) or not 1577836800 <= epoch <= 4102444800:
        raise RuntimeError("A synchronized host clock is required before watch correction")
    return {"verified": True, "checked_at_utc": datetime.fromtimestamp(epoch, timezone.utc).isoformat(),
            "epoch_seconds": epoch, "chrony": results, "max_skew_ms": 2000}


def clock_window(watch_ms, before, after, monotonic_before, monotonic_after, *, lag_budget_ms=0):
    """Bound a wire timestamp by its actual host RPC interval, never a later point.

    A command may spend time in durable NAS writes, BLE delivery and watch start
    event emission. Preserve that measured uncertainty instead of pretending the
    timestamp was sampled at the final host probe. Wire epochs remain unchanged.
    """
    watch_ms = integer(watch_ms)
    epochs = [value.get("epoch_seconds") for value in (before, after)]
    if (any(value.get("verified") is not True for value in (before, after))
            or any(type(value) not in (int, float) or not math.isfinite(value)
                   or not 1577836800 <= value <= 4102444800 for value in epochs)
            or any(type(value) not in (int, float) or not math.isfinite(value)
                   for value in (monotonic_before, monotonic_after))
            or type(lag_budget_ms) is not int or not 0 <= lag_budget_ms <= MAX_CLOCK_WINDOW_MS):
        raise HostClockWindowError("Clock window inputs are not verified and bounded")
    earliest, latest = (value * 1000 for value in epochs)
    elapsed = latest - earliest
    monotonic_elapsed = (monotonic_after - monotonic_before) * 1000
    if (not 0 <= elapsed <= MAX_CLOCK_WINDOW_MS
            or not 0 <= monotonic_elapsed <= MAX_CLOCK_WINDOW_MS
            or abs(elapsed - monotonic_elapsed) > 1000):
        raise HostClockWindowError("Clock RPC window is too long or the host clock stepped")
    offset_interval = [watch_ms - latest, watch_ms - earliest]
    uncertainty = math.ceil(BASE_CLOCK_ERROR_MS + max(abs(value) for value in offset_interval))
    if (uncertainty > MAX_CLOCK_WINDOW_MS
            or not earliest - BASE_CLOCK_ERROR_MS - lag_budget_ms <= watch_ms <= latest + BASE_CLOCK_ERROR_MS):
        raise ValueError("Watch clock is outside its measured host window")
    midpoint = (earliest + latest) / 2
    return {"verified": True, "watch_epoch_ms": watch_ms,
            "host_earliest_epoch_ms": earliest, "host_latest_epoch_ms": latest,
            "host_utc_elapsed_ms": elapsed, "monotonic_elapsed_ms": monotonic_elapsed,
            "monotonic_before": monotonic_before, "monotonic_after": monotonic_after,
            "clock_lag_budget_ms": lag_budget_ms,
            "watch_minus_host_interval_ms": offset_interval,
            "estimated_watch_minus_host_ms": watch_ms - midpoint,
            "measurement_uncertainty_ms": math.ceil(BASE_CLOCK_ERROR_MS + elapsed / 2),
            "checked_at_utc": datetime.fromtimestamp(midpoint / 1000, timezone.utc).isoformat(),
            "max_skew_ms": uncertainty, "policy_max_window_ms": MAX_CLOCK_WINDOW_MS}


def build_command(action, request_id, **options):
    if not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9]{32}", request_id):
        raise ValueError("Invalid sync request identity")
    if action == "security":
        if options:
            raise ValueError("Security metadata accepts no options")
        return security_command(request_id)
    if action=='authorizeStoredKey' and options:
        raise ValueError('Stored-key authorization accepts only its request identity')
    args = [request_id]
    if action in ("read", "ack"):
        name = options.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError("Only owned backlog names can be transferred")
        args.append(name)
        if action == "read":
            args += [integer(options.get("offset"), maximum=MAX_FILE_BYTES),
                     integer(options.get("length"), minimum=1, maximum=256)]
        else:
            args += [integer(options.get("length"), minimum=1, maximum=MAX_FILE_BYTES),
                     integer(options.get("crc32"), maximum=0xFFFFFFFF)]
    elif action == "syncTime":
        epoch = options.get("epoch_seconds")
        if type(epoch) not in (float, int) or not math.isfinite(epoch) or not 1577836800 <= epoch <= 4102444800:
            raise ValueError("Clock correction must be a bounded host epoch")
        args.append(epoch)
    elif action not in ("info", "list", "seal", "authorizeStoredKey"):
        raise ValueError("Unrecognised sync operation")
    return ("\x10global.HMON." + action + "(" + ",".join(json.dumps(x, ensure_ascii=True) for x in args)
            + ");\n").encode("ascii")


def _protocol_numbers(value):
    if isinstance(value, JSONNumber):
        if re.fullmatch(r"-?\d+", value):
            return int(value)
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("Nonfinite protocol metadata")
        return number
    if isinstance(value, dict):
        return {key: _protocol_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_protocol_numbers(item) for item in value]
    return value


class DurableUART:
    """Single-flight RPC; each raw notification and receive time fsync first."""
    def __init__(self, client, directory, identity_check, *, queue_size=128, link_proof=None):
        self.client, self.directory, self.identity_check = client, require_nas_path(directory), identity_check
        self.queue = asyncio.Queue(maxsize=queue_size)
        self.decoder, self.lock = FrameDecoder(), asyncio.Lock()
        self.waiting, self.worker, self.handle = None, None, None
        self.failure = None
        self.bytes_received = self.notifications = 0
        self.link_proof = link_proof
        self._live_security = None

    async def start(self):
        self.directory.mkdir(parents=True, exist_ok=False)
        self.handle = require_nas_path(self.directory / "uart.jsonl").open("x", encoding="utf-8")
        self.worker = asyncio.create_task(self._consume())

        def notification(_sender, payload):
            raw = bytes(payload)
            if len(raw) > 4096 or self.bytes_received + len(raw) > MAX_WIRE_BYTES:
                self.failure = ValueError("Watch notification bounds exceeded")
                return
            try:
                self.queue.put_nowait((utc_now(), time.monotonic_ns(), raw))
                self.bytes_received += len(raw)
            except asyncio.QueueFull:
                self.failure = RuntimeError("Watch notification queue overflow")
        await asyncio.wait_for(self.client.start_notify(UART_NOTIFY, notification), 5)

    def _persist(self, arrived, monotonic_ns, raw):
        require_nas_path(self.directory / "uart.jsonl")
        self.handle.write(json.dumps({"received_at_utc": arrived, "monotonic_ns": monotonic_ns,
                                      "raw_hex": raw.hex()}, separators=(",", ":")) + "\n")
        self.handle.flush()
        os.fsync(self.handle.fileno())

    async def _consume(self):
        while True:
            item = await self.queue.get()
            try:
                if item is None:
                    return
                arrived, monotonic_ns, raw = item
                await asyncio.to_thread(self._persist, arrived, monotonic_ns, raw)
                self.notifications += 1
                for original in self.decoder.feed(raw):
                    frame = _protocol_numbers(original)
                    identity = frame.get("request_id")
                    if identity is None and frame.get("kind") == "event":
                        continue  # Buffered events are imported from complete logs only.
                    if not self.waiting or identity != self.waiting[0] or self.waiting[2].done():
                        raise ValueError("Unexpected sync reply identity")
                    if frame.get("kind") not in (self.waiting[1], "error"):
                        raise ValueError("Unexpected sync reply kind")
                    self.waiting[2].set_result(frame)
            finally:
                self.queue.task_done()

    async def request(self, action, **options):
        async with self.lock:
            if self.failure or self.worker is None or self.worker.done():
                raise RuntimeError("Watch notification persistence is not healthy")
            await self.identity_check()
            if self.link_proof is not None and action != 'security':
                if self._live_security is None:
                    raise ValueError('Independent security handshake must precede watch data')
                await self.link_proof.authorize(self.client,self._live_security)
            request_id = uuid.uuid4().hex
            expected = {"info": "info", "list": "manifest", "read": "chunk", "seal": "manifest",
                        "ack": "ack", "syncTime": "time_sync", "security": "security", "authorizeStoredKey":"link_authorized"}[action]
            future = asyncio.get_running_loop().create_future()
            self.waiting = (request_id, expected, future)
            try:
                for part in write_chunks(build_command(action, request_id, **options)):
                    await self.identity_check()
                    if self.link_proof is not None and action != 'security':
                        await self.link_proof.authorize(self.client,self._live_security)
                    await asyncio.wait_for(self.client.write_gatt_char(UART_WRITE, part, response=True), 5)
                done, _ = await asyncio.wait((future, self.worker), timeout=35 if action == "ack" else 10,
                                             return_when=asyncio.FIRST_COMPLETED)
                if self.worker in done:
                    await self.worker
                    raise RuntimeError("Watch UART consumer stopped")
                if self.failure:
                    raise self.failure
                if future not in done:
                    raise TimeoutError("Watch sync reply deadline exceeded")
                result = future.result()
                if result.get("kind") == "error":
                    raise ValueError("Watch rejected sync operation")
                if action == 'security':
                    self._live_security = {key:result.get(key) for key in ('connected','encrypted','mitm_protected','bonded')}
                elif self.link_proof is not None:
                    if action in ('authorizeStoredKey','info'):
                        if (result.get('security_proof_mode')!=STORED_KEY_MODE or result.get('pairing_locked') is not True):
                            raise ValueError('Stored-key watch authorization was not confirmed')
                        self._live_security=result.get('link_security',{})
                    # Observe queued disconnect/pair/drop and key changes before
                    # accepting a reply or advancing toward an ACK.
                    await self.link_proof.authorize(self.client,self._live_security)
                return result
            finally:
                self.waiting = None
                if not future.done():
                    future.cancel()

    async def close(self):
        try:
            with suppress(Exception):
                await asyncio.wait_for(self.client.stop_notify(UART_NOTIFY), 3)
            if self.worker is not None:
                if not self.worker.done():
                    await asyncio.wait_for(self.queue.put(None), 2)
                await asyncio.wait_for(self.worker, 10)
            if self.failure:
                raise self.failure
        finally:
            if self.worker and not self.worker.done():
                self.worker.cancel()
                await asyncio.gather(self.worker, return_exceptions=True)
            if self.handle:
                self.handle.close()


def _json(path, default=None):
    try:
        result = json.loads(require_nas_path(path).read_text())
    except FileNotFoundError:
        return {} if default is None else default
    if not isinstance(result, dict):
        raise ValueError("Private sync state must be a JSON object")
    return result


def _manifest(frame):
    files = frame.get("files") if isinstance(frame, dict) and frame.get("kind") == "manifest" else None
    if not isinstance(files, list) or len(files) > MAX_FILES:
        raise ValueError("Invalid bounded backlog manifest")
    names, total = set(), 0
    for item in files:
        if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                or not NAME.fullmatch(item["name"]) or item["name"] in names
                or type(item.get("active")) is not bool):
            raise ValueError("Invalid or duplicate backlog identity")
        names.add(item["name"])
        total += integer(item.get("length"), maximum=MAX_FILE_BYTES)
    if total > MAX_FILE_BYTES or sum(item["active"] for item in files) > 1:
        raise ValueError("Backlog manifest exceeds bounds")
    return files


def _event_scope(raw, name):
    session = NAME.fullmatch(name)[1]
    sequences = []
    for line in raw.splitlines(keepends=True):
        if not line.endswith(b"\n") or not line.startswith(b"HMON1 "):
            raise ValueError("Backlog contains partial or unrecognised source lines")
        frame = decode_json(line[6:].strip())
        event = frame.get("record") if isinstance(frame, dict) and frame.get("kind") == "event" else None
        if (not isinstance(event, dict) or event.get("schema") != SCHEMA
                or event.get("session_id") != session or event.get("hardware") != "BANGLEJS2"
                or event.get("logger_version") not in ("healthmon-1", LOGGER_VERSION)):
            raise ValueError("Backlog does not match its immutable session")
        sequences.append(integer(event.get("seq")))
    if not sequences or sequences != list(range(len(sequences))):
        raise ValueError("Backlog session is incomplete or reordered")
    return session, sequences[-1]


def _clock_evidence(root, anchors, session, last_seq, source):
    anchor = anchors.get(session)
    if anchor is None:
        return {}
    if not isinstance(anchor, dict):
        raise ValueError("Invalid clock anchor")
    path = require_nas_path(anchor["receipt_path"])
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != anchor["receipt_sha256"]:
        raise ValueError("Clock receipt no longer matches its durable anchor")
    receipt = json.loads(raw)
    if (receipt.get("verified") is not True or receipt.get("session_id") != session
            or receipt.get("first_seq") != 0 or anchor.get("first_seq") != 0):
        raise ValueError("Clock receipt is not scoped to this new session")
    # A start-only anchor cannot prove the watch clock stayed valid offline.
    # Only a separately preserved pre-reset endpoint bounds the old session.
    if not anchor.get("end_receipt_path") or not anchor.get("end_receipt_sha256"):
        return {}
    end_raw = require_nas_path(anchor["end_receipt_path"]).read_bytes()
    if hashlib.sha256(end_raw).hexdigest() != anchor["end_receipt_sha256"]:
        raise ValueError("Session endpoint clock receipt has changed")
    end = json.loads(end_raw)
    if (end.get("verified") is not True or end.get("session_id") != session
            or end.get("last_seq") != last_seq):
        return {}
    epochs = [integer(decode_json(line[6:].strip())["record"].get("device_time_ms"))
              for line in source.splitlines()]
    # The after-info check is sampled later than begin()/seq0. Its wire epoch is
    # retained as the host-correlated anchor, while the same accepted clock-set
    # receipt supplies the lower device bound of this newly created session.
    first_ms = integer(receipt.get("session_started_watch_epoch_ms", receipt["watch_epoch_ms"]))
    last_ms = integer(end["watch_epoch_ms"])
    if (epochs != sorted(epochs) or last_ms < first_ms
            or any(value < first_ms - 2000 or value > last_ms + 2000 for value in epochs)):
        return {}
    evidence = {key: receipt[key] for key in
                ("evidence_id", "checked_at_utc", "watch_epoch_ms", "first_seq", "max_skew_ms")}
    evidence.update(verified=True, last_seq=last_seq)
    return {session: evidence}


def _record_info(root, directory, filename, info):
    """A known storage-loss warning survives a later healthy watch restart."""
    path = require_nas_path(directory / filename)
    save_json(path, info)
    count = integer(info["backlog_unstored_events"])
    if count:
        latch_path = root / "devices" / "bangle2" / "sync-loss-review.json"
        previous = _json(latch_path)
        save_json(latch_path, {**previous, "review_required": True,
                  "first_detected_at": previous.get("first_detected_at", utc_now()),
                  "first_evidence": previous.get("first_evidence", str(path)),
                  "latest_evidence": str(path), "last_detected_at": utc_now(),
                  "maximum_unstored_events": max(count, integer(previous.get("maximum_unstored_events", 0)))})


def loss_review_required(root):
    document = _json(root / "devices" / "bangle2" / "sync-loss-review.json",
                     default={"review_required": False})
    # A malformed latch never silently becomes a healthy reader.
    if type(document.get("review_required")) is not bool:
        raise ValueError("Loss evidence review state must be explicit")
    return document["review_required"]


def backup_bucket(moment=None):
    moment = moment or datetime.now(timezone.utc)
    if not isinstance(moment, datetime) or moment.utcoffset() != timezone.utc.utcoffset(moment):
        raise ValueError("Watch backup buckets require an explicit UTC time")
    return moment.replace(hour=moment.hour // 6 * 6, minute=0, second=0, microsecond=0).strftime("%Y%m%dT%HZ")


def _optional_backup_receipt(path):
    try:
        document = json.loads(require_nas_path(path).read_text())
    except FileNotFoundError:
        return None
    if not isinstance(document, dict):
        raise ValueError("Watch backup receipt must be an object")
    return document


def _snapshot_receipt(path, expected=_NO_BACKUP_RECEIPT):
    """Verify the immutable bytes and SQLite structure, including on retries."""
    path = require_nas_path(path)
    raw = path.read_bytes()
    actual = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    if (not raw or expected is not _NO_BACKUP_RECEIPT and (not isinstance(expected, dict)
            or type(expected.get("bytes")) is not int or expected != actual)):
        raise ValueError("Watch backup bytes differ from their durable receipt")
    with closing(store.read_only(path)) as verification:
        if verification.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Watch backup snapshot integrity check failed")
    return actual


def _backup_pair(root, database, bucket):
    """Called only while the ordinary database writer lease is held."""
    if not re.fullmatch(r"\d{8}T(?:00|06|12|18)Z", bucket):
        raise ValueError("Invalid six-hour backup bucket")
    directory = require_nas_path(root / "backups" / "bangle-sync" / bucket)
    directory.mkdir(parents=True, exist_ok=True)
    before, after = directory / "before.sqlite3", directory / "after.sqlite3"
    marker, pending = directory / "complete.json", directory / "pending.json"
    complete = _optional_backup_receipt(marker)
    if complete is not None:
        if complete.get("bucket") != bucket or complete.get("status") != "complete":
            raise ValueError("Watch backup completion marker is invalid")
        _snapshot_receipt(before, complete.get("before"))
        _snapshot_receipt(after, complete.get("after"))
        return directory, complete, True
    receipt = _optional_backup_receipt(pending)
    if receipt is not None:
        if receipt.get("bucket") != bucket or receipt.get("status") != "pending":
            raise ValueError("Watch backup recovery receipt is invalid")
        _snapshot_receipt(before, receipt.get("before"))
    else:
        try:
            before_bytes = require_nas_path(before).read_bytes()
        except FileNotFoundError:
            store.backup(database, require_nas_path(before))
        else:
            # A crash before the pending receipt is recoverable only while the
            # immutable before file still exactly matches the committed DB.
            if before_bytes != require_nas_path(database).read_bytes():
                raise ValueError("Unreceipted watch backup requires review")
        receipt = {"bucket": bucket, "status": "pending", "started_at": utc_now(),
                   "before": _snapshot_receipt(before)}
        save_json(pending, receipt)
    return directory, receipt, False


def import_export(root, profile, source, raw, parsed):
    """Commit each source; require one immutable backup pair per six-hour UTC bucket."""
    database = default_database()
    stream = "bangle2-" + hashlib.sha256(profile["device_id"].encode()).hexdigest()[:16]
    with closing(store.connect(database)) as connection:
        directory, receipt, complete = _backup_pair(root, database, backup_bucket())
        result = store.import_parsed(connection, source, raw, stream, VERSION, parsed)
        if not complete:
            after = require_nas_path(directory / "after.sqlite3")
            try:
                after.read_bytes()
            except FileNotFoundError:
                snapshot = require_nas_path(database).read_bytes()
                receipt["after"] = {"bytes": len(snapshot), "sha256": hashlib.sha256(snapshot).hexdigest()}
                # Persist the expected bytes before creating the immutable file.
                save_json(directory / "pending.json", receipt)
                store.backup(database, after)
            else:
                if "after" not in receipt:
                    raise ValueError("Unreceipted after backup requires review")
            _snapshot_receipt(after, receipt["after"])
            completed = {**receipt, "status": "complete", "completed_at": utc_now()}
            save_json(directory / "complete.json", completed)
            # An ACK cannot follow a missing or unreadable completion marker.
            published = _optional_backup_receipt(directory / "complete.json")
            if published != completed:
                raise OSError("Watch backup completion marker was not durable")
    return result


async def sync_cycle(rpc, root, profile, directory, *, clock_probe=host_time_status,
                     importer=import_export, monotonic=time.monotonic, handshake_complete=None):
    """One bounded fake-RPC-testable transaction; no raw source leaves NAS."""
    validate_profile(profile)
    directory = require_nas_path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    state_path = require_nas_path(root / "devices" / "bangle2" / "clock-anchors.json")
    anchors = _json(state_path)
    initial_host = await asyncio.to_thread(clock_probe)
    initial_started = monotonic()
    info = await rpc.request("info")
    validate_info(info, profile, getattr(rpc,'link_proof',None))
    if handshake_complete is not None:
        await handshake_complete()
    initial_finished = monotonic()
    host = await asyncio.to_thread(clock_probe)
    _record_info(root, directory, "initial-info.json", info)
    epoch = host.get("epoch_seconds")
    if (host.get("verified") is not True or type(epoch) not in (int, float)
            or not math.isfinite(epoch) or not 1577836800 <= epoch <= 4102444800):
        raise ValueError("Verified host clock evidence is required")
    clock_path = directory / "clock-receipt.json"
    clock_receipt = {"evidence_id": uuid.uuid4().hex, "before": info, "host": host,
                     "initial_host_before": initial_host,
                     "requested_epoch_seconds": None, "started_at": utc_now(), "verified": False,
                     "clock_window_policy_ms": MAX_CLOCK_WINDOW_MS}
    save_json(clock_path, clock_receipt)  # Before any clock write.
    end_path = directory / "session-end.json"
    end_seq = integer(info["next_seq"]) - 1
    end = {"session_id": info["session_id"], "watch_epoch_ms": integer(info["watch_epoch_ms"]),
           "last_seq": end_seq, "verified": False}
    prior_lag = 0
    if info["session_id"] in anchors:
        prior = anchors[info["session_id"]]
        prior_raw = require_nas_path(Path(prior["receipt_path"])).read_bytes()
        if hashlib.sha256(prior_raw).hexdigest() != prior["receipt_sha256"]:
            raise ValueError("Prior session clock receipt changed")
        prior_receipt = json.loads(prior_raw)
        prior_lag = integer(prior_receipt.get("max_skew_ms"), maximum=MAX_CLOCK_WINDOW_MS)
    try:
        endpoint = clock_window(info["watch_epoch_ms"], initial_host, host,
                                initial_started, initial_finished, lag_budget_ms=prior_lag)
        end.update(clock_window=endpoint, checked_at_utc=endpoint["checked_at_utc"],
                   max_skew_ms=endpoint["max_skew_ms"], verified=end_seq >= 0)
    except HostClockWindowError:
        raise
    except ValueError as error:
        # Clock correction is allowed when the old watch clock is wrong. An
        # invalid old endpoint leaves those exact original times unverified.
        end.update(clock_check_error=str(error))
    save_json(end_path, end)
    if info["session_id"] in anchors:
        anchors[info["session_id"]].update(end_receipt_path=str(end_path),
                        end_receipt_sha256=hashlib.sha256(require_nas_path(end_path).read_bytes()).hexdigest())
        save_json(state_path, anchors)
    # Resample after the pre-write NAS receipts. Persist this exact requested
    # epoch before the command, and measure the remaining NAS/BLE/start-emission
    # latency instead of requiring the later reply to equal the earlier epoch.
    request_host = await asyncio.to_thread(clock_probe)
    epoch = request_host.get("epoch_seconds")
    if (request_host.get("verified") is not True or type(epoch) not in (int, float)
            or not math.isfinite(epoch) or not 1577836800 <= epoch <= 4102444800):
        raise ValueError("Verified host clock evidence is required")
    request_started = monotonic()
    clock_receipt.update(requested_epoch_seconds=epoch, request_host=request_host)
    save_json(clock_path, clock_receipt)
    changed = await rpc.request("syncTime", epoch_seconds=epoch)
    request_finished = monotonic()
    request_host_after = await asyncio.to_thread(clock_probe)
    info_host_before = await asyncio.to_thread(clock_probe)
    info_started = monotonic()
    after = await rpc.request("info")
    info_finished = monotonic()
    validate_info(after, profile, getattr(rpc,'link_proof',None))
    host_after = await asyncio.to_thread(clock_probe)
    _record_info(root, directory, "after-clock-info.json", after)
    clock_receipt.update(after=after, reply=changed, host_after=host_after,
                         request_host_after=request_host_after, info_host_before=info_host_before,
                         request_monotonic=[request_started, request_finished],
                         info_monotonic=[info_started, info_finished])
    save_json(clock_path, clock_receipt)
    session = changed.get("session_id")
    watch_ms = integer(changed.get("watch_epoch_ms"))
    first_seq = integer(changed.get("first_seq"))
    if (changed.get("kind") != "time_sync" or not isinstance(session, str) or not SESSION.fullmatch(session)
            or session == info["session_id"] or changed.get("previous_session_id") != info["session_id"]
            or after["session_id"] != session or first_seq != 0
            or integer(after["watch_epoch_ms"]) < watch_ms
            or integer(changed.get("last_seq")) >= integer(changed.get("next_seq"))):
        raise ValueError("New-session clock correction was not verified")
    reply_window = clock_window(watch_ms, request_host, request_host_after,
                                request_started, request_finished)
    applied_lag = math.ceil(reply_window["host_utc_elapsed_ms"])
    info_window = clock_window(after["watch_epoch_ms"], info_host_before, host_after,
                               info_started, info_finished, lag_budget_ms=applied_lag)
    clock_receipt.update(verified=True, after=after, reply=changed, session_id=session,
                         first_seq=first_seq, watch_epoch_ms=integer(after["watch_epoch_ms"]),
                         session_started_watch_epoch_ms=math.floor(epoch * 1000),
                         max_skew_ms=info_window["max_skew_ms"],
                         checked_at_utc=info_window["checked_at_utc"],
                         clock_windows={"sync_reply": reply_window, "after_info": info_window},
                         finished_at=utc_now())
    save_json(clock_path, clock_receipt)
    clock_bytes = require_nas_path(clock_path).read_bytes()
    anchors[session] = {"receipt_path": str(clock_path), "receipt_sha256": hashlib.sha256(clock_bytes).hexdigest(),
                        "first_seq": first_seq}
    save_json(state_path, anchors)
    files = _manifest(await rpc.request("list"))
    exported = acknowledged = 0
    for item in files:
        if item["active"]:
            continue
        length = integer(item["length"], minimum=1, maximum=MAX_FILE_BYTES)
        name, data = item["name"], bytearray()
        source = require_nas_path(directory / name)
        receipt_path = require_nas_path(directory / (name + ".receipt.json"))
        try:
            while len(data) < length:
                count = min(256, length - len(data))
                reply = await rpc.request("read", name=name, offset=len(data), length=count)
                if reply.get("kind") != "chunk" or reply.get("name") != name or integer(reply.get("offset")) != len(data):
                    raise ValueError("Backlog read identity or offset changed")
                try:
                    chunk = base64.b64decode(reply["data_b64"], validate=True)
                except (KeyError, TypeError, ValueError, binascii.Error) as error:
                    raise ValueError("Invalid backlog chunk") from error
                if len(chunk) != count:
                    if 0 < len(chunk) < count:
                        data.extend(chunk)
                    raise ValueError("Backlog transfer is partial")
                data.extend(chunk)
            raw = bytes(data)
            preserve_bytes(source, raw)
            if source.read_bytes() != raw:
                raise OSError("NAS source readback differs")
            session_id, last_seq = _event_scope(raw, name)
            evidence = _clock_evidence(root, anchors, session_id, last_seq, raw)
            parsed = parse_bangle(raw, collection_id="bangle-auto-sync", clock_evidence=evidence)
            if parsed["issues"]:
                save_json(directory / (name + ".review.json"), parsed)
                # A zero HR estimate is an ordinary unworn/charging outcome,
                # not an incomplete log. Preserve its issue and any valid steps;
                # every unknown or malformed-source issue still withholds ACK.
                if any(issue.get("code") != "no_heart_rate_estimate" for issue in parsed["issues"]):
                    raise ValueError("Backlog parser requires review; acknowledgement withheld")
            current = _manifest(await rpc.request("list"))
            match = [entry for entry in current if entry["name"] == name]
            if len(match) != 1 or match[0]["active"] or match[0]["length"] != length:
                raise ValueError("Backlog changed or became active")
            result = await asyncio.to_thread(importer, root, profile, source, raw, parsed)
            checksum, digest = zlib.crc32(raw) & 0xFFFFFFFF, hashlib.sha256(raw).hexdigest()
            receipt = {"name": name, "length": length, "crc32": checksum, "sha256": digest,
                       "source": str(source), "complete": True, "database_committed": True,
                       "import_result": result, "acknowledged": False, "durable_at": utc_now()}
            save_json(receipt_path, receipt)
            if (hashlib.sha256(source.read_bytes()).hexdigest() != digest
                    or _json(receipt_path).get("database_committed") is not True):
                raise OSError("Durable NAS source and import receipt were not verified")
            exported += 1
            ack = await rpc.request("ack", name=name, length=length, crc32=checksum)
            if (ack.get("kind") != "ack" or ack.get("name") != name
                    or integer(ack.get("length")) != length or integer(ack.get("crc32"), maximum=0xFFFFFFFF) != checksum
                    or ack.get("status") not in ("erased", "already_absent")):
                raise ValueError("Exact closed-file acknowledgement was not confirmed")
            receipt.update(acknowledged=True, acknowledgement=ack, acknowledged_at=utc_now())
            save_json(receipt_path, receipt)
            acknowledged += 1
        except BaseException:
            if data and not source.exists():
                preserve_bytes(directory / (name + ".partial"), bytes(data))
            raise
    remaining = _manifest(await rpc.request("list"))
    if any(not item["active"] for item in remaining):
        raise ValueError("Closed watch backlog remains after sync")
    final_info = await rpc.request("info")
    validate_info(final_info, profile, getattr(rpc,'link_proof',None))
    _record_info(root, directory, "final-info.json", final_info)
    if final_info["backlog_stopped"]:
        raise ValueError("Watch backlog remains stopped")
    result = {"status": "sync_complete", "files_imported": exported,
              "files_acknowledged": acknowledged, "details_saved_on_nas": True,
              "loss_review_required": loss_review_required(root)}
    save_json(directory / "result.json", result)
    return result


def radio_lock_path():
    gateway = gateway_name()
    if not gateway:
        raise ValueError("A scoped gateway is required")
    return Path("/run/user") / str(os.geteuid()) / ("health-radio-operation-" + gateway + ".lock")


@contextmanager
def radio_operation_lock():
    with watch_operation_lock():
        yield


def _process_start(pid):
    text = Path("/proc").joinpath(str(pid), "stat").read_text()
    return text.rsplit(") ", 1)[1].split()[19]


def previous_owner_dead(previous, current, process_start=_process_start):
    if (previous.get("gateway") != current["gateway"] or previous.get("hostname") != current["hostname"]
            or not isinstance(previous.get("boot_id"), str) or not previous["boot_id"]
            or type(previous.get("pid")) is not int or previous["pid"] <= 1
            or not isinstance(previous.get("start"), str) or not previous["start"]):
        raise RuntimeError("A foreign or ambiguous watch sync lease requires review")
    if previous["boot_id"] != current["boot_id"]:
        return True
    try:
        return process_start(previous["pid"]) != previous["start"]
    except FileNotFoundError:
        return True


@contextmanager
def sync_owner(root):
    """A local abstract socket serializes same-host stale-lease recovery."""
    local = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    local.bind("\0health-monitor-bangle-sync")
    path = require_nas_path(root / "devices" / "bangle2" / "sync-owner.lock")
    owner = {"token": uuid.uuid4().hex, "gateway": gateway_name(), "hostname": socket.gethostname(),
             "pid": os.getpid(), "start": _process_start(os.getpid()),
             "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip()}
    acquired = False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.mkdir()
        except FileExistsError:
            previous = _json(path / "owner.json")
            if not previous_owner_dead(previous, owner):
                raise RuntimeError("Another watch sync owner is still alive")
            archived = require_nas_path(path.with_name("sync-owner-recovered-" + uuid.uuid4().hex))
            os.rename(path, archived)
            path.mkdir()
        save_json(path / "owner.json", owner)
        acquired = True
        yield
    finally:
        if acquired and _json(path / "owner.json").get("token") == owner["token"]:
            require_nas_path(path / "owner.json").unlink()
            path.rmdir()
        local.close()


async def preflight():
    protect_runtime()
    root = data_root()
    require_bluetooth_nas_storage(root)
    profile = load_profile(root)
    validate_profile(profile)
    controller = await resolve_identity(profile)
    await require_identity(controller["name"], controller["address"])
    if not bond_saved_on_nas(root, profile["address"], controller["address"]):
        raise ValueError("This gateway lacks the watch's authenticated NAS bond")
    await asyncio.to_thread(host_time_status)
    if not radio_lock_path().parent.is_dir():
        raise RuntimeError("Private user runtime directory is required")
    return {"status": "sync_preflight_ready", "details_saved_on_nas": True}


async def require_disconnected_target(profile,controller):
    """A proof operation cannot attach to an earlier physical connection."""
    from dbus_fast import BusType
    from dbus_fast.aio import MessageBus
    bus=await MessageBus(bus_type=BusType.SYSTEM).connect()
    try:
        path='/org/bluez/'+controller['name']+'/dev_'+profile['address'].upper().replace(':','_')
        tree=await asyncio.wait_for(bus.introspect('org.bluez',path),5)
        props=bus.get_proxy_object('org.bluez',path,tree).get_interface('org.freedesktop.DBus.Properties')
        for _ in range(20):
            connected=(await asyncio.wait_for(props.call_get('org.bluez.Device1','Connected'),5)).value
            if connected is False:
                return
            if connected is not True:
                raise ValueError('Explicit disconnected target state is required')
            await asyncio.sleep(.25)
        raise ValueError('Stored-key proof requires a fresh disconnected target')
    finally:
        bus.disconnect()


async def sync_once(*, scan_seconds=15, link_monitor=None):
    protect_runtime()
    root = data_root()
    require_bluetooth_nas_storage(root)
    profile = load_profile(root)
    validate_profile(profile)
    stored_key=security_mode(profile)==STORED_KEY_MODE
    if stored_key != (link_monitor is not None):
        raise ValueError('Stored-key profile and receive-only monitor must agree')
    controller = await resolve_identity(profile)

    async def identity():
        await require_identity(controller["name"], controller["address"])
        await asyncio.to_thread(require_bluetooth_nas_storage, root)
        if not await asyncio.to_thread(bond_saved_on_nas, root, profile["address"], controller["address"]):
            raise ValueError("The gateway's authenticated NAS bond is unavailable")

    await identity()
    from bleak import BleakClient, BleakScanner
    found = asyncio.get_running_loop().create_future()

    def advertisement(device, _data):
        if device.address.casefold() == profile["address"].casefold() and not found.done():
            found.set_result(device)
    async with BleakScanner(detection_callback=advertisement, bluez={"adapter": controller["name"]}):
        device = await asyncio.wait_for(found, scan_seconds)
    with radio_operation_lock():
        await identity()
        armed=None
        client_options={"pair":False,"timeout":60,"bluez":{"adapter":controller['name']}}
        if stored_key:
            def disconnected(_client):
                if armed is not None:
                    armed.revoke('disconnected')
            client_options['disconnected_callback']=disconnected
        client = BleakClient(device, **client_options)
        directory = require_nas_path(root / "devices" / "bangle2" / "sync-runs" / uuid.uuid4().hex)
        rpc = None
        try:
            if stored_key:
                await require_disconnected_target(profile,controller)
                armed=await link_monitor.arm(root,profile,controller,client)
                # Arm setup writes to NAS. Recheck immediately before Connect
                # so a physical link arriving during setup cannot be adopted.
                await require_disconnected_target(profile,controller)
            rpc = DurableUART(client, directory / "transport", identity,link_proof=armed)
            async with AsyncExitStack() as handshake:
                if not stored_key:
                    await handshake.enter_async_context(reconnect_agent(root, profile, controller, directory / "agent"))
                await asyncio.wait_for(client.connect(), 60)
                await identity()
                notify, write = client.services.get_characteristic(UART_NOTIFY), client.services.get_characteristic(UART_WRITE)
                if not notify or not write or "notify" not in notify.properties or "write" not in write.properties:
                    raise ValueError("The expected authenticated UART service is unavailable")
                await rpc.start()
                await wait_authenticated(lambda: rpc.request("security"), profile, directory / "handshake",link_proof=armed,client=client)
                if stored_key:
                    await rpc.request('authorizeStoredKey')
                # Keep the default dispatcher through the first real info
                # proof, then release it before clock/file/database work.
                result = await asyncio.wait_for(sync_cycle(rpc, root, profile, directory / "cycle",
                                                          handshake_complete=handshake.aclose), 1800)
            await rpc.close()
            rpc = None
            return result
        except BaseException as error:
            with suppress(Exception):
                save_json(directory / "failure.json", {"failed_at": utc_now(), "error_type": type(error).__name__,
                                                       "error": str(error), "watch_reset": False})
            raise
        finally:
            try:
                if rpc:
                    await rpc.close()
            finally:
                with suppress(Exception):
                    await asyncio.wait_for(client.disconnect(), 5)
                if armed is not None:
                    await armed.close()


def update_status(root, previous, *, success=None, error=None, activity="waiting"):
    status = dict(previous)
    status.setdefault("health", "awaiting_first_sync")
    status.update(updated_at=utc_now(), activity=activity, automatic_reconnect=True, paired=False, radio_reset=False)
    if success is not None:
        status.update(health="ready", last_success_at=utc_now(), last_result=success,
                      consecutive_failures=0, backlog_pending=False)
    elif error is not None:
        status.update(health="needs_attention", backlog_pending=True,
                      consecutive_failures=status.get("consecutive_failures", 0) + 1,
                      last_failure_at=utc_now(), last_failure_type=type(error).__name__)
    status["loss_review_required"] = loss_review_required(root)
    if status["loss_review_required"]:
        status["health"] = "needs_attention"
    save_json(root / "devices" / "bangle2" / "sync-status.json", status)
    return status


async def _idle_pause(seconds, link_monitor=None):
    """Keep an unarmed monitor quiescent without increasing NAS heartbeats."""
    if link_monitor is None:
        await asyncio.sleep(seconds)
        return
    loop=asyncio.get_running_loop();deadline=loop.time()+seconds
    while loop.time()<deadline:
        await link_monitor.discard_idle()
        await asyncio.sleep(min(1,max(0,deadline-loop.time())))
        await link_monitor.discard_idle()


async def serve(*, interval=300, retry_seconds=30, link_monitor=None):
    protect_runtime()
    root = data_root()
    status = _json(root / "devices" / "bangle2" / "sync-status.json")
    with sync_owner(root):
        while True:
            attempt = asyncio.create_task(sync_once(link_monitor=link_monitor))
            try:
                while True:
                    done, _ = await asyncio.wait((attempt,), timeout=10)
                    if done:
                        result = attempt.result()
                        break
                    status = update_status(root, status, activity="syncing")
            except Exception as error:
                status = update_status(root, status, error=error)
                delay = min(interval, retry_seconds * 2 ** min(status["consecutive_failures"] - 1, 4))
            else:
                status = update_status(root, status, success=result)
                delay = interval
            finally:
                if not attempt.done():
                    attempt.cancel()
                    await asyncio.gather(attempt, return_exceptions=True)
            # Heartbeats continue while away/retrying; success is never invented.
            deadline = asyncio.get_running_loop().time() + delay
            while asyncio.get_running_loop().time() < deadline:
                status = update_status(root, status)
                await _idle_pause(min(10, max(0, deadline - asyncio.get_running_loop().time())),link_monitor)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preflight", action="store_true")
    modes.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, choices=range(30, 3601), default=300)
    parser.add_argument('--stored-key-proof',action='store_true',help='Explicit reviewed receive-only stored-key policy')
    args = parser.parse_args(argv)
    monitor=None
    try:
        if args.stored_key_proof:
            from .bangle_link_monitor import open_receive_only_monitor
            monitor=open_receive_only_monitor()  # Drops all capabilities before private reads.
        if args.preflight:
            result = asyncio.run(preflight())
        elif args.once:
            protect_runtime()
            with sync_owner(data_root()):
                result = asyncio.run(sync_once(link_monitor=monitor))
        else:
            asyncio.run(serve(interval=args.interval,link_monitor=monitor))
            return 0
        print(json.dumps(result))
        return 0
    except Exception:
        # Detailed errors are saved on NAS by the cycle/service, never echoed.
        print(json.dumps({"status": "sync_failed", "details_saved_on_nas": False}))
        return 1
    finally:
        if monitor is not None:
            monitor.close()


if __name__ == "__main__":
    raise SystemExit(main())
