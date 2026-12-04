"""Render host USB backup timers and authenticated read-only browsing services.

Private JSON goes on stdin; save rendered host configurations on NAS, never Git.
This module does not format disks, install packages, copy records or set passwords.
The check-view mode verifies backup branches without requiring the source NAS.
"""

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import time


CODE = "/usr/local/libexec/homelab-usb-backup"
CONFIG = "/etc/homelab-usb-backup"
STATUS = "/run/homelab-status"
UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,35}", value):
        raise ValueError("Expected a simple backup identifier")
    return value


def path(value, prefix="/mnt/"):
    if (not isinstance(value, str) or not re.fullmatch(r"/[A-Za-z0-9_./-]+", value)
            or ".." in PurePosixPath(value).parts or str(PurePosixPath(value)) != value
            or not value.startswith(prefix) or value == prefix.rstrip("/")):
        raise ValueError("Expected a confined normalized mount path")
    return value


def private_address(value):
    address = ipaddress.ip_address(value)
    if (address.version != 4 or not address.is_private or address.is_loopback
            or address.is_link_local or address.is_unspecified or address.is_multicast):
        raise ValueError("Expected an explicit private LAN IPv4 address")
    return str(address)


def private_network(value):
    network = ipaddress.ip_network(value, strict=True)
    private_address(str(network.network_address))
    if network.version != 4 or network.prefixlen < 8:
        raise ValueError("Expected a restricted private LAN network")
    return str(network)


def mount_name(value):
    """systemd path escaping for our deliberately restricted ASCII paths."""
    return value.lstrip("/").replace("-", r"\x2d").replace("/", "-") + ".mount"


def view_identity(branches):
    return "nas-backup-" + hashlib.sha256(json.dumps(branches, sort_keys=True).encode()).hexdigest()[:16]


def nfs_source(value):
    if not isinstance(value, str) or value.count(":") != 1:
        raise ValueError("Expected one private NFS server and export path")
    host, exported = value.split(":", 1)
    try:
        host = private_address(host)
    except ValueError:
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.home\.arpa", host):
            raise ValueError("Expected a private NFS server") from None
    path(exported, "/mnt/usb-backup/")
    if not exported.endswith("/Current"):
        raise ValueError("Export only the current file tree")
    return host + ":" + exported


def timer(unit, minute, *, status=False):
    calendar = "*-*-* *:*:00" if status else f"*-*-* 00,06,12,18:{minute:02d}:00 Europe/London"
    return ("[Unit]\nDescription=Check USB backup status\n" if status else
            "[Unit]\nDescription=Scheduled ordinary-file NAS backup\n") + (
        "[Timer]\nOnCalendar=" + calendar + "\nPersistent=true\nAccuracySec=10s\n"
        + ("RandomizedDelaySec=5s\n" if status else "RandomizedDelaySec=120s\n")
        + "Unit=" + unit + "\n[Install]\nWantedBy=timers.target\n")


def drive_service(drive, *, status=False):
    identifier = name(drive["disk_id"])
    destination = path(drive["destination_root"], "/mnt/usb-backup/")
    source = path(drive["source_root"])
    evidence = path(drive["evidence_root"])
    if not UUID.fullmatch(drive["expected_uuid"]):
        raise ValueError("Expected an ext4 UUID")
    config = CONFIG + "/" + identifier + ".json"
    invoke = "/usr/bin/python3 " + CODE + "/usb_backup.py --config " + config
    unit = ("[Unit]\nDescription=USB backup " + identifier + (" status\n" if status else " copy\n")
            + "Wants=network-online.target\nAfter=network-online.target\n")
    if not status:
        unit += ("StartLimitIntervalSec=0\nRequiresMountsFor=" + source + " " + destination + " " + evidence + "\n"
                 "OnFailure=homelab-usb-backup-status-" + identifier + ".service\n")
    unit += ("[Service]\nType=oneshot\nUser=root\nGroup=root\nUMask=0077\n"
             "RuntimeDirectory=homelab-usb-backup\nRuntimeDirectoryMode=0700\nRuntimeDirectoryPreserve=yes\n"
             "Environment=PYTHONDONTWRITEBYTECODE=1\nLimitCORE=0\nMemorySwapMax=0\n"
             "NoNewPrivileges=true\nPrivateTmp=true\nProtectSystem=strict\nProtectHome=true\n"
             "ProtectKernelTunables=true\nProtectKernelModules=true\nProtectControlGroups=true\n"
             "RestrictSUIDSGID=true\nLockPersonality=true\nStandardOutput=null\nStandardError=null\n"
             "ReadWritePaths=" + destination + " " + evidence + " " + STATUS + " /run/homelab-usb-backup\n")
    if status:
        return unit + "TimeoutStartSec=45s\nExecStart=" + invoke + " --status\n"
    return unit + ("Nice=10\nIOSchedulingClass=idle\nCPUWeight=20\nIOWeight=20\nMemoryMax=1G\n"
                   "Restart=on-failure\nRestartSec=15min\n"
                   "TimeoutStartSec=7d\nKillMode=control-group\n"
                   "ExecStartPre=" + invoke + " --check\nExecStart=" + invoke + "\n")


def share_section(share_name, share_path, user, guard_config):
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,47}", share_name):
        raise ValueError("Expected a simple share name")
    return ("[" + share_name + "]\npath = " + share_path + "\nread only = yes\n"
            "guest ok = no\nvalid users = " + user + "\nbrowseable = yes\n"
            "follow symlinks = no\nwide links = no\n"
            "root preexec = /usr/bin/python3 " + CODE + "/render_usb_backup.py --check-share " + guard_config
            + "\nroot preexec close = yes\n\n")


def render(config):
    def no_passwords(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if re.search(r"password|credential|private.?key|secret", str(key), re.I):
                    raise ValueError("Provision credentials separately through protected input")
                no_passwords(item)
        elif isinstance(value, list):
            for item in value:
                no_passwords(item)
    no_passwords(config)
    user = config["share_user"]
    if not isinstance(user, str) or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user) or user == "root":
        raise ValueError("Use one existing nonroot authenticated share account")
    networks = [private_network(v) for v in config["client_cidrs"]]
    addresses = [private_address(v) for v in config["listen_addresses"]]
    if not networks or not addresses:
        raise ValueError("Restrict SMB to explicit LAN clients and listener addresses")
    drives = config["drives"]
    if not isinstance(drives, list) or not drives:
        raise ValueError("At least one local USB drive is required")
    identifiers = [name(d["disk_id"]) for d in drives]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("Duplicate backup identifier")
    if (len({d["destination_root"] for d in drives}) != len(drives)
            or len({d["expected_uuid"].lower() for d in drives}) != len(drives)):
        raise ValueError("Each backup drive needs a distinct filesystem and mount path")
    files = {}; enable = []; mounts = []
    samba = ("[global]\nserver role = standalone server\nsecurity = user\nmap to guest = Never\n"
             "server min protocol = SMB2\ndisable netbios = yes\nsmb ports = 445\n"
             "interfaces = lo " + " ".join(addresses) + "\nbind interfaces only = yes\n"
             "hosts allow = 127.0.0.1 " + " ".join(networks) + "\nhosts deny = ALL\n"
             "logging = syslog@0\nlog level = 0\n\n")
    exports = []
    for index, drive in enumerate(drives):
        identifier = identifiers[index]
        minute = drive.get("minute", 5 + index * 10)
        if type(minute) is not int or not 0 <= minute <= 59:
            raise ValueError("Invalid backup timer minute")
        for status in (False, True):
            base = "homelab-usb-backup-" + ("status-" if status else "") + identifier
            files["/etc/systemd/system/" + base + ".service"] = drive_service(drive, status=status)
            files["/etc/systemd/system/" + base + ".timer"] = timer(base + ".service", minute, status=status)
            enable.append(base + ".timer")
        files[CONFIG + "/" + identifier + ".json"] = json.dumps(drive, indent=2) + "\n"
        destination = path(drive["destination_root"], "/mnt/usb-backup/")
        guard_config = CONFIG + "/share-" + identifier + ".json"
        files[guard_config] = json.dumps({"branches": [{"kind": "local", "path": destination + "/Current",
            "root": destination, "expected_uuid": drive["expected_uuid"]}]}, indent=2) + "\n"
        samba += share_section("Backup_" + identifier.replace("-", "_"), destination + "/Current", user, guard_config)
        clients = [private_address(c) for c in config.get("nfs_clients", [])]
        if clients:
            fsid = drive.get("export_fsid", 100 + index)
            if type(fsid) is not int or not 1 <= fsid <= 2147483647:
                raise ValueError("Invalid NFS filesystem identifier")
            exports.append(destination + "/Current " + " ".join(
                c + "(ro,sync,no_subtree_check,all_squash,anonuid=1000,anongid=1000,"
                "mountpoint=" + destination + ",fsid=" + str(fsid) + ")" for c in clients))
    if len({d.get("export_fsid", 100 + i) for i, d in enumerate(drives)}) != len(drives):
        raise ValueError("Duplicate NFS filesystem identifier")
    gateway = config.get("gateway")
    if gateway is not None:
        view, gateway_files, gateway_units, gateway_mounts = render_gateway(gateway, drives)
        files.update(gateway_files); enable += gateway_units; mounts += gateway_mounts
        samba += share_section(gateway.get("share_name", "NASBackup"), view, user, CONFIG + "/view.json")
    files["/etc/samba/smb-usb-backup.conf"] = samba
    if exports:
        files["/etc/exports.d/homelab-usb-backup.exports"] = "\n".join(exports) + "\n"
    return {"files": files, "enable_units": enable, "start_mounts": mounts,
            "samba_config": "/etc/samba/smb-usb-backup.conf",
            "passwords_rendered": False, "usb_host_bound": True}


def render_gateway(config, drives):
    view = path(config["mountpoint"], "/srv/")
    identifiers = {d["disk_id"]: d for d in drives}
    selected = config.get("local_drive_ids", list(identifiers))
    if len(selected) != len(set(selected)) or any(identifier not in identifiers for identifier in selected):
        raise ValueError("Unknown or repeated local branch")
    branches = []; units = {}; mount_units = []
    for identifier in selected:
        drive = identifiers[identifier]
        branches.append({"kind": "local", "path": drive["destination_root"] + "/Current",
                         "root": drive["destination_root"], "expected_uuid": drive["expected_uuid"]})
    remote_ids = set(selected); remote_sources = set()
    for branch in config.get("remote_branches", []):
        identifier = name(branch["disk_id"])
        target = path(branch["path"], "/mnt/usb-backup-remote/")
        source = nfs_source(branch["source"])
        if identifier in remote_ids or source in remote_sources:
            raise ValueError("Repeated remote backup branch")
        remote_ids.add(identifier); remote_sources.add(source)
        branches.append({"kind": "remote", "path": target, "source": source})
        unit_name = mount_name(target)
        units["/etc/systemd/system/" + unit_name] = (
            "[Unit]\nDescription=Read-only remote USB backup branch\nWants=network-online.target\n"
            "After=network-online.target\n[Mount]\nWhat=" + source + "\nWhere=" + target + "\n"
            "Type=nfs\nOptions=ro,hard,nfsvers=4.2,timeo=50,retrans=2,nosuid,nodev,noexec\nTimeoutSec=30s\n")
        mount_units.append(unit_name)
    if not branches or len({b["path"] for b in branches}) != len(branches):
        raise ValueError("Distinct view branches are required")
    source_identity = view_identity(branches)
    view_config = {"branches": branches, "mountpoint": view, "expected_view_source": source_identity}
    units[CONFIG + "/view.json"] = json.dumps(view_config, indent=2) + "\n"
    view_mount = mount_name(view)
    for prefix in ("", "status-"):
        name_part = "homelab-usb-backup-view-" + prefix + "check"
        requires = " ".join(mount_units)
        unit = ("[Unit]\nDescription=Verify the USB backup browsing branches\n"
                + ("Requires=" + requires + "\nAfter=" + requires + "\n" if requires and not prefix else "")
                + "[Service]\nType=oneshot\nUser=root\nGroup=root\nUMask=0077\nLimitCORE=0\n"
                "MemorySwapMax=0\nTimeoutStartSec=45s\nStandardOutput=null\nStandardError=null\n"
                "ExecStart=/usr/bin/python3 " + CODE + "/render_usb_backup.py "
                + ("--check-view " if prefix else "--check-branches ") + CONFIG + "/view.json"
                + (" --recover-view\n" if prefix else "\n"))
        if not prefix:
            unit += "RemainAfterExit=yes\n"
        units["/etc/systemd/system/" + name_part + ".service"] = unit
    status_name = "homelab-usb-backup-view-status-check"
    units["/etc/systemd/system/" + status_name + ".timer"] = timer(status_name + ".service", 0, status=True)
    units["/etc/systemd/system/" + view_mount] = (
        "[Unit]\nDescription=Read-only combined NAS backup tree\n"
        "Requires=homelab-usb-backup-view-check.service\nAfter=homelab-usb-backup-view-check.service\n"
        "[Mount]\nWhat=" + ":".join(b["path"] + "=RO" for b in branches) + "\nWhere=" + view
        + "\nType=fuse.mergerfs\nOptions=_netdev,ro,allow_other,default_permissions,cache.files=off,fsname=" + source_identity + "\n"
        "TimeoutSec=45s\n[Install]\nWantedBy=multi-user.target\n")
    return view, units, [status_name + ".timer", view_mount], mount_units + [view_mount]


def _open_directory(value):
    candidate = Path(value)
    if not candidate.is_absolute() or candidate.resolve(strict=True) != candidate:
        raise ValueError("Unredirected directory required")
    descriptor = os.open("/", os.O_PATH | os.O_DIRECTORY)
    try:
        for component in candidate.parts[1:]:
            child = os.open(component, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor); descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor); raise


def _mount(descriptor):
    identity = next(line.split()[1] for line in Path(f"/proc/self/fdinfo/{descriptor}").read_text().splitlines()
                    if line.startswith("mnt_id:"))
    def unescape(value):
        return re.sub(r"\\([0-7]{3})", lambda matched: chr(int(matched[1], 8)), value)
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        before, separator, after = line.partition(" - "); fields = before.split(); trailing = after.split()
        if separator and fields[0] == identity:
            return {"id": identity, "root": unescape(fields[3]), "target": unescape(fields[4]),
                    "options": set(fields[5].split(",")), "fstype": trailing[0], "source": unescape(trailing[1])}
    raise ValueError("Filesystem identity unavailable")


def verify_branch(branch):
    """Read only mount metadata; never inspect backup file names or payloads."""
    value = path(branch["path"])
    branch_fd = _open_directory(value)
    try:
        actual = _mount(branch_fd)
        if branch["kind"] == "remote":
            if (actual["target"] != value or actual["fstype"] not in {"nfs", "nfs4"}
                    or actual["source"] != nfs_source(branch["source"]) or "ro" not in actual["options"]):
                raise ValueError("Read-only remote backup branch unavailable")
        elif branch["kind"] == "local":
            root = path(branch["root"], "/mnt/usb-backup/")
            identifier = branch["expected_uuid"]
            if not UUID.fullmatch(identifier) or value != root + "/Current":
                raise ValueError("Confined backup branch and UUID required")
            root_fd = _open_directory(root)
            try:
                root_mount = _mount(root_fd)
                device = os.stat("/dev/disk/by-uuid/" + identifier)
                if (actual["id"] != root_mount["id"] or root_mount["target"] != root
                        or root_mount["root"] != "/" or actual["fstype"] != "ext4"
                        or not stat.S_ISBLK(device.st_mode) or device.st_rdev != os.fstat(root_fd).st_dev):
                    raise ValueError("Expected USB filesystem unavailable")
            finally:
                os.close(root_fd)
        else:
            raise ValueError("Unknown backup branch")
        return True
    finally:
        os.close(branch_fd)


def verify_view_mount(config):
    """Refuse an absent union even when every underlying branch is healthy."""
    target = path(config["mountpoint"], "/srv/")
    expected = config["expected_view_source"]
    if not re.fullmatch(r"nas-backup-[a-f0-9]{16}", expected) or expected != view_identity(config["branches"]):
        raise ValueError("Expected the branch-bound view identity")
    descriptor = _open_directory(target)
    try:
        actual = _mount(descriptor)
        if (actual["target"] != target or actual["fstype"] != "fuse.mergerfs"
                or actual["source"] != expected or "ro" not in actual["options"]
                or not os.fstatvfs(descriptor).f_flag & getattr(os, "ST_RDONLY", 1)):
            raise ValueError("Read-only combined backup view is unavailable")
    finally:
        os.close(descriptor)
    return True


def check_view(config, *, branch_only=False):
    branches = config["branches"]
    if not isinstance(branches, list) or not branches:
        raise ValueError("At least one backup branch required")
    available = 0
    for branch in branches:
        try:
            verify_branch(branch); available += 1
        except (OSError, ValueError, KeyError):
            pass
    mounted = "mountpoint" not in config
    if not branch_only and "mountpoint" in config:
        try:
            mounted = verify_view_mount(config)
        except (OSError, ValueError, KeyError):
            mounted = False
    complete = available == len(branches) and (branch_only or mounted)
    return {"timestamp": time.time(), "healthy": complete,
            "branches_complete": available == len(branches), "view_complete": complete, "available_branches": available,
            "expected_branches": len(branches), "view_mounted": mounted}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check-view")
    modes.add_argument("--check-branches")
    modes.add_argument("--check-share")
    parser.add_argument("--recover-view", action="store_true")
    args = parser.parse_args()
    if args.check_view or args.check_branches or args.check_share:
        if os.geteuid() != 0:
            raise PermissionError("Root-owned operational receipt required")
        config = json.loads(Path(args.check_view or args.check_branches or args.check_share).read_text())
        record = check_view(config, branch_only=bool(args.check_branches))
        if args.check_view and args.recover_view and record["branches_complete"] and not record["view_mounted"]:
            try:
                subprocess.run(["systemctl", "start", mount_name(path(config["mountpoint"], "/srv/"))],
                               capture_output=True, timeout=35, check=True)
            except (OSError, subprocess.SubprocessError):
                pass
            record = check_view(config)
        if args.check_branches or args.check_share:
            raise SystemExit(0 if record["healthy"] else 1)
        directory = Path(STATUS)
        if directory.resolve(strict=True) != directory or not directory.is_dir():
            raise ValueError("Existing operational receipt directory required")
        info = directory.stat()
        if info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
            raise ValueError("Root-protected operational receipt directory required")
        temporary = directory / (".usb-backup-view-" + str(os.getpid()))
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(descriptor, "w") as output:
                os.fchmod(output.fileno(), 0o644)  # Payload-free receipt read by the unprivileged exporter.
                json.dump(record, output); output.flush(); os.fsync(output.fileno())
            os.replace(temporary, directory / "usb-backup-view.json")
        finally:
            temporary.unlink(missing_ok=True)
        raise SystemExit(0 if record["healthy"] else 1)
    print(json.dumps(render(json.load(sys.stdin)), indent=2))


if __name__ == "__main__":
    main()
