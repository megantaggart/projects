"""Passive MR60BHA2 TinyFrame decoding and NAS-only preparation capture.

Protocol references and hardware gates: docs/mr60bha2.md. This module does not
send commands, configure a radar, create observations, or identify a person.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import struct
import time
from uuid import uuid4

from .storage import data_root, require_nas_path


PARSER_VERSION = "mr60bha2-tinyframe-v1"
SOF = 0x01
HEADER_SIZE = 8
MAX_PAYLOAD = 4096  # Defensive receiver limit; not a claimed vendor maximum.
_BASE_FLAGS = (
    "radar_estimate", "not_clinically_validated", "sensor_measurement_time_unknown",
    "target_association_unverified", "quality_not_reported",
)


def checksum(data: bytes) -> int:
    """Complement of the XOR of all supplied bytes (8-bit TinyFrame checksum)."""
    result = 0xFF
    for byte in data:
        result ^= byte
    return result


@dataclass(frozen=True)
class Frame:
    frame_id: int
    message_type: int
    payload: bytes = field(repr=False)
    raw: bytes = field(repr=False)
    start_offset: int = 0


class FrameParser:
    """Incremental framing with bounded payloads and checksum resynchronization.

    All received chunks must be preserved separately, including rejected bytes.
    Frame IDs are transport fields, not timestamps or stable health record IDs.
    """

    def __init__(self, *, max_payload: int = MAX_PAYLOAD):
        if not isinstance(max_payload, int) or not 12 <= max_payload <= 65535:
            raise ValueError("max_payload must be between 12 and 65535")
        self.max_payload = max_payload
        self._buffer = bytearray()
        self._offset = 0
        self.discarded_bytes = 0
        self.header_errors = 0
        self.data_errors = 0
        self.length_errors = 0

    @property
    def pending_bytes(self):
        return len(self._buffer)

    def _discard(self, count):
        del self._buffer[:count]
        self._offset += count
        self.discarded_bytes += count

    def feed(self, chunk: bytes) -> list[Frame]:
        self._buffer.extend(chunk)
        frames = []
        while self._buffer:
            if self._buffer[0] != SOF:
                index = self._buffer.find(bytes((SOF,)))
                self._discard(len(self._buffer) if index < 0 else index)
                continue
            if len(self._buffer) < HEADER_SIZE:
                break
            if checksum(self._buffer[:7]) != self._buffer[7]:
                self.header_errors += 1
                self._discard(1)
                continue
            frame_id, length, message_type = struct.unpack(">HHH", self._buffer[1:7])
            if length > self.max_payload:
                self.length_errors += 1
                self._discard(1)
                continue
            frame_size = HEADER_SIZE + length + 1
            if len(self._buffer) < frame_size:
                break
            raw = bytes(self._buffer[:frame_size])
            if checksum(raw[HEADER_SIZE:-1]) != raw[-1]:
                self.data_errors += 1
                self._discard(1)
                continue
            frames.append(Frame(frame_id, message_type, raw[HEADER_SIZE:-1], raw, self._offset))
            del self._buffer[:frame_size]
            self._offset += frame_size
        return frames

    def stats(self):
        return {"discarded_bytes": self.discarded_bytes, "header_errors": self.header_errors,
                "data_errors": self.data_errors, "length_errors": self.length_errors,
                "pending_bytes": self.pending_bytes}


def decode_frame(frame: Frame) -> dict:
    """Decode documented messages for inspection; retain unavailable/invalid values.

    No clinical ranges, alert rules, sample times or subject identity are inferred.
    Unknown types and unexpected payload lengths remain source evidence.
    """
    result = {"message_type": f"0x{frame.message_type:04X}", "quality_flags": list(_BASE_FLAGS)}
    layouts = {
        0x0A13: ("phase_estimates", "<fff", ("total_phase", "breath_phase", "heart_phase")),
        0x0A14: ("breathing_rate_estimate", "<f", ("rate_per_minute",)),
        0x0A15: ("heart_rate_estimate", "<f", ("rate_per_minute",)),
        0x0A16: ("target_distance_report", "<If", ("distance_valid_flag", "wire_distance_cm")),
        0xFFFF: ("firmware_report", "<BBBB", ("project", "major", "minor", "modified")),
    }
    if frame.message_type not in layouts:
        result.update(kind="unknown_message", status="preserved_only")
        return result
    kind, layout, names = layouts[frame.message_type]
    result["kind"] = kind
    if len(frame.payload) != struct.calcsize(layout):
        result["status"] = "unexpected_payload_length"
        result["quality_flags"].append("unexpected_payload_length")
        return result
    values = struct.unpack(layout, frame.payload)
    result["values"] = {}
    for name, value in zip(names, values):
        if isinstance(value, float) and not math.isfinite(value):
            result["values"][name] = None
            result["quality_flags"].append("nonfinite_float")
        else:
            result["values"][name] = value
    result["status"] = "decoded_unreviewed"
    if frame.message_type in (0x0A14, 0x0A15):
        value = result["values"]["rate_per_minute"]
        if value is None or value <= 0:
            result["quality_flags"].append("rate_unavailable_or_invalid")
    if frame.message_type == 0x0A16:
        flag, distance = values
        valid = flag == 1 and math.isfinite(distance) and distance >= 0
        result["values"]["distance_cm"] = distance if valid else None
        if not valid:
            result["quality_flags"].append("distance_unavailable_or_invalid")
    return result


class CaptureLog:
    """Append and fsync raw chunks before decoding; every target is NAS-checked."""

    def __init__(self, session_id: str, *, firmware_label: str, transport: str, hardware_profile=None):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", session_id):
            raise ValueError("Invalid radar session ID")
        if not isinstance(firmware_label, str) or not firmware_label.strip():
            raise ValueError("A recorded firmware label (or unknown) is required")
        if transport != "direct-uart-tinyframe":
            raise ValueError("Only verified direct UART TinyFrame capture is supported")
        directory = require_nas_path(data_root() / "devices" / "mr60bha2" / session_id)
        directory.mkdir(parents=True, exist_ok=False)
        self.path = require_nas_path(directory / "capture.jsonl")
        self._handle = self.path.open("x", encoding="utf-8", newline="\n")
        self.sequence = 0
        try:
            self.write({"kind": "session", "model": "MR60BHA2", "firmware_label": firmware_label,
                        "transport": transport, "parser_version": PARSER_VERSION,
                        "source_kind": "contactless_radar_estimate", "value_origin": "estimated",
                        "capture_era": "current", "acquisition_method": "automatic_device",
                        "review_state": "unreviewed", "clock_sync": "unverified",
                        "time_semantics": "host_receive_time_only", "baud": 115200,
                        "hardware_validation": "pending", "database_import": "disabled",
                        "hardware_profile": hardware_profile})
        except BaseException:
            try:
                self._handle.close()
            except BaseException:
                pass  # Keep the original NAS write failure as the primary error.
            raise

    def write(self, event):
        require_nas_path(self.path)
        self._handle.write(json.dumps(event, sort_keys=True, allow_nan=False) + "\n")
        self._handle.flush()
        os.fsync(self._handle.fileno())

    def receive(self, parser, chunk, *, received_at, monotonic_ns):
        if not chunk:
            return 0
        self.sequence += 1
        # Preserve exact source bytes durably before parsing or processing them.
        self.write({"kind": "rx", "sequence": self.sequence, "received_at": received_at,
                    "monotonic_ns": monotonic_ns, "raw_hex": bytes(chunk).hex()})
        frames = parser.feed(chunk)
        for frame in frames:
            self.write({"kind": "frame", "completing_rx_sequence": self.sequence,
                        "received_at": received_at, "monotonic_ns": monotonic_ns,
                        "stream_offset": frame.start_offset, "frame_id": frame.frame_id,
                        "raw_hex": frame.raw.hex(), "decoded": decode_frame(frame)})
        return len(frames)

    def close(self):
        self._handle.close()


def capture_uart(port: Path, *, session_id: str, firmware_label: str, seconds: float = 30,
                 hardware_profile=None):
    """Linux-only passive 115200-8N1 capture, called only after physical gates.

    Opens a character device read-only. No UART commands, resets, firmware writes,
    device clock changes or database imports are implemented.
    """
    import selectors
    import stat
    import sys
    if not sys.platform.startswith("linux"):
        raise ValueError("Run radar capture on the Linux NAS agent")
    import fcntl
    import termios
    if not math.isfinite(seconds) or not 1 <= seconds <= 3600:
        raise ValueError("Capture duration must be between 1 and 3600 seconds")
    port = Path(port).resolve(strict=True)
    if not port.is_relative_to(Path("/dev")) or not stat.S_ISCHR(port.stat().st_mode):
        raise ValueError("Radar input must be an explicitly selected /dev character device")
    log = CaptureLog(session_id, firmware_label=firmware_label, transport="direct-uart-tinyframe",
                     hardware_profile=hardware_profile)
    descriptor = None
    original = None
    parser = FrameParser()
    frames = chunks = 0
    failure = None
    failure_traceback = None
    failure_stage = None
    stage = "opening_uart"
    capture_complete = False
    cleanup_errors = []

    def retain_failure(error, error_stage):
        nonlocal failure, failure_traceback, failure_stage
        if failure is None:
            failure, failure_traceback, failure_stage = error, error.__traceback__, error_stage
        else:
            cleanup_errors.append({"stage": error_stage, "error_type": type(error).__name__,
                                   "message": str(error)})

    try:
        descriptor = os.open(port, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
        stage = "configuring_uart"
        fcntl.ioctl(descriptor, termios.TIOCEXCL)
        original = termios.tcgetattr(descriptor)
        attributes = termios.tcgetattr(descriptor)
        attributes[0] = attributes[1] = attributes[3] = 0
        attributes[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attributes[4] = attributes[5] = termios.B115200
        attributes[6][termios.VMIN] = 0
        attributes[6][termios.VTIME] = 0
        termios.tcsetattr(descriptor, termios.TCSANOW, attributes)
        deadline = time.monotonic() + seconds
        stage = "receiving"
        with selectors.DefaultSelector() as selector:
            selector.register(descriptor, selectors.EVENT_READ)
            while time.monotonic() < deadline:
                if not selector.select(min(0.25, max(0, deadline - time.monotonic()))):
                    continue
                chunk = os.read(descriptor, 4096)
                if not chunk:
                    raise OSError("Radar input disconnected")
                received_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
                chunks += 1
                frames += log.receive(parser, chunk, received_at=received_at, monotonic_ns=time.monotonic_ns())
        capture_complete = True
    except BaseException as error:
        retain_failure(error, stage)
    finally:
        try:
            if descriptor is not None:
                try:
                    if original is not None:
                        termios.tcsetattr(descriptor, termios.TCSANOW, original)
                except BaseException as error:
                    retain_failure(error, "restoring_uart")
                finally:
                    try:
                        os.close(descriptor)
                    except BaseException as error:
                        retain_failure(error, "closing_uart")
            end = {"kind": "end", "status": "capture_failed" if failure else "duration_complete",
                   "capture_complete": capture_complete, "chunks": chunks,
                   "frames": frames, "parser_stats": parser.stats()}
            if failure is not None:
                end.update(error_type=type(failure).__name__, error_stage=failure_stage,
                           error_message=str(failure), cleanup_errors=cleanup_errors)
            try:
                # Error messages and cleanup diagnostics stay exclusively on NAS.
                log.write(end)
            except BaseException as error:
                retain_failure(error, "saving_end_record")
        finally:
            try:
                log.close()
            except BaseException as error:
                retain_failure(error, "closing_capture_log")
    if failure is not None:
        raise failure.with_traceback(failure_traceback)
    return {"status": "capture_saved_on_nas", "chunks": chunks, "frames": frames,
            "pending_bytes": parser.pending_bytes, "hardware_validation": "pending"}


def profile_template():
    """Return an unconfirmed profile containing no device identifiers."""
    return {
        "schema_version": 1, "model": "MR60BHA2", "model_confirmed": False,
        "transport": "direct-uart-tinyframe", "transport_confirmed": False,
        "supply": "unverified", "supply_confirmed": False, "uart_logic_volts": None,
        "rx_gnd_only_confirmed": False, "serial_by_id": None,
        "firmware_label": "unknown", "capture_seconds": 30,
    }


def _profile_path(path=None):
    return require_nas_path(path if path is not None else
                            data_root() / "devices" / "mr60bha2" / "profile.json")


def _read_profile(path=None):
    destination = _profile_path(path)
    created = False
    if not destination.exists():
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            with destination.open("x", encoding="utf-8") as output:
                json.dump(profile_template(), output, indent=2, allow_nan=False)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            created = True
        except FileExistsError:
            pass  # Another preflight created it; never overwrite its contents.
    profile = json.loads(require_nas_path(destination).read_text(encoding="utf-8"))
    if not isinstance(profile, dict):
        raise ValueError("Radar profile must be a JSON object")
    return profile, created


def _missing_profile_gates(profile):
    missing = []
    for field in ("model_confirmed", "transport_confirmed", "supply_confirmed", "rx_gnd_only_confirmed"):
        if profile.get(field) is not True:
            missing.append(field)
    for field, expected in (("schema_version", 1), ("model", "MR60BHA2"),
                            ("transport", "direct-uart-tinyframe"), ("uart_logic_volts", 3.3)):
        if profile.get(field) != expected:
            missing.append(field)
    if profile.get("supply") not in (
        "kit_5v_at_least_1a", "regulated_module_3v3_gt1a", "verified_carrier_input",
    ):
        missing.append("supply")
    serial = profile.get("serial_by_id")
    if (not isinstance(serial, str) or "\x00" in serial
            or PurePosixPath(serial).parent != PurePosixPath("/dev/serial/by-id")
            or PurePosixPath(serial).name in ("", ".", "..")):
        missing.append("serial_by_id")
    firmware = profile.get("firmware_label")
    if not isinstance(firmware, str) or not firmware.strip():
        missing.append("firmware_label")
    duration = profile.get("capture_seconds")
    if (isinstance(duration, bool) or not isinstance(duration, (int, float))
            or not math.isfinite(duration) or not 1 <= duration <= 3600):
        missing.append("capture_seconds")
    return missing


def preflight_profile(path=None):
    """Create/check NAS profile only; never stat, open or configure a UART."""
    profile, created = _read_profile(path)
    missing = _missing_profile_gates(profile)
    return {"status": "profile_created_on_nas" if created else
            "preflight_incomplete" if missing else "preflight_ready",
            "capture_ready": not missing, "missing_gates": missing,
            "uart_opened": False, "details_saved_on_nas": True}


def capture_from_profile(path=None, *, seconds=None):
    """Read identifiers/physical gates on NAS, keeping them out of process args."""
    profile, _ = _read_profile(path)
    if _missing_profile_gates(profile):
        raise ValueError("Radar NAS profile has incomplete arrival gates; run preflight")
    session = datetime.now(timezone.utc).strftime("capture-%Y%m%dT%H%M%S-") + uuid4().hex[:12]
    return capture_uart(Path(profile["serial_by_id"]), session_id=session,
                        firmware_label=profile["firmware_label"],
                        seconds=profile["capture_seconds"] if seconds is None else seconds,
                        hardware_profile={field: profile[field] for field in profile_template()})
