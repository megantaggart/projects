"""Guarded ordinary-file NAS backups onto one independent USB filesystem.

Private configuration and detailed run logs stay outside the repository. This
program never formats, mounts, pairs devices or removes source files. Every
rsync path is anchored to an open, verified filesystem descriptor; an absent
mount cannot redirect a transfer into an underlying local directory.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
import fcntl
import hashlib
import hmac
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import signal
import stat
import subprocess
import time
import uuid


NETWORK = {"cifs", "smb3", "nfs", "nfs4"}
DISK_ID = re.compile(r"[a-z][a-z0-9-]{0,35}")
UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
SENTINEL = ".homelab-backup-disk.json"
STATE = ".homelab-backup-state.json"
RUNTIME = Path("/run/homelab-usb-backup")
RECEIPTS = Path("/run/homelab-status")


class Refused(ValueError):
    """A fixed error code, safe to expose without paths or source payloads."""


def relative_path(value):
    if (not isinstance(value, str) or not value or "\\" in value
            or any(c in value for c in "\r\n\x00")
            or any(p in {"", ".", ".."} for p in value.split("/"))
            or PurePosixPath(value).is_absolute()):
        raise Refused("invalid_relative_path")
    return tuple(value.split("/"))


def absolute_path(value):
    if (not isinstance(value, str) or not value.startswith("/") or value == "/"
            or "\\" in value or any(c in value for c in "\r\n\x00")
            or str(PurePosixPath(value)) != value or ".." in PurePosixPath(value).parts):
        raise Refused("invalid_absolute_path")
    return value


def validate_config(config):
    if not isinstance(config, dict) or not DISK_ID.fullmatch(config.get("disk_id", "")):
        raise Refused("invalid_disk_id")
    for name in ("source_root", "destination_root", "evidence_root"):
        absolute_path(config[name])
    if not UUID.fullmatch(config.get("expected_uuid", "")):
        raise Refused("invalid_filesystem_uuid")
    if not re.fullmatch(r"[a-f0-9]{32,128}", config.get("sentinel_token", "")):
        raise Refused("invalid_disk_sentinel")
    if ("source_paths" in config) == ("assignment_manifest" in config):
        raise Refused("one_assignment_source_required")
    if "assignment_manifest" in config:
        manifest = absolute_path(config["assignment_manifest"])
        try:
            relative = PurePosixPath(manifest).relative_to(config["evidence_root"])
        except ValueError:
            raise Refused("assignment_manifest_outside_nas_evidence") from None
        relative_path(str(relative))
        if "exclude_paths" in config:
            raise Refused("private_exclusions_belong_in_nas_manifest")
        if ("assignment_sha256" in config
                and not re.fullmatch(r"[a-f0-9]{64}", config["assignment_sha256"])):
            raise Refused("invalid_assignment_fingerprint")
    else:
        paths = config.get("source_paths")
        if not isinstance(paths, list) or not 1 <= len(paths) <= 100000:
            raise Refused("invalid_source_assignments")
        parts = [relative_path(value) for value in paths]
        ordered = sorted(parts)
        for before, after in zip(ordered, ordered[1:]):
            if after[:len(before)] == before:
                raise Refused("overlapping_source_assignments")
        for value in config.get("exclude_paths", []):
            excluded = relative_path(value)
            if any(path[:len(excluded)] == excluded for path in parts):
                raise Refused("whole_assignment_excluded")
    for key in ("source_identity", "evidence_identity"):
        if key not in config:
            continue
        identity = config[key]
        if (not isinstance(identity, dict) or set(identity) != {"fstype", "source", "root"}
                or identity["fstype"] not in NETWORK
                or any(not isinstance(value, str) or not value or len(value) > 4096
                       or any(c in value for c in "@\r\n\x00") for value in identity.values())
                or not identity["root"].startswith("/")
                or str(PurePosixPath(identity["root"])) != identity["root"]
                or ".." in PurePosixPath(identity["root"]).parts):
            raise Refused("invalid_nas_filesystem_identity")
    for key, default, minimum, maximum in (
            ("minimum_free_bytes", 0, 0, 10**15),
            ("max_run_seconds", 7 * 86400, 60, 14 * 86400),
            ("max_success_age_seconds", 12 * 3600, 3600, 7 * 86400),
            ("bwlimit_kib", 0, 0, 10**7)):
        value = config.get(key, default)
        if type(value) is not int or not minimum <= value <= maximum:
            raise Refused("invalid_resource_limit")
    if any(type(config.get(k, 1000)) is not int or not 1 <= config.get(k, 1000) <= 65535
           for k in ("owner_uid", "owner_gid")):
        raise Refused("invalid_backup_owner")
    return config


def _unescape(value):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), value)


def parse_mountinfo(body):
    result = []
    for line in body.splitlines():
        before, separator, after = line.partition(" - ")
        a, b = before.split(), after.split()
        if separator and len(a) >= 6 and len(b) >= 3:
            result.append({"id": a[0], "device": a[2], "root": _unescape(a[3]),
                           "target": _unescape(a[4]), "options": set(a[5].split(",")),
                           "fstype": b[0], "source": _unescape(b[1])})
    return result


def mount_entry(fd):
    identity = next(line.split()[1] for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines()
                    if line.startswith("mnt_id:"))
    entries = parse_mountinfo(Path("/proc/self/mountinfo").read_text())
    matches = [entry for entry in entries if entry["id"] == identity]
    if len(matches) != 1:
        raise Refused("filesystem_detached")
    return matches[0]


def open_absolute(path):
    absolute_path(path)
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in PurePosixPath(path).parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def reject_nested_mounts(path):
    base = PurePosixPath(path)
    for entry in parse_mountinfo(Path("/proc/self/mountinfo").read_text()):
        target = PurePosixPath(entry["target"])
        if target != base and target.is_relative_to(base):
            raise Refused("nested_filesystem_not_assigned")


def verify_network(fd, *, readonly, identity=None):
    entry = mount_entry(fd)
    actual_readonly = bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY)
    if entry["fstype"] not in NETWORK or actual_readonly != readonly:
        raise Refused("nas_mount_unavailable_or_wrong_mode")
    if identity is not None and any(entry.get(key) != value for key, value in identity.items()):
        raise Refused("wrong_nas_filesystem_identity")
    return entry


def read_json_at(fd, name):
    source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(source, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
            raise Refused("invalid_backup_metadata")
        raw = stream.read(65537)
        if len(raw) > 65536:
            raise Refused("invalid_backup_metadata")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise Refused("invalid_backup_metadata")
        return value


def verify_destination(fd, config, *, check_uuid=True):
    entry = mount_entry(fd)
    details = os.fstat(fd)
    if (entry["fstype"] != "ext4" or entry["target"] != config["destination_root"]
            or entry["root"] != "/" or "rw" not in entry["options"]
            or not {"nosuid", "nodev", "noexec"} <= entry["options"]
            or os.fstatvfs(fd).f_flag & os.ST_RDONLY):
        raise Refused("usb_mount_unavailable_or_unsafe")
    major_minor = f"{os.major(details.st_dev)}:{os.minor(details.st_dev)}"
    if entry["device"] != major_minor:
        raise Refused("usb_device_identity_changed")
    if check_uuid:
        device = Path("/sys/dev/block") / major_minor
        location = device.resolve(strict=True)
        if not any((parent / "idVendor").is_file() and (parent / "idProduct").is_file()
                   for parent in (location, *location.parents)):
            raise Refused("destination_not_a_usb_device")
        result = subprocess.run(["blkid", "-s", "UUID", "-o", "value", "/dev/block/" + major_minor],
                                capture_output=True, text=True, timeout=10)
        if result.returncode or result.stdout.strip().lower() != config["expected_uuid"]:
            raise Refused("wrong_usb_filesystem_uuid")
    marker = read_json_at(fd, SENTINEL)
    if marker != {"schema": 1, "disk_id": config["disk_id"], "uuid": config["expected_uuid"],
                  "token": config["sentinel_token"]}:
        raise Refused("wrong_usb_disk_sentinel")
    return entry


def write_json_at(fd, name, value, guard):
    guard(fd)
    temporary = "." + uuid.uuid4().hex + ".pending"
    target = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(target, "wb") as stream:
            stream.write(json.dumps(value, separators=(",", ":")).encode() + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        guard(fd)
        os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=fd)
        except FileNotFoundError:
            pass


def open_child(directory, name, *, create=False, owner=(1000, 1000)):
    if name in {"", ".", ".."} or "/" in name or "\\" in name:
        raise Refused("invalid_directory_component")
    if create:
        try:
            os.mkdir(name, mode=0o700, dir_fd=directory)
            made = True
        except FileExistsError:
            made = False
    else:
        made = False
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
    if made:
        os.fchown(fd, *owner)
        os.fchmod(fd, 0o700)
        os.fsync(directory)
    return fd


def resolve_assignments(config, evidence):
    """Read private filenames only from the pinned NAS assignment manifest."""
    if "assignment_manifest" not in config:
        return config
    verify_network(evidence, readonly=False, identity=config.get("evidence_identity"))
    relative = PurePosixPath(config["assignment_manifest"]).relative_to(config["evidence_root"])
    parts = relative_path(str(relative))
    parent = os.dup(evidence)
    try:
        for part in parts[:-1]:
            child = open_child(parent, part)
            os.close(parent); parent = child
            verify_network(parent, readonly=False, identity=config.get("evidence_identity"))
        descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(descriptor, "rb") as stream:
            verify_network(stream.fileno(), readonly=False, identity=config.get("evidence_identity"))
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 16 * 1024 * 1024:
                raise Refused("invalid_assignment_manifest")
            raw = stream.read(16 * 1024 * 1024 + 1)
            if len(raw) > 16 * 1024 * 1024:
                raise Refused("invalid_assignment_manifest")
        if ("assignment_sha256" in config and not hmac.compare_digest(
                hashlib.sha256(raw).hexdigest(), config["assignment_sha256"])):
            raise Refused("assignment_manifest_changed")
        document = json.loads(raw)
        if (not isinstance(document, dict) or not {"disk_id", "source_paths"} <= set(document)
                or set(document) - {"disk_id", "source_paths", "exclude_paths"}
                or document["disk_id"] != config["disk_id"]):
            raise Refused("assignment_manifest_wrong_disk_or_schema")
        resolved = {key: value for key, value in config.items()
                    if key not in {"assignment_manifest", "assignment_sha256"}}
        resolved.update(source_paths=document["source_paths"], exclude_paths=document.get("exclude_paths", []))
        return validate_config(resolved)
    finally:
        os.close(parent)


@contextmanager
def checked_drive(config, *, create=False):
    config = validate_config(config)
    source = destination = current = history = None
    try:
        source = open_absolute(config["source_root"])
        verify_network(source, readonly=True, identity=config.get("source_identity"))
        reject_nested_mounts(config["source_root"])
        destination = open_absolute(config["destination_root"])
        verify_destination(destination, config)
        reject_nested_mounts(config["destination_root"])
        if create:
            owner = config.get("owner_uid", 1000), config.get("owner_gid", 1000)
            current = open_child(destination, "Current", create=True, owner=owner)
            history = open_child(destination, "History", create=True, owner=owner)
        yield {"source": source, "destination": destination, "current": current, "history": history}
    finally:
        for fd in (history, current, destination, source):
            if fd is not None:
                os.close(fd)


def free_space_ok(fd, config):
    usage = os.fstatvfs(fd)
    reserve = max(config.get("minimum_free_bytes", 0), usage.f_blocks * usage.f_frsize // 10)
    return usage.f_bavail * usage.f_frsize > reserve


def exclusion_bytes(exclusions):
    patterns = []
    for excluded in exclusions:
        literal = re.sub(r"([\\*?\[])", r"\\\1", excluded)
        patterns.extend(["/" + literal, "/" + literal + "/***"])
    return b"\0".join(os.fsencode(value) for value in patterns) + (b"\0" if patterns else b"")


def rsync_arguments(source_fd, destination_fd, history_fd, *, source_name=None, filter_fd=None, filter_name=None, bwlimit=0):
    args = ["rsync", "--archive", "--safe-links", "--one-file-system", "--fsync", "--backup",
            "--backup-dir=/proc/self/fd/" + str(history_fd), "--partial-dir=.rsync-partial",
            "--no-devices", "--no-specials"]
    if bwlimit:
        args.append("--bwlimit=" + str(bwlimit))
    if filter_fd is not None:
        if not isinstance(filter_name, str) or not re.fullmatch(r"[a-z0-9-]+\.rules", filter_name):
            raise Refused("invalid_filter_object")
        args.extend(["--from0", "--exclude-from=/proc/self/fd/" + str(filter_fd) + "/" + filter_name])
    if source_name is not None:
        if "/" in source_name or source_name in {"", ".", ".."}:
            raise Refused("invalid_source_filename")
        args.extend(["--from0", "--files-from=-"])
    args.extend(["--", f"/proc/self/fd/{source_fd}/", f"/proc/self/fd/{destination_fd}/"])
    return args


def assignment_exclusions(config, path):
    base = relative_path(path)
    return ["/".join(parts[len(base):]) for name in config.get("exclude_paths", [])
            if (parts := relative_path(name))[:len(base)] == base and len(parts) > len(base)]


@contextmanager
def assignment(drive, config, path, run_history):
    parts = relative_path(path)
    source = os.dup(drive["source"])
    target = os.dup(drive["current"])
    history = os.dup(run_history)
    leaf = None
    try:
        for part in parts[:-1]:
            child = open_child(source, part)
            os.close(source); source = child
            child = open_child(target, part, create=True)
            os.close(target); target = child
            child = open_child(history, part, create=True)
            os.close(history); history = child
        leaf = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=source)
        info = os.fstat(leaf)
        verify_network(leaf, readonly=True, identity=config.get("source_identity"))
        if stat.S_ISDIR(info.st_mode):
            os.close(source); source = leaf; leaf = None
            child = open_child(target, parts[-1], create=True)
            os.close(target); target = child
            child = open_child(history, parts[-1], create=True)
            os.close(history); history = child
            yield source, target, history, None
        elif stat.S_ISREG(info.st_mode):
            yield source, target, history, parts[-1]
        else:
            raise Refused("unsupported_source_entry")
    finally:
        for fd in (leaf, history, target, source):
            if fd is not None:
                os.close(fd)


def state_document(fd):
    try:
        value = read_json_at(fd, STATE)
    except FileNotFoundError:
        return {"last_success_at": 0, "completed_once": False}
    if (type(value.get("completed_once")) is not bool
            or type(value.get("last_success_at")) not in {int, float}
            or not math.isfinite(value["last_success_at"]) or value["last_success_at"] < 0):
        raise Refused("invalid_backup_checkpoint")
    return value


def runner_identity(pid=None):
    pid = os.getpid() if pid is None else pid
    if type(pid) is not int or pid <= 0:
        raise Refused("invalid_runner_identity")
    value = Path(f"/proc/{pid}/stat").read_text()
    fields = value[value.rfind(")") + 2:].split()
    return {"pid": pid, "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            "start_ticks": fields[19]}


def runner_alive(state):
    try:
        expected = state["runner"]
        return isinstance(expected, dict) and runner_identity(expected["pid"]) == expected
    except (OSError, ValueError, KeyError, IndexError):
        return False


def operational_receipt(state, config, *, mounted=True, now=None, runner_is_alive=None):
    now = time.time() if now is None else now
    completed = state.get("completed_once") is True
    success = state.get("last_success_at", 0)
    fresh = (type(success) in {int, float} and math.isfinite(success) and success > 0
             and 0 <= now - success <= config.get("max_success_age_seconds", 43200))
    if runner_is_alive is None:
        runner_is_alive = runner_alive(state) if state.get("running") is True else False
    running = state.get("running") is True and runner_is_alive and 0 <= now - state.get("heartbeat_at", 0) <= 90
    interrupted = state.get("running") is True and not running
    healthy = mounted and completed and fresh and not interrupted and state.get("last_attempt_failed") is not True
    return {"timestamp": now, "healthy": healthy, "mounted": mounted, "running": running,
            "initializing": running and not completed, "completed_once": completed,
            "last_success_at": success if type(success) in {int, float} else 0}


def publish_receipt(config, state, *, mounted=True):
    RECEIPTS.mkdir(mode=0o755, exist_ok=True)
    fd = os.open(RECEIPTS, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
            raise Refused("unsafe_operational_receipt_directory")
        write_json_at(fd, "usb_backup_" + config["disk_id"].replace("-", "_") + ".json",
                      operational_receipt(state, config, mounted=mounted), lambda _: None)
        os.chmod("usb_backup_" + config["disk_id"].replace("-", "_") + ".json", 0o644, dir_fd=fd)
    finally:
        os.close(fd)


def _stop(process):
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=10)


def execute_backup(config):
    RUNTIME.mkdir(mode=0o700, exist_ok=True)
    runtime = os.open(RUNTIME, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    lock = None
    try:
        details = os.fstat(runtime)
        if details.st_uid != 0 or stat.S_IMODE(details.st_mode) & 0o077:
            raise Refused("unsafe_backup_lock_directory")
        lock = os.open(config["disk_id"] + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=runtime)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"started": False, "already_running": True}
        with checked_drive(config, create=True) as drive:
            guard = lambda fd: verify_destination(fd, config, check_uuid=False)
            state = state_document(drive["destination"])
            now = time.time()
            state.update(running=True, heartbeat_at=now, started_at=now, runner=runner_identity())
            write_json_at(drive["destination"], STATE, state, guard)
            publish_receipt(config, state)
            evidence = open_absolute(config["evidence_root"])
            log = run_history = None
            run_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + uuid.uuid4().hex[:12]
            try:
                verify_network(evidence, readonly=False, identity=config.get("evidence_identity"))
                config = resolve_assignments(config, evidence)
                log = os.open(config["disk_id"] + "-" + run_id + ".log",
                              os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=evidence)
                run_history = open_child(drive["history"], run_id, create=True)
                for path in config["source_paths"]:
                    with assignment(drive, config, path, run_history) as (source, target, history, name):
                        if not free_space_ok(drive["destination"], config):
                            raise Refused("backup_reserve_space_reached")
                        filters = assignment_exclusions(config, path)
                        filter_name = None
                        if filters:
                            verify_network(evidence, readonly=False, identity=config.get("evidence_identity"))
                            filter_name = uuid.uuid4().hex + ".rules"
                            filter_fd = os.open(filter_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                                0o600, dir_fd=evidence)
                            payload = exclusion_bytes(filters)
                            with os.fdopen(filter_fd, "wb") as output:
                                output.write(payload)
                                output.flush()
                                os.fsync(output.fileno())
                        command = rsync_arguments(source, target, history, source_name=name,
                                                  filter_fd=evidence if filter_name else None,
                                                  filter_name=filter_name, bwlimit=config.get("bwlimit_kib", 0))
                        # The copier retains the same flock description. Even
                        # a killed supervisor cannot permit a second writer
                        # while its old rsync is still touching this disk.
                        inherited = (source, target, history, lock) + ((evidence,) if filter_name else ())
                        process = None
                        try:
                            process = subprocess.Popen(command, stdin=subprocess.PIPE if name is not None else subprocess.DEVNULL,
                                                       stdout=log, stderr=subprocess.STDOUT,
                                                       pass_fds=inherited, start_new_session=True)
                            if name is not None:
                                try:
                                    process.stdin.write(os.fsencode(name) + b"\0")
                                finally:
                                    process.stdin.close()
                            while process.poll() is None:
                                verify_network(drive["source"], readonly=True, identity=config.get("source_identity"))
                                verify_network(evidence, readonly=False, identity=config.get("evidence_identity"))
                                guard(drive["destination"])
                                if not free_space_ok(drive["destination"], config):
                                    raise Refused("backup_reserve_space_reached")
                                if time.time() - now > config.get("max_run_seconds", 7 * 86400):
                                    raise Refused("backup_runtime_exceeded")
                                state["heartbeat_at"] = time.time()
                                write_json_at(drive["destination"], STATE, state, guard)
                                publish_receipt(config, state)
                                time.sleep(5)
                            if process.returncode != 0:
                                raise Refused("file_copy_failed")
                        finally:
                            if process is not None:
                                _stop(process)
                            if filter_name:
                                try:
                                    verify_network(evidence, readonly=False, identity=config.get("evidence_identity"))
                                    os.unlink(filter_name, dir_fd=evidence)
                                except (OSError, Refused):
                                    pass  # A detached NAS must never cause a local cleanup fallback.
                verify_network(drive["source"], readonly=True, identity=config.get("source_identity"))
                guard(drive["destination"])
                if ctypes.CDLL(None, use_errno=True).syncfs(drive["destination"]) != 0:
                    raise Refused("backup_flush_failed")
                state.update(running=False, completed_once=True, last_success_at=time.time(),
                             heartbeat_at=time.time(), last_attempt_failed=False)
                write_json_at(drive["destination"], STATE, state, guard)
                write_json_at(evidence, config["disk_id"] + "-latest.json", state,
                              lambda fd: verify_network(fd, readonly=False, identity=config.get("evidence_identity")))
                publish_receipt(config, state)
                return {"completed": True, "source_assignments": len(config["source_paths"])}
            except BaseException:
                state.update(running=False, heartbeat_at=time.time(), last_attempt_failed=True)
                try:
                    write_json_at(drive["destination"], STATE, state, guard)
                finally:
                    publish_receipt(config, state)
                raise
            finally:
                for fd in (run_history, log, evidence):
                    if fd is not None:
                        os.close(fd)
    finally:
        for fd in (lock, runtime):
            if fd is not None:
                os.close(fd)


def load_config(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        details = os.fstat(stream.fileno())
        if (details.st_uid != 0 or not stat.S_ISREG(details.st_mode)
                or stat.S_IMODE(details.st_mode) & 0o077 or details.st_size > 16 * 1024 * 1024):
            raise Refused("backup_config_not_root_private")
        raw = stream.read(16 * 1024 * 1024 + 1)
        if len(raw) > 16 * 1024 * 1024:
            raise Refused("backup_config_too_large")
        return validate_config(json.loads(raw))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--status", action="store_true")
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("Root is required")
    config = None
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(4, 0, 0, 0, 0) != 0 or libc.prctl(3, 0, 0, 0, 0) != 0:
            raise Refused("process_protection_failed")
        relative = next(line.split(":", 2)[2] for line in Path("/proc/self/cgroup").read_text().splitlines()
                        if line.startswith("0::"))
        group = Path("/sys/fs/cgroup") / relative.lstrip("/")
        if ((group / "memory.swap.max").read_text().strip() != "0"
                or (group / "memory.swap.current").read_text().strip() != "0"):
            raise Refused("process_swap_not_disabled")
        if Path("/proc/sys/kernel/core_pattern").read_text().strip() != "|/bin/false":
            raise Refused("child_core_output_not_disabled")
        config = load_config(args.config)
        if args.check or args.status:
            with checked_drive(config) as drive:
                state = state_document(drive["destination"])
                if args.status:
                    publish_receipt(config, state)
            print(json.dumps({"mounts_verified": True, "copy_not_started": True}))
        else:
            print(json.dumps(execute_backup(config)))
    except BaseException as error:
        if config is not None:
            try:
                publish_receipt(config, {}, mounted=False)
            except BaseException:
                pass
        print(json.dumps({"accepted": False, "error_code": str(error) if isinstance(error, Refused) else "backup_operation_failed"}))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
