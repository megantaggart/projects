"""Prepare explicitly authorised USB backup disks; private JSON on stdin.

Run through private_admin_input/ssh_admin only. The caller must archive a successful
probe on pinned NAS storage before supplying that exact probe to format. No disk
names alone identify a target. This program never reads credentials or file data.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import uuid


HOSTS = {"k3s-cp-01", "k3s-worker-01"}


def run(arguments, timeout=45):
    value = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout)
    if value.returncode:
        raise RuntimeError("USB preparation command failed: " + arguments[0])
    return value.stdout


def descendants(node):
    yield node
    for child in node.get("children", []):
        yield from descendants(child)


def identify(rows, expected):
    serial, size = expected.get("serial"), expected.get("size")
    if not isinstance(serial, str) or not serial.strip() or type(size) is not int:
        raise ValueError("Exact inspected serial and byte capacity required")
    matches = [row for row in rows if row.get("type") == "disk" and row.get("tran") == "usb"
               and row.get("serial") == serial and row.get("size") == size]
    if len(matches) != 1:
        raise ValueError("USB disk identity is missing or ambiguous")
    disk = matches[0]
    if disk.get("model") != expected.get("model") or disk.get("ro"):
        raise ValueError("USB disk model or write state differs from inspected state")
    for item in descendants(disk):
        if any(item.get("mountpoints") or []) or item.get("type") not in {"disk", "part"}:
            raise ValueError("Mounted or layered storage must not be formatted")
        if item.get("fstype") in {"swap", "LVM2_member", "linux_raid_member", "crypto_LUKS"}:
            raise ValueError("Active storage signatures must not be formatted")
    return disk


def live_disk(expected):
    rows = json.loads(run(["lsblk", "--bytes", "--json", "--output",
        "NAME,KNAME,PATH,SIZE,TYPE,TRAN,FSTYPE,UUID,MOUNTPOINTS,MODEL,SERIAL,RO"]))["blockdevices"]
    disk = identify(rows, expected)
    for node in descendants(disk):
        path = Path(node["path"])
        if not stat.S_ISBLK(path.stat().st_mode):
            raise ValueError("Expected a real block device")
        holders = Path("/sys/class/block") / node["kname"] / "holders"
        if any(holders.iterdir()):
            raise ValueError("USB disk has active storage holders")
    swaps = [line.split()[0] for line in Path("/proc/swaps").read_text().splitlines()[1:] if line.strip()]
    names = {str(Path(node["path"]).resolve()) for node in descendants(disk)}
    if any(str(Path(name).resolve()) in names for name in swaps):
        raise ValueError("USB disk is in use for swap")
    ancestry = (Path("/sys/class/block") / disk["kname"] / "device").resolve()
    if not any((parent / "idVendor").is_file() for parent in (ancestry, *ancestry.parents)):
        raise ValueError("Actual USB ancestry is not verified")
    return disk


def fingerprint(disk):
    relevant = {key: disk.get(key) for key in ("serial", "size", "model")}
    relevant["partitions"] = [{key: item.get(key) for key in ("size", "type", "fstype", "uuid")}
                              for item in descendants(disk) if item is not disk]
    return hashlib.sha256(json.dumps(relevant, sort_keys=True).encode()).hexdigest()


def probe(expected):
    disk = live_disk(expected)
    table = run(["sfdisk", "--dump", disk["path"]])
    signatures = json.loads(run(["wipefs", "--json", "--no-act", disk["path"]]))
    return {"disk": disk, "fingerprint": fingerprint(disk), "partition_table": table,
            "signatures": signatures, "authorised_host": socket.gethostname().split(".")[0]}


def format_disk(expected, archived_probe, disk_id):
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", disk_id):
        raise ValueError("Invalid backup disk identifier")
    disk = live_disk(expected)
    if (archived_probe.get("authorised_host") != socket.gethostname().split(".")[0]
            or archived_probe.get("fingerprint") != fingerprint(disk)
            or not archived_probe.get("partition_table")):
        raise ValueError("Exact NAS-archived pre-format probe required")
    original_path = disk["path"]
    original_device = os.stat(original_path).st_rdev

    def bound_disk():
        current = live_disk(expected)
        if current["path"] != original_path or os.stat(current["path"]).st_rdev != original_device:
            raise ValueError("USB disk was disconnected or re-enumerated")
        return current

    def bound_partition():
        current = bound_disk()
        partitions = current.get("children", [])
        if len(partitions) != 1 or partitions[0]["type"] != "part":
            raise ValueError("Exactly one new USB partition required")
        partition = partitions[0]
        parent = run(["lsblk", "-n", "-o", "PKNAME", partition["path"]]).strip()
        if parent != current["kname"] or partition["size"] < expected["size"] * .98:
            raise ValueError("New partition parent or size mismatch")
        return current, partition

    run(["wipefs", "--all", bound_disk()["path"]])
    table = "label: gpt\nstart=1MiB, type=L, name=" + disk_id + "\n"
    result = subprocess.run(["sfdisk", "--wipe", "always", bound_disk()["path"]], input=table,
                            capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise RuntimeError("New GPT publication failed")
    run(["blockdev", "--rereadpt", disk["path"]])
    run(["udevadm", "settle", "--timeout=30"])
    current, partition = bound_partition()
    run(["wipefs", "--all", partition["path"]])
    current, partition = bound_partition()
    run(["mkfs.ext4", "-m", "0", "-L", disk_id[:16], partition["path"]], timeout=240)
    run(["udevadm", "settle", "--timeout=30"])
    filesystem_uuid = run(["blkid", "-s", "UUID", "-o", "value", partition["path"]]).strip()
    if not re.fullmatch(r"[a-f0-9-]{36}", filesystem_uuid):
        raise ValueError("Formatted filesystem UUID not verified")
    target = Path("/mnt/usb-backup") / disk_id
    target.parent.mkdir(mode=0o755, exist_ok=True)
    if target.exists() and (target.is_symlink() or not target.is_dir() or any(target.iterdir())):
        raise ValueError("Mount point must be empty and nonsymlink")
    target.mkdir(mode=0o700, exist_ok=True)
    run(["mount", "-t", "ext4", "-o", "rw,nosuid,nodev,noexec", "UUID=" + filesystem_uuid, str(target)])
    device = os.stat(target).st_dev
    if device != os.stat(partition["path"]).st_rdev:
        raise ValueError("Mounted filesystem device differs from formatted partition")
    token = uuid.uuid4().hex
    sentinel = target / ".homelab-backup-disk.json"
    descriptor = os.open(sentinel, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump({"schema": 1, "disk_id": disk_id, "uuid": filesystem_uuid, "token": token}, stream)
        stream.flush(); os.fsync(stream.fileno())
    os.chown(target, 1000, 1000); os.chmod(target, 0o700)
    for name in ("Current", "History"):
        directory = target / name
        directory.mkdir(mode=0o700)
        os.chown(directory, 1000, 1000)
    descriptor = os.open(target, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(descriptor)
    finally: os.close(descriptor)
    line = "UUID=" + filesystem_uuid + " " + str(target) + " ext4 defaults,nofail,x-systemd.device-timeout=15s,nosuid,nodev,noexec 0 2\n"
    fstab = Path("/etc/fstab")
    old = fstab.read_text()
    if str(target) in old or filesystem_uuid in old:
        raise ValueError("Persistent mount already exists unexpectedly")
    descriptor = os.open(fstab, os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "w") as stream:
        if old and not old.endswith("\n"): stream.write("\n")
        stream.write(line); stream.flush(); os.fsync(stream.fileno())
    run(["systemctl", "daemon-reload"])
    return {"disk_id": disk_id, "expected_uuid": filesystem_uuid, "destination_root": str(target),
            "sentinel_token": token, "serial": current["serial"], "size": current["size"],
            "formatted": True, "mounted": True, "persistent_uuid_mount": True}


def main():
    request = json.load(sys.stdin)
    if os.geteuid() != 0 or socket.gethostname().split(".")[0] not in HOSTS:
        raise ValueError("Run on an authorised backup host as root")
    for name in ("lsblk", "sfdisk", "wipefs", "mkfs.ext4", "blkid", "mount", "blockdev", "udevadm"):
        if not shutil.which(name): raise RuntimeError("Required Linux disk tool is missing")
    if request["action"] == "probe":
        value = probe(request["expected"])
    elif request["action"] == "format":
        if request.get("nas_probe_archived") is not True:
            raise ValueError("Archive the probe on NAS before destructive operations")
        value = format_disk(request["expected"], request["archived_probe"], request["disk_id"])
    else:
        raise ValueError("Unknown USB preparation action")
    print(json.dumps(value))


if __name__ == "__main__": main()
