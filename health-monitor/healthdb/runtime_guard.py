"""Fail-closed process protection before a Linux dashboard reads private data.

Linux ignores RLIMIT_CORE for a piped core_pattern handler. PR_SET_DUMPABLE=0
therefore accompanies the resource limit; verify the actual kernel state before
continuing. This changes this process only, never host core_pattern/sysctls.
See https://man7.org/linux/man-pages/man5/core.5.html.
"""

import ctypes
import sys


def protect_process() -> bool:
    """Disable Linux dumpability; Windows has no Linux core-dump interface."""
    if sys.platform == "win32":
        return False
    if not sys.platform.startswith("linux"):
        raise RuntimeError("Dashboard process protection is unsupported on this platform")
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        libc = ctypes.CDLL(None, use_errno=True)
        prctl = libc.prctl
        prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
        prctl.restype = ctypes.c_int
        if prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE
            raise RuntimeError("Could not disable dashboard process dumpability")
        if prctl(3, 0, 0, 0, 0) != 0:  # PR_GET_DUMPABLE
            raise RuntimeError("Dashboard process remains dumpable")
    except (AttributeError, OSError, ValueError) as error:
        raise RuntimeError("Dashboard process protection could not be verified") from error
    return True
