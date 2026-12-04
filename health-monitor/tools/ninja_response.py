"""Keep build-only Ninja response files on the approved filesystem.

Only the caller's exact resolved Ninja executable receives the documented
``-d keeprsp`` flag. No installed compiler or ESPHome file is changed.
"""
from contextlib import contextmanager
import os
from pathlib import Path


@contextmanager
def keep_response_files(toolchain, executable):
    expected = Path(executable).resolve(strict=True)
    original = toolchain.run_build_tool
    evidence = {'ninja_calls_modified': 0}

    def run(command, *arguments, **keywords):
        matches = False
        if isinstance(command, (list, tuple)) and command:
            try:
                candidate = Path(os.fspath(command[0]))
                matches = candidate.is_absolute() and candidate.resolve(strict=True) == expected
            except (OSError, TypeError, ValueError):
                pass
        if matches:
            command = [command[0], '-d', 'keeprsp', *command[1:]]
            evidence['ninja_calls_modified'] += 1
        return original(command, *arguments, **keywords)

    toolchain.run_build_tool = run
    try:
        yield evidence
    finally:
        toolchain.run_build_tool = original
