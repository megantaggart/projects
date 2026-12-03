"""Upgrade only a running Docker owner's supervised state-backup protections.

Root JSON stdin supplies the two reviewed source modules. Existing private
settings locate the guarded NAS receipt. Pause the timer, wait for an old job,
archive former code/unit on NAS, then validate one backup; never restart apps.
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid


TARGET = Path("/usr/local/libexec/homelab-downloader")
CONFIG = Path("/etc/homelab-services/qbittorrent-backup.json")
UNIT = Path("/etc/systemd/system/homelab-qbittorrent-backup.service")
TIMER = "homelab-qbittorrent-backup.timer"
SOURCES = {"qbittorrent_state.py", "service_state.py"}


def upgraded_unit(body):
    if body.count("[Service]") != 1:
        raise ValueError("Expected one reviewed backup service section")
    finish = f"/usr/bin/python3 {TARGET}/qbittorrent_state.py --finish"
    previous = re.findall(r"^ExecStopPost=(.*)$", body, re.M)
    if previous and previous != [finish]:
        raise ValueError("Do not overwrite an unrelated backup supervisor hook")
    values = {"ExecStopPost": finish, "MemorySwapMax": "0", "MemoryMax": "2G",
              "LimitCORE": "0", "StandardOutput": "null", "StandardError": "null"}
    for key in values:
        body = re.sub(r"^" + re.escape(key) + r"=.*\n?", "", body, flags=re.M)
    return body.replace("[Service]\n", "[Service]\n" + "".join(f"{key}={value}\n" for key, value in values.items()), 1)


def command(arguments, timeout=30, *, check=True):
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError("Backup privacy upgrade prerequisite failed")
    return result


def atomic_source(path, payload, mode):
    if path.is_symlink() or path.resolve(strict=True) != path:
        raise ValueError("Refusing a redirected backup source path")
    pending = path.with_name(path.name + ".privacy-" + uuid.uuid4().hex)
    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as output:
        output.write(payload); output.flush(); os.fsync(output.fileno())
    pending.replace(path)


def main():
    request = json.load(sys.stdin)
    if os.geteuid() != 0 or set(request["sources"]) != SOURCES:
        raise ValueError("Expected root and exactly the reviewed backup modules")
    if TARGET.resolve(strict=True) != TARGET or CONFIG.is_symlink() or UNIT.is_symlink():
        raise ValueError("Backup installation paths must be original regular paths")
    info = CONFIG.stat()
    if info.st_uid != 0 or info.st_mode & 0o077:
        raise ValueError("Existing backup settings must remain root private")
    settings = json.loads(CONFIG.read_text())
    if settings.get("backend", "docker") != "docker":
        raise ValueError("This bounded upgrade expects the existing Docker owner")
    names = settings["source_containers"]
    if len(names) != 2 or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", name) for name in names):
        raise ValueError("Expected the two inspected Docker backup sources")
    query = ["docker", "inspect", "--format", "{{.Id}}|{{.State.Running}}|{{.State.Pid}}|{{.State.StartedAt}}|{{.RestartCount}}", *names]
    before = command(query).stdout
    if len(before.splitlines()) != 2 or any("|true|" not in line for line in before.splitlines()):
        raise RuntimeError("Existing source applications must stay running")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(TARGET))
    from service_state import NASStore
    old = {name: (TARGET / name).read_bytes() for name in SOURCES}
    old_unit = UNIT.read_bytes()
    new_unit = upgraded_unit(old_unit.decode())
    for name, source in request["sources"].items():
        compile(source, name, "exec")
    was_active = command(["systemctl", "is-active", TIMER], check=False).returncode == 0
    with NASStore(settings["nas_root"], "review/infrastructure/qbittorrent") as store:
        identifier = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex
        entries = [("artifacts/" + name, source, 0o644) for name, source in old.items()]
        entries.append(("artifacts/" + UNIT.name, old_unit, 0o644))
        archive = store.archive("backup-privacy-before-" + identifier + ".tar.gz", entries)
        store.write_json("backup-privacy-before-" + identifier + ".json", {"archive": archive, "timer_was_active": was_active,
                         "source_container_proof": before, "no_application_changes": True})
        command(["systemctl", "stop", TIMER])
        try:
            deadline = time.monotonic() + 195
            while command(["systemctl", "show", UNIT.name, "-p", "ActiveState", "--value"]).stdout.strip() in {"active", "activating", "deactivating", "reloading"}:
                if time.monotonic() >= deadline:
                    raise RuntimeError("An old backup job did not finish; do not replace its code")
                time.sleep(1)
            for name, source in request["sources"].items():
                atomic_source(TARGET / name, source.encode(), 0o644)
            atomic_source(UNIT, new_unit.encode(), 0o644)
            command(["systemd-analyze", "verify", str(UNIT)])
            command(["systemctl", "daemon-reload"])
            command(["systemctl", "start", UNIT.name], timeout=195)
            receipt = json.loads(Path("/run/homelab-services/qbittorrent-backup.json").read_text())
            expected = {"dumpable": 0, "core_soft": 0, "core_hard": 0, "memory_swap_max": "0", "memory_swap_current": "0"}
            if receipt.get("healthy") is not True or receipt.get("process_protection") != expected:
                raise RuntimeError("New backup did not prove its own process protection")
            if command(query).stdout != before:
                raise RuntimeError("Source application identity/state changed during upgrade")
            store.write_json("backup-privacy-acceptance.json", {"receipt": receipt, "source_containers_unchanged": True,
                             "timer_restored_to_previous_state": was_active, "no_application_changes": True})
        except BaseException as error:
            for name, source in old.items():
                atomic_source(TARGET / name, source, 0o644)
            atomic_source(UNIT, old_unit, 0o644)
            command(["systemctl", "daemon-reload"])
            store.write_json("backup-privacy-upgrade-failure.json", {"error_type": type(error).__name__, "old_sources_restored": True})
            raise
        finally:
            if was_active:
                command(["systemctl", "start", TIMER])
    print(json.dumps({"backup_healthy": True, "process_protection_verified": True, "source_containers_unchanged": True,
                      "timer_restored": was_active, "files": receipt.get("files")}))


if __name__ == "__main__":
    main()
