"""Run synthetic logger checks using an explicitly supplied Espruino binary.

The binary is a development interpreter, never a connected watch. No NAS data,
device credentials, host clock changes or hardware operations are used.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import tempfile


def fixture_source() -> str:
    project = Path(__file__).resolve().parents[1]
    directory = project / "devices" / "bangle2"
    template = (directory / "test_logger_espruino.js").read_text(encoding="utf-8-sig")
    marker = "/*__LOGGER_SOURCE__*/"
    if template.count(marker) != 1:
        raise ValueError("The interpreter fixture must contain one source marker")
    logger = (directory / "healthmon.boot.js").read_text(encoding="utf-8-sig")
    return template.replace(marker, logger)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interpreter", type=Path, required=True)
    arguments = parser.parse_args()
    interpreter = arguments.interpreter.resolve(strict=True)
    if not interpreter.is_file():
        parser.error("Interpreter must be an executable file")
    with tempfile.TemporaryDirectory(prefix="healthmon-synthetic-js-") as directory:
        fixture = Path(directory) / "logger-test.js"
        fixture.write_text(fixture_source(), encoding="utf-8")
        result = subprocess.run([str(interpreter), "--test", str(fixture)], cwd=directory,
                                capture_output=True, text=True, encoding="utf-8", errors="backslashreplace", timeout=30)
    if result.returncode:
        print((result.stdout + result.stderr)[-6000:])
        return 1
    print("Synthetic logger fixture passed in Espruino.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
