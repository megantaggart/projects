"""Bounded Bangle UART framing and read-only export helpers; no radio or I/O.

A collector must persist every notification on NAS before calling feed().
Commands do not pair, install code, set time or erase watch files.
"""

from __future__ import annotations

import base64
import binascii
import json
import re

from .bangle import MAX_LINE_BYTES, PREFIX, decode_json


UART_SERVICE = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
UART_WRITE = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
UART_NOTIFY = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"
MAX_EXPORT_BYTES = 1048576


def security_command(request_id: str) -> bytes:
    """Fixed metadata-only probe; no app, Storage, clock or security changes."""
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", request_id):
        raise ValueError("Invalid security request ID")
    return ('\x10(function(){var s=NRF.getSecurityStatus();Bluetooth.println("HMON1 "+JSON.stringify('
            '{kind:"security",request_id:' + json.dumps(request_id) +
            ',board:process.env.BOARD,firmware:process.env.VERSION,connected:!!s.connected,'
            'encrypted:!!s.encrypted,mitm_protected:!!s.mitm_protected,bonded:!!s.bonded}));})();\n').encode('ascii')


def command(action: str, request_id: str, *, name: str | None = None,
            offset: int = 0, length: int = 256) -> bytes:
    """Build one bounded REPL call, with echo suppressed for this line only."""
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", request_id):
        raise ValueError("Invalid request ID")
    args = [request_id]
    if action == "read":
        if not isinstance(name, str) or not re.fullmatch(r"hmon-[0-9a-f]{16}\.log", name):
            raise ValueError("Invalid backlog filename")
        if type(offset) is not int or type(length) is not int or not (0 <= offset <= MAX_EXPORT_BYTES and 1 <= length <= 256):
            raise ValueError("Invalid read bounds")
        args += [name, offset, length]
    elif action not in ("info", "list"):
        raise ValueError("Only read-only Bangle commands are supported")
    encoded = ",".join(json.dumps(arg, ensure_ascii=True) for arg in args)
    return ("\x10global.HMON." + action + "(" + encoded + ");\n").encode("ascii")


def write_chunks(payload: bytes, size: int = 20):
    """Yield conservative NUS writes; the caller awaits each GATT write."""
    if not isinstance(payload, bytes) or type(size) is not int or not 1 <= size <= 20:
        raise ValueError("Invalid UART write chunk")
    for offset in range(0, len(payload), size):
        yield payload[offset:offset + size]


class FrameDecoder:
    def __init__(self):
        self.pending = bytearray()

    def feed(self, notification: bytes) -> list[dict]:
        if not isinstance(notification, bytes) or len(notification) > 65536:
            raise ValueError("Notifications must be bytes")
        self.pending.extend(notification)
        frames = []
        while b"\n" in self.pending:
            line, _, rest = self.pending.partition(b"\n")
            self.pending = bytearray(rest)
            if len(line) > MAX_LINE_BYTES:
                raise ValueError("UART line exceeds limit")
            start = line.find(PREFIX)
            if start < 0:
                continue  # Console prompts remain in the preserved NAS source.
            try:
                frame = decode_json(bytes(line[start + len(PREFIX):]).strip())
            except (ValueError, UnicodeDecodeError) as exc:
                raise ValueError("Invalid Bangle UART frame") from exc
            if not isinstance(frame, dict):
                raise ValueError("Invalid Bangle UART object")
            frames.append(frame)
        if len(self.pending) > MAX_LINE_BYTES:
            raise ValueError("Incomplete UART line exceeds limit")
        return frames

    def finish(self):
        if self.pending.strip(b"> \r\t"):
            raise ValueError("Incomplete Bangle UART frame")


class ExportAssembler:
    """Assemble one manifest-sized prefix, tolerating exact chunk retries only."""
    def __init__(self, name: str, length: int):
        if not isinstance(name, str) or not re.fullmatch(r"hmon-[0-9a-f]{16}\.log", name):
            raise ValueError("Invalid backlog filename")
        if type(length) is not int or not 0 <= length <= MAX_EXPORT_BYTES:
            raise ValueError("Invalid manifest length")
        self.name, self.length = name, length
        self.data = bytearray()

    @property
    def next_offset(self):
        return len(self.data)

    @property
    def complete(self):
        return len(self.data) == self.length

    def add(self, frame: dict):
        if frame.get("kind") != "chunk" or frame.get("name") != self.name:
            raise ValueError("Unexpected export chunk")
        try:
            offset = int(frame["offset"])
            chunk = base64.b64decode(frame["data_b64"], validate=True)
        except (ValueError, KeyError, TypeError, binascii.Error) as exc:
            raise ValueError("Invalid export chunk") from exc
        if str(offset) != str(frame["offset"]) or not 0 <= offset <= self.length or len(chunk) > 256:
            raise ValueError("Invalid export bounds")
        # Active files may grow after the manifest. Read only the recorded prefix.
        chunk = chunk[:max(0, self.length - offset)]
        if offset < len(self.data):
            if offset + len(chunk) > len(self.data) or self.data[offset:offset + len(chunk)] != chunk:
                raise ValueError("Conflicting export retry")
            return
        if offset != len(self.data) or (not chunk and not self.complete):
            raise ValueError("Export has a gap or ended early")
        self.data.extend(chunk)

    def finish(self) -> bytes:
        if not self.complete:
            raise ValueError("Incomplete Bangle export")
        return bytes(self.data)
