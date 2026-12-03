"""State-only migration backups; no API authentication or credential extraction.

The controller supplies require_destination, a verified NAS path guard. Health
records are not inputs to these helpers. Application databases may contain their
own credentials, so complete archives and manifests are private NAS artifacts.
"""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import sqlite3
import stat
import tarfile
import time


def stable_bytes(path: Path, attempts: int = 4) -> bytes:
    """Best-effort stable file copy; does not claim an application transaction."""
    for _ in range(attempts):
        if path.is_symlink():
            raise ValueError("Unsupported state backup file")
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > 512 * 1024 * 1024:
                raise ValueError("Unsupported state backup file")
            data = source.read()
            after = os.fstat(source.fileno())
        current = path.stat()
        if (before.st_ino, before.st_mtime_ns, before.st_size) == (after.st_ino, after.st_mtime_ns, after.st_size) == (current.st_ino, current.st_mtime_ns, current.st_size) and len(data) == after.st_size:
            return data
        time.sleep(0.1)
    raise RuntimeError("State file changed repeatedly during backup")


def sqlite_snapshot(database: Path) -> bytes:
    """Use SQLite's online backup API; never query or reuse application tokens."""
    source = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    destination = sqlite3.connect(":memory:")
    try:
        source.backup(destination, pages=256, sleep=0.1)
        if destination.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise RuntimeError("Application database snapshot failed integrity check")
        payload = destination.serialize()
        # The completed backup has incorporated committed WAL pages, but its
        # header can retain WAL mode. SQLite documents normalization of these
        # two format bytes before deserialize (sqlite.org/c3ref/deserialize.html).
        # Only the standalone backup copy changes; the live DB is untouched.
        payload = payload[:18] + b"\x01\x01" + payload[20:]
        verification = sqlite3.connect(":memory:")
        try:
            verification.deserialize(payload)
            if verification.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise RuntimeError("Serialized application backup failed integrity check")
        finally:
            verification.close()
        return payload
    finally:
        destination.close()
        source.close()


def write_archive(destination: Path, entries, require_destination) -> dict:
    """Atomically publish a private archive on guarded NAS; no local fallback."""
    destination = require_destination(destination)
    pending = require_destination(destination.with_name(destination.name + ".pending"))
    if destination.exists() or pending.exists():
        raise ValueError("A state backup target already exists")
    records = []
    try:
        with pending.open("xb") as output:
            os.fchmod(output.fileno(), 0o600)
            with tarfile.open(fileobj=output, mode="w:gz") as archive:
                for name, data, mode in entries:
                    relative = Path(name)
                    if relative.is_absolute() or ".." in relative.parts:
                        raise ValueError("Archive member escapes backup root")
                    info = tarfile.TarInfo(relative.as_posix())
                    info.size = len(data)
                    info.mode = mode & 0o777
                    info.mtime = int(time.time())
                    archive.addfile(info, io.BytesIO(data))
                    records.append({"name": info.name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            output.flush()
            os.fsync(output.fileno())
        # Verify every retained byte by reading the actual NAS artifact.
        with tarfile.open(require_destination(pending), "r:gz") as archive:
            members = archive.getmembers()
            if len(members) != len(records):
                raise RuntimeError("State archive member count mismatch")
            for member, record in zip(members, records):
                data = archive.extractfile(member).read()
                if member.name != record["name"] or hashlib.sha256(data).hexdigest() != record["sha256"]:
                    raise RuntimeError("State archive content verification failed")
        require_destination(destination)
        os.replace(pending, destination)
        with destination.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        return {"archive": str(destination), "archive_sha256": digest, "files": records}
    except BaseException:
        if pending.exists():
            require_destination(pending).unlink()
        raise


def files_under(root: Path, prefix: str, exclude=()):
    """Copy ordinary state files only; refuse symlink traversal."""
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Application state root is unavailable")
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Application state contains a symlink")
        relative = path.relative_to(root)
        if any(part in exclude for part in relative.parts) or not path.is_file():
            continue
        yield f"{prefix}/{relative.as_posix()}", stable_bytes(path), path.stat().st_mode
