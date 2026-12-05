"""Fail-closed NAS storage paths for the private health monitor.

The NAS Health directory must already exist on an actual network filesystem.
These functions validate paths; they never create directories or fall back to
local storage. Callers must validate immediately before opening a data file.
"""

from __future__ import annotations

import ctypes
import errno
import os
from pathlib import Path
import re
import sys


_DATA_SUBTREE = Path("health-monitor")
_NETWORK_FILESYSTEMS = frozenset({"cifs", "nfs", "nfs4", "smb3"})
_NETWORK_FILESYSTEM_MAGIC = frozenset({0xFF534D42, 0xFE534D42, 0x6969})
_MOUNT_ESCAPE = re.compile(r"\\([0-7]{3})")


class StorageError(ValueError):
    """The requested path cannot be verified as private NAS storage."""


def _platform() -> str:
    return sys.platform


def _windows_network_filesystem(path: Path) -> bool:
    """Check the drive/share itself, rather than trusting a drive letter."""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_drive_type = kernel32.GetDriveTypeW
        get_drive_type.argtypes = [ctypes.c_wchar_p]
        get_drive_type.restype = ctypes.c_uint
        return bool(path.anchor) and get_drive_type(path.anchor) == 4  # DRIVE_REMOTE
    except (AttributeError, OSError, ValueError):
        return False


def _unescape_mount_path(value: str) -> str:
    return _MOUNT_ESCAPE.sub(lambda match: chr(int(match.group(1), 8)), value)


def _linux_mount_is_network(path: Path, mountinfo: str) -> bool:
    """Use the longest containing mount, including local nested mounts.

    An autofs layer may remain listed underneath the actual network mount.
    Such a stack still requires a network filesystem from statfs at runtime.
    Other conflicting stacked filesystems are rejected.
    """
    longest = -1
    filesystems: list[str] = []
    for line in mountinfo.splitlines():
        before, separator, after = line.partition(" - ")
        fields = before.split()
        filesystem_fields = after.split()
        if not separator or len(fields) < 6 or len(filesystem_fields) < 3:
            continue
        mountpoint = Path(_unescape_mount_path(fields[4]))
        if not mountpoint.is_absolute() or not path.is_relative_to(mountpoint):
            continue
        length = len(mountpoint.parts)
        if length > longest:
            longest = length
            filesystems = [filesystem_fields[0]]
        elif length == longest:
            filesystems.append(filesystem_fields[0])
    return any(filesystem in _NETWORK_FILESYSTEMS for filesystem in filesystems) and all(
        filesystem in _NETWORK_FILESYSTEMS or filesystem == "autofs"
        for filesystem in filesystems
    )


def _linux_filesystem_type(path: Path) -> int | None:
    """Return statfs f_type for the nearest existing ancestor, failing closed.

    New database and backup paths need not exist yet. Linux statfs places its
    filesystem type in the first native long. An oversized, long-aligned buffer
    accommodates the remaining architecture-specific fields without using them.
    """
    existing = path
    while True:
        try:
            existing.stat()
            break
        except FileNotFoundError:
            if existing == existing.parent:
                return None
            existing = existing.parent
        except OSError:
            return None
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        statfs = libc.statfs
        statfs.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
        statfs.restype = ctypes.c_int
        buffer = (ctypes.c_long * 128)()
        while True:
            ctypes.set_errno(0)
            if statfs(os.fsencode(existing), buffer) == 0:
                # Mask a sign-extended f_type on 32-bit native longs.
                return buffer[0] & 0xFFFFFFFF
            # CIFS can retain positive stat metadata after an atomic rename.
            # Only a genuinely missing name permits checking its ancestor;
            # permission, transport and every other error still fail closed.
            if ctypes.get_errno() != errno.ENOENT or existing == existing.parent:
                return None
            existing = existing.parent
    except (AttributeError, OSError, ValueError):
        return None


def _is_network_filesystem(path: Path) -> bool:
    platform = _platform()
    if platform == "win32":
        return _windows_network_filesystem(path)
    if platform.startswith("linux"):
        try:
            mountinfo = Path("/proc/self/mountinfo").read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return False
        return (
            _linux_mount_is_network(path, mountinfo)
            and _linux_filesystem_type(path) in _NETWORK_FILESYSTEM_MAGIC
        )
    return False


def _resolve(path: Path, *, strict: bool = False) -> Path:
    try:
        return path.resolve(strict=strict)
    except (OSError, RuntimeError, ValueError) as error:
        raise StorageError("NAS storage path is unavailable or invalid.") from error


def _require_network(path: Path) -> None:
    if not _is_network_filesystem(path):
        raise StorageError(
            "NAS storage is unavailable or is not a verified network filesystem; "
            "local storage is disabled."
        )


def _require_readonly(path: Path) -> None:
    """Require a kernel read-only filesystem, including nested mounts."""
    existing = path
    while True:
        try:
            flags = os.statvfs(existing).f_flag
            break
        except FileNotFoundError:
            if existing == existing.parent:
                raise StorageError("Read-only NAS storage is unavailable.") from None
            existing = existing.parent
        except (AttributeError, OSError, ValueError):
            raise StorageError("Read-only NAS storage cannot be verified.") from None
    if not flags & getattr(os, "ST_RDONLY", 1):
        raise StorageError("Scoped dashboard storage must be mounted read-only.")


def _readonly_data_root(configured: str) -> Path:
    if not configured.strip():
        raise StorageError("HEALTHDB_READONLY_DATA_ROOT must name an existing NAS directory.")
    candidate = Path(configured)
    if (not candidate.is_absolute() or ".." in candidate.parts
            or str(candidate) != configured):
        raise StorageError("Read-only data root must be an absolute normalized NAS path.")
    root = _resolve(candidate, strict=True)
    if root != candidate or not root.is_dir():
        raise StorageError("Read-only data root must be an existing nonsymlink directory.")
    _require_network(root)
    _require_readonly(root)
    return root


def _writable_data_root(configured: str) -> Path:
    """Allow a collector to mount only its own existing NAS subtree."""
    candidate = Path(configured)
    if (not configured.strip() or not candidate.is_absolute() or '..' in candidate.parts
            or str(candidate) != configured):
        raise StorageError('Scoped writable data root must be an absolute normalized NAS path.')
    root = _resolve(candidate, strict=True)
    if root != candidate or not root.is_dir():
        raise StorageError('Scoped writable data root must be an existing nonsymlink directory.')
    _require_network(root)
    return root


def nas_root() -> Path:
    """Return the existing, resolved NAS Health root, or raise StorageError.

    HEALTHDB_NAS_ROOT may explicitly choose another absolute network directory.
    The default is N:\\Health on Windows or /mnt/nas/Health on Linux.
    """
    configured = os.environ.get("HEALTHDB_NAS_ROOT")
    if configured is None:
        platform = _platform()
        if platform == "win32":
            configured = "N:\\Health"
        elif platform.startswith("linux"):
            configured = "/mnt/nas/Health"
        else:
            raise StorageError("NAS storage is supported only on Windows and Linux.")
    if not configured.strip():
        raise StorageError("HEALTHDB_NAS_ROOT must name an existing NAS directory.")
    path = Path(configured)
    if not path.is_absolute():
        raise StorageError("HEALTHDB_NAS_ROOT must be an absolute NAS directory.")
    root = _resolve(path, strict=True)
    if not root.is_dir():
        raise StorageError("NAS Health root must be an existing directory.")
    _require_network(root)
    return root


def data_root() -> Path:
    """Return the normal project subtree or an explicitly scoped NAS mount.

    HEALTHDB_READONLY_DATA_ROOT permits a dashboard to mount only the project
    directory. It must already be a nonsymlink network filesystem mounted
    read-only. HEALTHDB_WRITABLE_DATA_ROOT confines a collector to its own
    existing NAS subtree, including input sources; neither permits local fallback.
    """
    readonly = os.environ.get("HEALTHDB_READONLY_DATA_ROOT")
    writable = os.environ.get("HEALTHDB_WRITABLE_DATA_ROOT")
    if readonly is not None and writable is not None:
        raise StorageError('Choose exactly one scoped NAS data mode.')
    if writable is not None:
        return _writable_data_root(writable)
    if readonly is not None:
        # A read-only dashboard can mount only the current project's subtree.
        # It does not need or gain access to the parent Health/archive tree.
        return _readonly_data_root(readonly)
    root = nas_root()
    expected = root / _DATA_SUBTREE
    resolved = _resolve(expected)
    if resolved != expected or not resolved.is_relative_to(root):
        raise StorageError("The data directory must stay within its NAS subtree.")
    if resolved.exists() and not resolved.is_dir():
        raise StorageError("The data path must be a directory.")
    _require_network(resolved)
    return resolved


def require_nas_path(path: str | os.PathLike[str]) -> Path:
    """Resolve a file/directory path confined to the NAS output data subtree.

    Relative paths retain normal current-directory semantics. Parent traversal
    components are rejected even if they would resolve back inside the subtree.
    Missing final paths are allowed for normal NAS writers. In scoped read-only
    mode, kernel read-only status is also rechecked at the final path/ancestor.
    """
    candidate = Path(path)
    if ".." in candidate.parts:
        raise StorageError("Parent traversal is not allowed in NAS data paths.")
    base = data_root()
    resolved = _resolve(candidate)
    if not resolved.is_relative_to(base):
        raise StorageError("Data paths must be inside the NAS data subtree.")
    _require_network(resolved)
    if os.environ.get("HEALTHDB_READONLY_DATA_ROOT") is not None:
        _require_readonly(resolved)
    return resolved


def require_nas_source(path: str | os.PathLike[str]) -> Path:
    """Resolve an input path confined to NAS Health, including archived originals.

    This broader read path policy must not be used for output files. The network
    filesystem is checked at the final resolved path as well as the Health root.
    """
    candidate = Path(path)
    if ".." in candidate.parts:
        raise StorageError("Parent traversal is not allowed in NAS source paths.")
    root = data_root() if os.environ.get('HEALTHDB_WRITABLE_DATA_ROOT') is not None else nas_root()
    resolved = _resolve(candidate)
    if not resolved.is_relative_to(root):
        raise StorageError("Source paths must be inside the NAS Health root.")
    _require_network(resolved)
    return resolved


def default_database() -> Path:
    """Return the validated default database filename without creating it."""
    return require_nas_path(data_root() / "health.sqlite3")
