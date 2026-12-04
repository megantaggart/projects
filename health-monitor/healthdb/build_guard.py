"""Narrow Linux build guards: inherited hard core limit and NAS-only data writes.

Landlock restricts this single thread and its future descendants, including exec.
It does not protect already-open writable descriptors: the caller must keep only
its NAS log/transport descriptors, and apply this before spawning build workers.
https://www.kernel.org/doc/html/latest/userspace-api/landlock.html
"""
import ctypes
import os
from pathlib import Path
import platform
import sys
import threading


def core_policy_mode(pattern, limits):
    if limits != (0, 0):
        raise RuntimeError('An inherited zero hard core limit is required')
    if pattern == '|/bin/false':
        return 'discarding_pipe'
    if (isinstance(pattern, str) and 1 <= len(pattern) <= 128
            and not pattern.startswith('|') and not any(c in pattern for c in '\r\n\0')):
        return 'ordinary_file_zero_limit'
    raise RuntimeError('Compiler descendants could enter a piped core handler')


def require_descendant_core_safety():
    import resource
    return core_policy_mode(Path('/proc/sys/kernel/core_pattern').read_text().strip(),
                            resource.getrlimit(resource.RLIMIT_CORE))


def confine_build_writes(directory, *, block_tcp=False, public_tools_directory=None):
    """No fallback: ABI3+ write confinement, optionally ABI4+ TCP denial."""
    if (not sys.platform.startswith('linux') or platform.machine() != 'x86_64'
            or os.geteuid() == 0 or threading.active_count() != 1
            or type(block_tcp) is not bool):
        raise RuntimeError('An ordinary single-threaded Linux build process is required')
    directory = Path(directory)
    if (not directory.is_absolute() or directory.resolve(strict=True) != directory
            or not directory.is_dir() or directory == Path('/')):
        raise ValueError('An exact nonredirected build directory is required')
    trees = [directory]
    if public_tools_directory is not None:
        public_tools = Path(public_tools_directory)
        if (block_tcp or not public_tools.is_absolute()
                or public_tools.resolve(strict=True) != public_tools
                or not public_tools.is_dir() or public_tools == Path('/')
                or public_tools.stat().st_uid != os.geteuid()):
            raise ValueError('Only a public preparation stage may write its owned tool directory')
        trees.append(public_tools)
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    abi = libc.syscall(444, ctypes.c_void_p(), ctypes.c_size_t(0), ctypes.c_uint(1))
    if abi < (4 if block_tcp else 3):
        raise RuntimeError('Required Landlock ABI is unavailable')

    class Ruleset(ctypes.Structure):
        _fields_ = [('filesystem', ctypes.c_uint64), ('network', ctypes.c_uint64)]
    class Beneath(ctypes.Structure):
        _pack_ = 1
        _fields_ = [('allowed', ctypes.c_uint64), ('parent', ctypes.c_int32)]

    # Deny all data creation/removal/write/truncation outside the chosen tree.
    write_mask = sum(1 << bit for bit in (1, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14))
    attr = Ruleset(write_mask, 3 if block_tcp else 0)
    ruleset = libc.syscall(444, ctypes.byref(attr), ctypes.c_size_t(ctypes.sizeof(attr)), ctypes.c_uint(0))
    if ruleset < 0:
        raise OSError(ctypes.get_errno(), 'Could not create build write restriction')
    try:
        paths = [(tree, write_mask & ~((1 << 6) | (1 << 11)), True) for tree in trees]
        paths.append((Path('/dev/null'), (1 << 1) | (1 << 14), False))
        for target, access, is_directory in paths:
            flags = os.O_PATH | os.O_CLOEXEC | os.O_NOFOLLOW
            if is_directory: flags |= os.O_DIRECTORY
            descriptor = os.open(target, flags)
            try:
                rule = Beneath(access, descriptor)
                if libc.syscall(445, ctypes.c_int(ruleset), ctypes.c_int(1), ctypes.byref(rule), ctypes.c_uint(0)):
                    raise OSError(ctypes.get_errno(), 'Could not add build write restriction')
            finally:
                os.close(descriptor)
        if libc.prctl(38, 1, 0, 0, 0):  # PR_SET_NO_NEW_PRIVS
            raise OSError(ctypes.get_errno(), 'Could not restrict build privileges')
        if libc.syscall(446, ctypes.c_int(ruleset), ctypes.c_uint(0)):
            raise OSError(ctypes.get_errno(), 'Could not enforce build write restriction')
    finally:
        os.close(ruleset)
    return {'filesystem_writes_confined': True, 'tcp_denied': block_tcp,
            'landlock_abi': int(abi)}
