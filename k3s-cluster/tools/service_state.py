"""Pinned-NAS state archives and verified local restores for non-health apps.

Reuse the cluster backup's open-directory mount guard. A lost NAS mount cannot
redirect an already-open directory onto local storage. This module performs no
credential lookup, API login, service start/stop or automatic ownership transfer.
"""

from __future__ import annotations

import hashlib
import datetime
import json
import os
from pathlib import Path, PurePosixPath
import stat
import re
import subprocess
import tarfile

from backup_k3s import atomic_write, open_destination, require_network_fd
from service_migration_backup import write_archive


MAX_STATE_MEMBER_BYTES = 512 * 1024 * 1024
MAX_STATE_TOTAL_BYTES = 1024 * 1024 * 1024


def bounded_entries(entries):
    """Reject snapshots that the matching restore budget cannot consume."""
    total = 0
    for name, data, mode in entries:
        size = len(data)
        total += size
        if size > MAX_STATE_MEMBER_BYTES or total > MAX_STATE_TOTAL_BYTES:
            raise ValueError("Application state exceeds the shared backup/restore budget")
        yield name, data, mode


def safe_name(name):
    if not isinstance(name, str) or not name or name in (".", "..") or any(c in name for c in ("/", "\\", "\x00")):
        raise ValueError("State object must be one relative filename")
    return name


class NASStore:
    def __init__(self, nas_root, relative_directory):
        relative = PurePosixPath(relative_directory)
        if relative.is_absolute() or any(part in ("", ".", "..") for part in relative_directory.split("/")) or "\\" in relative_directory:
            raise ValueError("State destination must stay inside the NAS root")
        self.nas_root = Path(nas_root)
        self.parts = relative.parts
        self.fd = None

    def __enter__(self):
        self.fd = open_destination(self.nas_root, self.parts)
        return self

    def __exit__(self, *_):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def path(self, name):
        safe_name(name)
        require_network_fd(self.fd)
        return Path(f"/proc/self/fd/{self.fd}") / name

    def guard(self, path):
        path = Path(path)
        if path.parent != Path(f"/proc/self/fd/{self.fd}"):
            raise ValueError("State path escapes the open NAS directory")
        safe_name(path.name)
        require_network_fd(self.fd)
        return path

    def read_bytes(self, name, max_bytes=1024 * 1024 * 1024):
        safe_name(name)
        require_network_fd(self.fd)
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.fd)
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
                raise ValueError("State object is unavailable or oversized")
            return source.read(max_bytes + 1)

    def read_json(self, name):
        return json.loads(self.read_bytes(name, max_bytes=16 * 1024 * 1024))

    def write_json(self, name, document):
        safe_name(name)
        return atomic_write(self.fd, name, [json.dumps(document, indent=2).encode() + b"\n"])

    def archive(self, name, entries):
        # write_archive removes its pending artifact if this checked generator
        # fails; no archive rename or caller manifest/latest publication occurs.
        result = write_archive(self.path(name), bounded_entries(entries), self.guard)
        result["archive"] = name
        return result


def prune_archives(store, service, *, keep_recent=48, keep_days=14, now=None):
    """Bound only validated service-owned pairs, preserving every owner/baseline.

    Unknown, incomplete, corrupt or symlinked state objects stop all deletion.
    The complete deletion plan is persisted on the same pinned NAS before work.
    The caller must serialize this with snapshot/pointer/pin/owner writes. The
    fingerprint recheck detects concurrent changes but is not an atomic lock.
    Use one supervised backup job; stop its timer and wait for the job before
    manual handover or migration-baseline changes.
    """
    if not re.fullmatch(r"[a-z0-9-]+", service) or keep_recent < 1 or keep_days < 1:
        raise ValueError("Explicit service and positive retention limits required")
    require_network_fd(store.fd)
    names = set(os.listdir(store.fd))
    def relevant(name):
        return name.startswith("state-") or name.startswith("latest-") or name == "retention-protected.json"
    observed_names = {name for name in names if relevant(name)}
    pattern = r"state-[A-Za-z0-9-]+\.(?:json|tar\.gz)"
    state_names = {name for name in names if name.startswith("state-")}
    if any(not re.fullmatch(pattern, name) for name in state_names):
        raise RuntimeError("Unknown state object prevents retention")
    records = {}
    fingerprints = {}

    def regular(name):
        safe_name(name)
        info = os.stat(name, dir_fd=store.fd, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError("Nonregular state object prevents retention")
        return (info.st_ino, info.st_size, info.st_mtime_ns)

    for name in sorted(state_names):
        fingerprints[name] = regular(name)
        if not name.endswith(".json"):
            continue
        record = store.read_json(name)
        archive = name[:-5] + ".tar.gz"
        generation = record.get("generation", record.get("owner_generation", ""))
        if (record.get("service") != service or record.get("archive") != archive or archive not in state_names
                or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", generation)
                or not re.fullmatch(r"[a-f0-9]{64}", record.get("archive_sha256", ""))):
            raise RuntimeError("Foreign or incomplete state pair prevents retention")
        finished = datetime.datetime.fromisoformat(record.get("finished_at", record.get("created_at", "")))
        if finished.tzinfo is None:
            raise RuntimeError("State timestamp must have a timezone")
        records[name] = {"archive": archive, "generation": generation,
                         "finished": finished.astimezone(datetime.timezone.utc),
                         "archive_sha256": record["archive_sha256"]}
    if len(records) * 2 != len(state_names):
        raise RuntimeError("Unpaired state archive prevents retention")
    ordered = sorted(records, key=lambda name: (records[name]["finished"], name), reverse=True)
    keep = set(ordered[:keep_recent])
    cutoff = (now or datetime.datetime.now(datetime.timezone.utc)).date() - datetime.timedelta(days=keep_days - 1)
    seen_days, seen_generations = set(), set()
    for name in ordered:
        record = records[name]
        day = record["finished"].date()
        if record["generation"] not in seen_generations:
            keep.add(name); seen_generations.add(record["generation"])
        if day >= cutoff and day not in seen_days:
            keep.add(name); seen_days.add(day)
    for name in names:
        if name.startswith("latest-") and name.endswith(".json"):
            fingerprints[name] = regular(name)
            pointer = store.read_json(name)
            selected = pointer.get("manifest")
            if selected is None and isinstance(pointer.get("archive"), str):
                selected = pointer["archive"][:-7] + ".json" if pointer["archive"].endswith(".tar.gz") else None
            if selected not in records:
                raise RuntimeError("Latest pointer has no validated state pair")
            keep.add(selected)
    if "retention-protected.json" in names:
        fingerprints["retention-protected.json"] = regular("retention-protected.json")
        protected = store.read_json("retention-protected.json")
        if protected.get("service") != service or not isinstance(protected.get("manifests"), list):
            raise RuntimeError("Invalid migration baseline protection")
        for name in protected["manifests"]:
            if name not in records:
                raise RuntimeError("Migration baseline has no validated state pair")
            keep.add(name)
    remove = [name for name in ordered if name not in keep]
    # A corrupt retained/latest backup must not justify deleting older recovery
    # points. Verify all archive pairs before removing any pair.
    for name in ordered:
        archive = records[name]["archive"]
        descriptor = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=store.fd)
        with os.fdopen(descriptor, "rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != records[name]["archive_sha256"]:
                raise RuntimeError("Corrupt archive prevents retention")
    total = sum(fingerprints[record["archive"]][1] for record in records.values())
    deleted = sum(fingerprints[records[name]["archive"]][1] for name in remove)
    plan = {"service": service, "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "keep_recent": keep_recent, "keep_days": keep_days, "kept": sorted(keep),
            "remove": [{"manifest": name, **{k: v for k, v in records[name].items() if k != "finished"}} for name in remove],
            "compressed_bytes_before": total, "compressed_bytes_removed": deleted}
    store.write_json("retention-before.json", plan)
    # Recheck the entire set before the first deletion (no partial pruning if changed).
    if ({name for name in os.listdir(store.fd) if relevant(name)} != observed_names
            or any(regular(name) != fingerprint for name, fingerprint in fingerprints.items())):
        raise RuntimeError("State pair changed during retention validation")
    for name in remove:
        for member in (records[name]["archive"], name):
            require_network_fd(store.fd)
            os.unlink(member, dir_fd=store.fd)
    os.fsync(store.fd)
    result = {"healthy": True, "service": service, "kept_pairs": len(keep), "removed_pairs": len(remove),
              "compressed_bytes_before": total, "compressed_bytes_after": total - deleted}
    store.write_json("retention-latest.json", result)
    return result


def require_local_directory(path):
    """Require existing local block-backed storage for a live app database."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts or path.resolve(strict=True) != path or not path.is_dir():
        raise ValueError("Local state directory must be existing, absolute and nonsymlink")
    filesystem = subprocess.check_output(["findmnt", "-n", "-o", "FSTYPE", "-T", str(path)], text=True).strip()
    if filesystem not in {"ext4", "xfs", "btrfs"}:
        raise RuntimeError("Application database must use supported local storage")
    return path


def restore_archive(store, archive_name, target, manifest, *, uid=1000, gid=1000, allowed_prefixes=("config", "metadata")):
    """Restore verified ordinary files into a new local directory, never overwrite.

    The controller must prove the former instance stopped before starting the
    restored server. A successful restore alone is not writer fencing.
    """
    target = Path(target)
    parent = require_local_directory(target.parent)
    if target.parent != parent or target.exists() or target.is_symlink() or target.name in ("", ".", ".."):
        raise ValueError("Restore requires a new directory under verified local storage")
    archive_path = store.path(archive_name)
    expected = {item["name"]: item for item in manifest["files"]}
    if len(expected) != len(manifest["files"]):
        raise ValueError("Duplicate archive member names")
    verified = []
    descriptor = os.open(archive_path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != manifest["archive_sha256"]:
            raise RuntimeError("NAS archive checksum mismatch")
        source.seek(0)
        with tarfile.open(fileobj=source, mode="r:gz") as archive:
            members = archive.getmembers()
            if len(members) != len(expected):
                raise RuntimeError("NAS archive member count mismatch")
            total = 0
            for member in members:
                relative = PurePosixPath(member.name)
                total += member.size
                if (not member.isfile() or relative.is_absolute() or ".." in relative.parts or "\\" in member.name
                        or len(relative.parts) < 2 or relative.parts[0] not in allowed_prefixes
                        or member.name not in expected or member.size > MAX_STATE_MEMBER_BYTES or total > MAX_STATE_TOTAL_BYTES):
                    raise ValueError("Unsupported application-state archive member")
                payload = archive.extractfile(member).read()
                if len(payload) != expected[member.name]["bytes"] or hashlib.sha256(payload).hexdigest() != expected[member.name]["sha256"]:
                    raise RuntimeError("NAS archive member checksum mismatch")
                verified.append((relative, payload, member.mode))
    # All checks complete before creating any restored state directory.
    target.mkdir(mode=0o700)
    os.chown(target, uid, gid)
    for relative, payload, mode in verified:
        destination = target.joinpath(*relative.parts)
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with destination.open("xb") as output:
            os.fchmod(output.fileno(), mode & 0o777)
            os.fchown(output.fileno(), uid, gid)
            output.write(payload); output.flush(); os.fsync(output.fileno())
    for directory in target.rglob("*"):
        if directory.is_dir():
            os.chown(directory, uid, gid)
    return {"restored_files": len(verified), "archive_sha256": manifest["archive_sha256"], "target": str(target)}
