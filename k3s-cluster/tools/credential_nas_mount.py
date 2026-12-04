"""Install a strict read-only CIFS overlay for one existing NAS subdirectory.

No secret is created or read. Callers retain any required open NAS write
descriptor before this overlay, publish only after acceptance, and archive the
returned metadata privately. A failure never removes an activated safe overlay.
"""
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import uuid


class MountRefused(RuntimeError):
    pass


def options(value):
    if not isinstance(value, str) or any(char in value for char in "\r\n\x00"):
        raise MountRefused("Invalid mount options")
    result = {}
    for item in value.split(","):
        if not item:
            continue
        key, separator, content = item.partition("=")
        key = key.lower()
        if key in result and result[key] != (content if separator else None):
            raise MountRefused("Conflicting mount options")
        result[key] = content if separator else None
    return result


def credential_reference(declared_options):
    parsed = options(declared_options)
    if (set(parsed) & {"username", "user", "password", "pass", "password2", "pass2", "guest"}
            or parsed.get("sec") == "none"):
        raise MountRefused("Inline or guest credentials cannot be reused")
    reference = parsed.get("credentials")
    if not reference or not reference.startswith("/") or any(char.isspace() or char in ",\\%\x00" for char in reference):
        raise MountRefused("An explicit absolute credentials file reference is required")
    return Path(reference)


def protected_reference(path, administrator_uid):
    path = Path(path)
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise MountRefused("Credential reference must be nonsymlink and absolute")
    info = path.stat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid not in {0, administrator_uid}
            or stat.S_IMODE(info.st_mode) & 0o077):
        raise MountRefused("Credential reference is not protected")
    for parent in path.parents:
        details = parent.stat()
        if details.st_uid not in {0, administrator_uid} or stat.S_IMODE(details.st_mode) & 0o022:
            raise MountRefused("Credential reference parent is not protected")
    return True  # metadata only: never open or copy this file


def normalized_parts(value):
    if (not isinstance(value, str) or not value.startswith("/") or "\\" in value
            or any(char in value for char in "\r\n\x00") or ".." in PurePosixPath(value).parts):
        raise MountRefused("Invalid NAS filesystem root")
    return tuple(part for part in value.split("/") if part)


def remote_root(mount):
    if mount.get("fstype") != "cifs":
        raise MountRefused("Existing storage must be CIFS")
    source = mount.get("source", "")
    matched = re.fullmatch(r"//([A-Za-z0-9_.-]+)/([^/\[\]\\\r\n\x00]+)(/[^\[\]\\\r\n\x00]*)?(?:\[(/[^\]\\\r\n\x00]*)\])?", source)
    if not matched:
        raise MountRefused("Unambiguous CIFS share source required")
    server, share, suffix, annotation = matched.groups()
    if any(char in share for char in "%\t") or share in {".", ".."}:
        raise MountRefused("Invalid CIFS share name")
    root = normalized_parts(mount.get("fsroot", "/"))
    if annotation is not None and normalized_parts(annotation) != root:
        raise MountRefused("CIFS source and filesystem root disagree")
    extra = normalized_parts(suffix) if suffix else ()
    if extra and root and extra != root:
        raise MountRefused("Ambiguous CIFS source prefix")
    prefix = root or extra
    return "//" + server + "/" + share + ("/" + "/".join(prefix) if prefix else "")


def remote_directory(mount, directory):
    source = remote_root(mount)
    target = PurePosixPath(mount["target"])
    candidate = PurePosixPath(str(directory))
    if not target.is_absolute() or ".." in target.parts or not candidate.is_absolute() or ".." in candidate.parts:
        raise MountRefused("Absolute scoped NAS paths required")
    try:
        relative = candidate.relative_to(target)
    except ValueError:
        raise MountRefused("Credential directory escapes the NAS mount") from None
    if not relative.parts:
        raise MountRefused("Do not overlay the existing broad NAS mount")
    parts = relative.parts
    if any(any(char in part for char in "\r\n\x00\\") or part in {".", ".."} for part in parts):
        raise MountRefused("Invalid scoped NAS directory")
    return source + "/" + "/".join(parts)


def fstab_options(body, target):
    matches = []
    def decode(value):
        return re.sub(r"\\(040|011|134|043)", lambda match: chr(int(match[1], 8)), value)
    for line in body.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = line.split()
        if len(fields) >= 4 and decode(fields[1]) == str(target) and fields[2] == "cifs":
            matches.append(fields[3])
    if len(matches) != 1:
        raise MountRefused("Exactly one matching CIFS fstab entry required")
    return matches[0]


def strict_options(reference, uid, gid, live_options, declared_options):
    live, declared = options(live_options), options(declared_options)
    if "guest" in live or live.get("sec") == "none":
        raise MountRefused("Guest mounts are not credential storage")
    result = ["ro", "perm", "nounix", "uid=" + str(uid), "gid=" + str(gid), "forceuid", "forcegid",
              "file_mode=0600", "dir_mode=0700", "nosuid", "nodev", "noexec", "credentials=" + str(reference)]
    for key in ("vers", "sec"):
        value = live.get(key, declared.get(key))
        if value is not None:
            if not re.fullmatch(r"[A-Za-z0-9._-]+", value) or value.lower() == "none":
                raise MountRefused("Invalid existing SMB security option")
            result.append(key + "=" + value)
    return ",".join(result)


def render_units(directory, source, mount_options):
    def escaped(value):
        if any(char in str(value) for char in "\r\n\x00"):
            raise MountRefused("Invalid systemd value")
        return str(value).replace("%", "%%")
    mount = ("[Unit]\nDescription=Private NAS credential directory\nWants=network-online.target\nAfter=network-online.target\n"
             "[Mount]\nWhat=" + escaped(source) + "\nWhere=" + escaped(directory) + "\nType=cifs\nOptions="
             + escaped(mount_options) + "\nTimeoutSec=30s\n")
    automount = ("[Unit]\nDescription=Cover the private NAS credential directory\n[Automount]\nWhere="
                 + escaped(directory) + "\nDirectoryMode=0700\nTimeoutIdleSec=0\n[Install]\nWantedBy=multi-user.target\n")
    return mount, automount


def run(arguments):
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise MountRefused("Private NAS mount operation failed")
    return result.stdout.strip()


def find_mount(directory):
    descriptor = os.open(directory, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        details = Path('/proc/self/fdinfo/' + str(descriptor)).read_text()
        identity = next(line.split()[1] for line in details.splitlines() if line.startswith('mnt_id:'))
    finally:
        os.close(descriptor)
    document = json.loads(run(["findmnt", "--json", "--target", str(directory), "--output", "ID,SOURCE,TARGET,FSROOT,FSTYPE,OPTIONS"]))
    def flatten(items):
        for item in items:
            yield item
            yield from flatten(item.get('children', []))
    matches = [item for item in flatten(document.get('filesystems', [])) if str(item.get('id')) == identity]
    if len(matches) != 1:
        raise MountRefused("Actual directory mount identity did not resolve uniquely")
    return matches[0]


def atomic_unit(path, body):
    temporary = path.with_name(".credential-mount-" + uuid.uuid4().hex)
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w") as stream:
            os.fchown(stream.fileno(), 0, 0); os.fchmod(stream.fileno(), 0o600)
            stream.write(body); stream.flush(); os.fsync(stream.fileno())
        # Hard-link publication refuses a concurrently created destination.
        os.link(temporary, path, follow_symlinks=False)
        temporary.unlink()
        parent = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
        try: os.fsync(parent)
        finally: os.close(parent)
    finally:
        temporary.unlink(missing_ok=True)


def verify_projection(actual, directory, uid, gid, source, details):
    flags = options(actual["options"])
    required = {"ro", "nounix", "forceuid", "forcegid", "nosuid", "nodev", "noexec"}
    try:
        modes = (int(flags.get("file_mode", "0"), 8), int(flags.get("dir_mode", "0"), 8))
    except (ValueError, TypeError):
        raise MountRefused("Invalid CIFS mode projection") from None
    if (actual.get("target") != str(directory) or remote_root(actual) != source or not required <= set(flags)
            or "noperm" in flags or "rw" in flags or flags.get("uid") != str(uid) or flags.get("gid") != str(gid)
            or modes != (0o600, 0o700)
            or (details.st_uid, details.st_gid, stat.S_IMODE(details.st_mode)) != (uid, gid, 0o700)):
        raise MountRefused("Strict read-only CIFS projection did not verify")


def prepare_private_readonly_mount(directory, uid, gid):
    if os.geteuid() != 0 or any(type(value) is not int or not 1 <= value <= 65535 for value in (uid, gid)):
        raise MountRefused("Root and explicit nonroot maintenance ownership required")
    directory = Path(directory)
    if not directory.is_absolute() or directory.resolve(strict=True) != directory or not directory.is_dir():
        raise MountRefused("Existing nonsymlink NAS directory required")
    backing = find_mount(directory)
    source = remote_directory(backing, directory)
    parent_unit = run(["systemd-escape", "--path", "--suffix=mount", backing["target"]])
    try:
        declared = run(["systemctl", "show", parent_unit, "--property=Options", "--value"])
    except MountRefused:
        declared = ""  # unmanaged mounts may instead have an exact fstab entry
    if "credentials" not in options(declared):
        declared = fstab_options(Path("/etc/fstab").read_text(), backing["target"])
    reference = credential_reference(declared)
    protected_reference(reference, uid)
    mount_options = strict_options(reference, uid, gid, backing["options"], declared)
    mount_name = run(["systemd-escape", "--path", "--suffix=mount", str(directory)])
    automount_name = run(["systemd-escape", "--path", "--suffix=automount", str(directory)])
    if not re.fullmatch(r"[A-Za-z0-9_.\\-]+\.mount", mount_name) or not re.fullmatch(r"[A-Za-z0-9_.\\-]+\.automount", automount_name):
        raise MountRefused("Invalid scoped systemd unit name")
    root = Path("/etc/systemd/system")
    paths = (root / mount_name, root / automount_name)
    if root.resolve(strict=True) != root or any(path.exists() or path.is_symlink() for path in paths):
        raise MountRefused("Existing mount units must not be replaced")
    for path, body in zip(paths, render_units(directory, source, mount_options)):
        atomic_unit(path, body)
    run(["systemd-analyze", "verify", *map(str, paths)])
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "enable", "--now", automount_name])
    directory.stat()  # access the covering autofs path before explicit activation
    run(["systemctl", "start", mount_name])
    verify_projection(find_mount(directory), directory, uid, gid, source, directory.stat())
    return {"directory": str(directory), "mount_unit": str(paths[0]), "automount_unit": str(paths[1]),
            "actual_cifs_verified": True, "read_only_verified": True, "strict_projection_verified": True,
            "bootstrap_reference_protected": True, "same_remote_directory_verified": True, "canonical_broad_alias_covered": True,
            "existing_broad_mount_reconfigured": False, "secret_created": False}
