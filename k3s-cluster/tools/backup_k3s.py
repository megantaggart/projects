"""Create a local K3s snapshot and back it up with its server token to NAS.

Run on a server as root, with JSON settings on stdin. Required: nas_root, node.
Optional: relative_destination, snapshot_directory, token_file, k3s_binary.
The live datastore stays local. This tool installs no services and never reboots.
It prints a payload-free outcome; detailed receipts and backups stay on NAS.
"""

import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import uuid


NETWORK_FILESYSTEMS = {"cifs", "nfs", "nfs4"}


def require_network_fd(fd):
    """Check the open directory itself, not a pathname that can fall back locally."""
    info = Path(f"/proc/self/fdinfo/{fd}").read_text()
    mount_id = next(line.split()[1] for line in info.splitlines()
                    if line.startswith("mnt_id:"))
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        if line.split()[0] == mount_id:
            if line.partition(" - ")[2].split()[0] in NETWORK_FILESYSTEMS:
                return
            break
    raise RuntimeError("NAS network filesystem unavailable")


def destination_parts(relative, node):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", node):
        raise ValueError("Invalid node name")
    path = PurePosixPath(relative)
    if (not relative or "\\" in relative or path.is_absolute()
            or any(part in {"", ".", ".."} for part in relative.split("/"))):
        raise ValueError("Destination must be a relative NAS directory")
    return (*path.parts, node)


def open_destination(nas_root, parts):
    # Trigger any existing automount before opening and validating its descriptor.
    Path(nas_root).stat()
    fd = os.open(nas_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        require_network_fd(fd)
        for part in parts:
            try:
                os.mkdir(part, mode=0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=fd)
            try:
                require_network_fd(child)
            except BaseException:
                os.close(child)
                raise
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def atomic_write(fd, name, chunks):
    require_network_fd(fd)
    temporary = "." + name + "." + uuid.uuid4().hex + ".partial"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    target = os.open(temporary, flags, 0o600, dir_fd=fd)
    digest = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(target, "wb") as output:
            for chunk in chunks:
                output.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            output.flush()
            os.fsync(output.fileno())
        # An open NAS directory remains on that filesystem even if its mount
        # disappears. Rechecking also rejects a removed mount before publication.
        require_network_fd(fd)
        os.rename(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
        return {"sha256": digest.hexdigest(), "bytes": size}
    except BaseException:
        try:
            os.unlink(temporary, dir_fd=fd)
        except OSError:
            pass
        raise


def copy_snapshot(fd, snapshot):
    source = os.open(snapshot, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(source, "rb") as input_file:
        before = os.fstat(input_file.fileno())
        if not stat.S_ISREG(before.st_mode) or not before.st_size:
            raise RuntimeError("Snapshot must be a nonempty regular file")

        def chunks():
            while chunk := input_file.read(1024 * 1024):
                yield chunk
            after = os.fstat(input_file.fileno())
            if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                    != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
                raise RuntimeError("Snapshot changed while copying")

        return atomic_write(fd, snapshot.name, chunks())


def read_token(path):
    source = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(source, "rb") as input_file:
        if not stat.S_ISREG(os.fstat(input_file.fileno()).st_mode):
            raise RuntimeError("Server token must be a regular file")
        value = input_file.read(65537)
    if not value.strip() or len(value) > 65536:
        raise RuntimeError("Invalid server token file")
    return value


def main():
    fd = None
    record = {"status": "started", "operations": [],
              "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        if os.name != "posix" or os.geteuid() != 0:
            raise RuntimeError("Run as root on the Linux K3s server")
        settings = json.load(sys.stdin)
        parts = destination_parts(settings.get("relative_destination",
            "health-monitor/review/infrastructure/k3s/backups"), settings["node"])
        run_id = (datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                  + "-" + uuid.uuid4().hex)
        fd = open_destination(settings["nas_root"], (*parts, run_id))
        # Test a flushed NAS write before creating any new local snapshot.
        atomic_write(fd, "started.json", [json.dumps(record).encode()])
        snapshot_dir = Path(settings.get("snapshot_directory",
                                       "/var/lib/rancher/k3s/server/db/snapshots"))
        token_path = Path(settings.get("token_file", "/var/lib/rancher/k3s/server/token"))
        binary = settings.get("k3s_binary", "/usr/local/bin/k3s")
        prefix = "nas-backup-" + uuid.uuid4().hex
        token_before = read_token(token_path)

        def run(arguments):
            result = subprocess.run([binary, "etcd-snapshot", *arguments],
                                    capture_output=True, timeout=300)
            record["operations"].append({"arguments": arguments,
                "code": result.returncode,
                "stdout": result.stdout.decode(errors="replace"),
                "stderr": result.stderr.decode(errors="replace")})
            if result.returncode:
                raise RuntimeError("K3s snapshot command failed")

        # Never inherit an optional cloud destination from server configuration.
        run(["save", "--etcd-s3=false", "--name", prefix,
             "--etcd-snapshot-dir", str(snapshot_dir)])
        candidates = [path for path in snapshot_dir.iterdir()
                      if path.name.startswith(prefix + "-")
                      and not path.name.endswith((".tmp", ".partial", ".metadata"))]
        if len(candidates) != 1:
            raise RuntimeError("Fresh completed snapshot could not be identified")
        if read_token(token_path) != token_before:
            raise RuntimeError("Server token changed during snapshot creation")
        snapshot = candidates[0]
        record["snapshot"] = {"name": snapshot.name, **copy_snapshot(fd, snapshot)}
        record["server_token"] = atomic_write(fd, "server-token", [token_before])
        record.update(status="backup_complete", node=settings["node"],
                      finished_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
        atomic_write(fd, "manifest.json", [json.dumps(record, indent=2).encode()])
        # Remove only this run's newly-created local snapshot after both backup
        # artifacts and the completion manifest have been flushed to NAS.
        try:
            run(["delete", "--etcd-s3=false", "--etcd-snapshot-dir",
                 str(snapshot_dir), snapshot.name])
        except (RuntimeError, subprocess.TimeoutExpired):
            record["local_snapshot_cleanup"] = "failed_retained_locally"
        else:
            record["local_snapshot_cleanup"] = "completed"
        atomic_write(fd, "receipt.json", [json.dumps(record, indent=2).encode()])
        print(json.dumps({"status": "backup_complete"}))
        return 0
    except Exception as error:
        record.update(status="backup_failed", error_type=type(error).__name__)
        if fd is not None:
            try:
                atomic_write(fd, "receipt.json", [json.dumps(record, indent=2).encode()])
            except Exception:
                pass
        print(json.dumps({"status": "backup_failed", "error_type": type(error).__name__}))
        return 1
    finally:
        if fd is not None:
            os.close(fd)


if __name__ == "__main__":
    raise SystemExit(main())
