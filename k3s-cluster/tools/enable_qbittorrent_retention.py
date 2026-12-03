"""Enable shared bounded retention for verified qBittorrent NAS state pairs.

Only this service's owned backup folder is inspected. Existing pairs are verified
and tagged before retention is allowed; the first migration baseline is pinned.
Live downloader/VPN processes, downloaded files and other services are untouched.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

request = json.load(sys.stdin)
assert os.geteuid() == 0
settings = json.loads(Path("/etc/homelab-services/qbittorrent-backup.json").read_text())
assert settings["relative_directory"] == "review/infrastructure/qbittorrent/backups"
target = Path("/usr/local/libexec/homelab-downloader")
changed = ("service_state.py", "qbittorrent_state.py")
sources = {name: request["sources"][name] for name in changed}
for name, source in sources.items():compile(source, name, "exec")
previous = {name: (target / name).read_text() for name in changed}

def run(arguments, timeout=30):
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout)
    if result.returncode:raise RuntimeError("Downloader retention maintenance operation failed")
    return result.stdout

def publish(name, source):
    destination = target / name
    temporary = target / ("." + name + ".new")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(descriptor, "w") as output:
        output.write(source); output.flush(); os.fsync(output.fileno())
    os.replace(temporary, destination)

timer = "homelab-qbittorrent-backup.timer"
unit = "homelab-qbittorrent-backup.service"
was_active = subprocess.run(["systemctl", "is-active", "--quiet", timer]).returncode == 0
assert was_active
before = run(["docker", "inspect", "--format", "{{.Id}} {{.State.Running}}", *settings["source_containers"]])
assert all(line.endswith(" true") for line in before.splitlines())
run(["systemctl", "stop", timer])
installed = False
try:
    deadline = time.monotonic() + 200
    while run(["systemctl", "show", unit, "-p", "ActiveState", "--value"]).strip() in {"activating", "active", "reloading"}:
        if time.monotonic() > deadline:raise RuntimeError("An existing backup is still active")
        time.sleep(1)
    for name, source in sources.items():publish(name, source)
    sys.path.insert(0, str(target))
    from service_state import NASStore, prune_archives
    with NASStore(settings["nas_root"], settings["relative_directory"]) as store:
        names = set(os.listdir(store.fd))
        manifests = sorted(name for name in names if name.startswith("state-") and name.endswith(".json"))
        if not manifests:raise RuntimeError("No verified source baseline exists")
        records = {}
        for name in manifests:
            record = store.read_json(name)
            archive = name[:-5] + ".tar.gz"
            assert record.get("service") in {None, "qbittorrent"}
            assert record["schema_version"] == 1 and record["archive"] == archive
            assert re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", record["owner_generation"])
            assert re.fullmatch(r"[a-f0-9]{64}", record["archive_sha256"])
            assert record["files"] and all(item["name"].startswith(("config/", "state/")) and ".." not in Path(item["name"]).parts for item in record["files"])
            descriptor = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=store.fd)
            with os.fdopen(descriptor, "rb") as stream:
                assert stat.S_ISREG(os.fstat(stream.fileno()).st_mode)
                assert hashlib.file_digest(stream, "sha256").hexdigest() == record["archive_sha256"]
            records[name] = record
        expected = set(records) | {record["archive"] for record in records.values()}
        assert {name for name in names if name.startswith("state-")} == expected
        pointers = {}
        for name in names:
            if name.startswith("latest-") and name.endswith(".json"):
                record = store.read_json(name)
                manifest = record["archive"][:-7] + ".json"
                assert manifest in records and record == records[manifest]
                pointers[name] = manifest
        protected = {"service": "qbittorrent", "manifests": []}
        if "retention-protected.json" in names:
            protected = store.read_json("retention-protected.json")
            assert protected["service"] == "qbittorrent" and all(name in records for name in protected["manifests"])
        baseline = min(records, key=lambda name: records[name]["created_at"])
        protected["manifests"] = sorted(set(protected["manifests"]) | {baseline})
        store.write_json("retention-normalization-before.json", {"manifests": records, "pointers": pointers,
                                                                 "protected_after": protected})
        for name, record in records.items():
            if record.get("service") != "qbittorrent":
                record["service"] = "qbittorrent"
                store.write_json(name, record)
        for name, manifest in pointers.items():store.write_json(name, records[manifest])
        store.write_json("retention-protected.json", protected)
        # CIFS can finish invalidating metadata after a batch of atomic manifest
        # renames. Keep the guard unchanged and retry only its no-deletion race
        # rejection; the backup timer is paused throughout this bounded window.
        for attempt in range(4):
            time.sleep(1)
            try:
                retention = prune_archives(store, "qbittorrent")
                break
            except RuntimeError as error:
                trace = error.__traceback__
                while trace and trace.tb_frame.f_code.co_name != "prune_archives":trace = trace.tb_next
                if trace and "fingerprints" in trace.tb_frame.f_locals:
                    context = trace.tb_frame.f_locals
                    differences = {name: {"before": values, "after": context["regular"](name)}
                                   for name, values in context["fingerprints"].items()
                                   if context["regular"](name) != values}
                    store.write_json("retention-race-diagnosis.json", differences)
                if str(error) != "State pair changed during retention validation" or attempt == 3:
                    raise
    installed = True
except BaseException:
    for name, source in previous.items():publish(name, source)
    raise
finally:
    if was_active:run(["systemctl", "start", timer])
assert installed
run(["systemctl", "start", unit], timeout=200)
after = run(["docker", "inspect", "--format", "{{.Id}} {{.State.Running}}", *settings["source_containers"]])
assert before == after
receipt = json.loads(Path("/run/homelab-services/qbittorrent-backup.json").read_text())
assert receipt["healthy"] and receipt["retention_healthy"]
print(json.dumps({"backup_healthy": True, "retention_healthy": True, "files": receipt["files"],
                  "verified_prior_pairs": len(records), "protected_baselines": len(protected["manifests"]),
                  "kept_pairs": receipt["retained_pairs"], "initial_removed_pairs": retention["removed_pairs"],
                  "source_containers_unchanged": True, "timer_active": True}))
