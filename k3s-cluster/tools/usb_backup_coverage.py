"""Detect new unassigned NAS folders without exposing names in local receipts."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import resource
import re
import stat
import time

import usb_backup as backup


def boundaries(paths):
    result = {()}
    units = [backup.relative_path(path) for path in paths]
    for parts in units:
        result.update(parts[:index] for index in range(1, len(parts)))
    return sorted(result)


def covered(parts, units):
    return any(unit[:len(parts)] == parts or parts[:len(unit)] == unit for unit in units)


def check_manifest(document, children):
    paths = document["source_paths"]
    if not isinstance(paths, list) or not 1 <= len(paths) <= 100000:
        raise backup.Refused("invalid_coverage_assignments")
    units = [backup.relative_path(value) for value in paths]
    missing = []
    for parent in boundaries(paths):
        for name, symlink in children(parent):
            if not symlink and not covered(parent + (name,), units):
                missing.append("/".join(parent + (name,)))
    return missing


def inspect(config):
    source = backup.open_absolute(config["source_root"])
    evidence = backup.open_absolute(config["evidence_root"])
    try:
        backup.verify_network(source, readonly=True, identity=config["source_identity"])
        backup.verify_network(evidence, readonly=False, identity=config["evidence_identity"])
        descriptor = os.open("coverage-manifest.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=evidence)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 16 * 1024 * 1024:
                raise backup.Refused("invalid_coverage_manifest")
            raw = stream.read(16 * 1024 * 1024 + 1)
        if len(raw) > 16 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != config["manifest_sha256"]:
            raise backup.Refused("coverage_manifest_changed")
        document = json.loads(raw)
        def children(parts):
            directory = os.dup(source)
            try:
                for component in parts:
                    child = backup.open_child(directory, component)
                    os.close(directory); directory = child
                backup.verify_network(directory, readonly=True, identity=config["source_identity"])
                with os.scandir(directory) as rows:
                    return [(entry.name, entry.is_symlink()) for entry in rows]
            finally:
                os.close(directory)
        missing = check_manifest(document, children)
        report = {"timestamp": time.time(), "healthy": not missing, "unassigned_entries": len(missing)}
        backup.write_json_at(evidence, "coverage-current.json", {**report, "unassigned_paths": missing},
                             lambda fd: backup.verify_network(fd, readonly=False, identity=config["evidence_identity"]))
        return report
    finally:
        os.close(source); os.close(evidence)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    report = {"timestamp": time.time(), "healthy": False, "coverage_check_failed": True}
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        libc = ctypes.CDLL(None)
        if os.geteuid() != 0 or libc.prctl(4, 0, 0, 0, 0) or libc.prctl(3, 0, 0, 0, 0):
            raise backup.Refused("coverage_process_protection_failed")
        relative = next(line.split(":", 2)[2] for line in Path("/proc/self/cgroup").read_text().splitlines()
                        if line.startswith("0::"))
        group = Path("/sys/fs/cgroup") / relative.lstrip("/")
        if ((group / "memory.swap.max").read_text().strip() != "0"
                or (group / "memory.swap.current").read_text().strip() != "0"):
            raise backup.Refused("coverage_swap_not_disabled")
        descriptor = os.open(args.config, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077 or info.st_size > 65536:
                raise backup.Refused("invalid_coverage_config")
            config = json.loads(stream.read(65537))
        for key in ("source_root", "evidence_root"):
            backup.absolute_path(config[key])
        if not re.fullmatch(r"[a-f0-9]{64}", config["manifest_sha256"]):
            raise backup.Refused("invalid_coverage_digest")
        report = inspect(config)
    except BaseException:
        pass
    # This file contains only operational counts, never source names.
    from status_probe import publish
    publish("/run/homelab-status", "usb_backup_coverage", report)
    print(json.dumps({"coverage_checked": not report.get("coverage_check_failed", False),
                      "healthy": report["healthy"]}))


if __name__ == "__main__": main()
