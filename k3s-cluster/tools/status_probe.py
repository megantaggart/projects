"""Publish payload-free local service/time receipts for the status exporter.

Run as root from a timer. Configuration names local systemd services and/or the
Chrony synchronisation check. Does not open application databases or NAS paths.
VPN receipts are produced by the separately tested VPN egress supervisor.
"""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid


NAME = re.compile(r"[a-z][a-z0-9_]{0,47}")
UNIT = re.compile(r"[A-Za-z0-9@_.-]+\.service")


def check(spec, run=subprocess.run):
    if spec["kind"] == "service":
        if not UNIT.fullmatch(spec["unit"]):
            raise ValueError("Invalid local service unit")
        result = run(["systemctl", "is-active", "--quiet", spec["unit"]], capture_output=True, timeout=5)
        return result.returncode == 0
    if spec["kind"] == "clock":
        result = run(["chronyc", "tracking"], capture_output=True, text=True, timeout=5)
        values = dict(line.split(":", 1) for line in result.stdout.splitlines() if ":" in line)
        fields = {k.strip(): v.strip() for k, v in values.items()}
        return (result.returncode == 0 and fields.get("Leap status") == "Normal"
                and 1 <= int(fields.get("Stratum", "0")) <= 15)
    raise ValueError("Unsupported local operational check")


def publish(directory, name, value):
    if not NAME.fullmatch(name):
        raise ValueError("Invalid operational source name")
    directory = Path(directory)
    if directory != Path("/run/homelab-status"):
        raise ValueError("Operational receipts must use the dedicated local runtime directory")
    directory.mkdir(mode=0o755, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temporary = "." + uuid.uuid4().hex
    try:
        info = os.fstat(fd)
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("Operational receipt directory is not root protected")
        output = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=fd)
        try:
            os.fchmod(output, 0o644)
            data = json.dumps(value, separators=(",", ":")).encode()
            view = memoryview(data)
            while view:
                view = view[os.write(output, view):]
            os.fsync(output)
        finally:
            os.close(output)
        os.replace(temporary, name + ".json", src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=fd)
        except FileNotFoundError:
            pass
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise PermissionError("Operational probe must run as root")
    settings = json.loads(Path(args.config).read_text())
    checks = settings["checks"]
    if not 1 <= len(checks) <= 16:
        raise ValueError("Invalid operational check count")
    for name, spec in checks.items():
        if not NAME.fullmatch(name):
            raise ValueError("Invalid source name")
        try:
            healthy = check(spec)
        except (OSError, ValueError, subprocess.SubprocessError):
            healthy = False
        publish("/run/homelab-status", name, {"timestamp": time.time(), "healthy": healthy})
    print(json.dumps({"sources_checked": len(checks)}))


if __name__ == "__main__":
    main()
