"""Recurring private state snapshots for one inspected running downloader owner.

This is a best-effort live session copy, not an atomic qBittorrent transaction.
It never reads API/VPN secret files, stops a downloader, deletes downloaded files
or starts a replacement. NAS errors retain the previous successful generation.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

from service_migration_backup import stable_bytes, sqlite_snapshot
from service_state import NASStore, prune_archives, require_local_directory


EXCLUDED = {"logs", "__pycache__"}


def inventory(roots):
    result = {}
    for prefix, root in roots.items():
        root = Path(root)
        if prefix not in {"config", "state"} or root.is_symlink() or not root.is_dir():
            raise ValueError("Unsupported downloader state root")
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root)
            if any(part in EXCLUDED for part in relative.parts):
                continue
            if path.is_symlink():
                raise ValueError("Downloader state contains a symlink")
            info = path.stat()
            if stat.S_ISDIR(info.st_mode):
                continue
            if stat.S_ISSOCK(info.st_mode):
                # qBittorrent's live IPC socket belongs to the running process,
                # not to a restored session. Never archive or follow its target.
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("Downloader state contains a special file")
            if path.name.endswith(("-wal", "-shm", "-journal")):
                # Standalone database snapshots incorporate committed WAL state.
                # Sidecars must never overwrite the resulting standalone database.
                continue
            result[f"{prefix}/{relative.as_posix()}"] = (path, info.st_ino,
                      info.st_size, info.st_mtime_ns, stat.S_IMODE(info.st_mode))
    if len(result) > 20000 or sum(item[2] for item in result.values()) > 512 * 1024 * 1024:
        raise ValueError("Downloader state exceeds the bounded snapshot size")
    return result


def snapshot_entries(roots, attempts=3):
    """Retry concurrent file-set changes; retain an explicit live-copy caveat."""
    for attempt in range(attempts):
        before = inventory(roots)
        entries = []
        try:
            for name, (path, _, _, _, mode) in before.items():
                payload = stable_bytes(path)
                if payload.startswith(b"SQLite format 3\x00"):
                    payload = sqlite_snapshot(path)
                entries.append((name, payload, mode))
            if before == inventory(roots):
                return entries
        except (FileNotFoundError, RuntimeError):
            if attempt + 1 == attempts:
                raise
        if attempt + 1 < attempts:
            time.sleep(0.2)
    raise RuntimeError("Downloader state file set changed during snapshot")


def validate(settings):
    if set(settings["state_roots"]) != {"config", "state"}:
        raise ValueError("Both downloader and maintenance state are required")
    generation = settings["owner_generation"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", generation):
        raise ValueError("Invalid downloader owner generation")
    names = settings["source_containers"]
    if len(names) != 2 or len(set(names)) != 2 or any(not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", name) for name in names):
        raise ValueError("Two inspected source container names are required")
    if settings.get("backend", "docker") not in {"docker", "cri"}:
        raise ValueError("Unknown downloader owner backend")
    if settings.get("backend") == "cri":
        if settings.get("namespace") != "homelab-downloads" or not re.fullmatch(r"[a-f0-9]{64}", settings.get("machine_id_sha256", "")):
            raise ValueError("CRI backups require explicit namespace and machine ownership")
    return settings


def owner_running(settings):
    if settings.get("backend") == "cri":
        result = subprocess.run(["k3s", "crictl", "ps", "-o", "json"],
                                capture_output=True, text=True, timeout=20)
        if result.returncode:
            return False
        candidates = [item for item in json.loads(result.stdout)["containers"]
                      if item.get("labels", {}).get("io.kubernetes.pod.namespace") == settings["namespace"]
                      and item.get("metadata", {}).get("name") in {"qbittorrent", "maintenance"}]
        return (len(candidates) == 2 and {item["metadata"]["name"] for item in candidates} == {"qbittorrent", "maintenance"}
                and all(item.get("state") == "CONTAINER_RUNNING" for item in candidates)
                and len({item.get("podSandboxId") for item in candidates}) == 1
                and all(item.get("podSandboxId") for item in candidates))
    # Inspect just the State boolean, not container credentials or API tokens.
    result = subprocess.run(["docker", "inspect", "--format", "{{.State.Running}}",
                             *settings["source_containers"]],
                            capture_output=True, text=True, timeout=15)
    return result.returncode == 0 and result.stdout.split() == ["true", "true"]


def check_store_owner(settings, store):
    if settings.get("backend") != "cri" and not settings.get("owner_record_required"):
        return
    expected = {key: settings[key] for key in ("node", "owner_generation", "machine_id_sha256")}
    expected["backend"] = settings.get("backend", "docker")
    if hashlib.sha256(Path("/etc/machine-id").read_bytes()).hexdigest() != settings["machine_id_sha256"]:
        raise RuntimeError("Downloader backup settings belong to another machine")
    owner = store.read_json("owner.json")
    if any(owner.get(key) != value for key, value in expected.items()):
        raise RuntimeError("Downloader NAS owner generation changed")


def source_stopped(container_ids):
    if len(container_ids) != 5 or len(set(container_ids)) != 5 or any(not re.fullmatch(r"[a-f0-9]{64}", value) for value in container_ids):
        raise ValueError("Exactly five known source IDs are required")
    result = subprocess.run(["docker", "inspect", "--format",
                             "{{.Id}} {{.State.Running}} {{.State.Pid}} {{.HostConfig.RestartPolicy.Name}}", *container_ids],
                             capture_output=True, text=True, timeout=20)
    rows = [line.split() for line in result.stdout.splitlines()]
    return result.returncode == 0 and len(rows) == 5 and {row[0] for row in rows} == set(container_ids) and all(
        len(row) == 4 and row[1:] == ["false", "0", "no"] for row in rows)


def publish_snapshot(settings, entries, store, *, consistency, protect=False):
    timestamp = datetime.datetime.now(datetime.timezone.utc)
    name = "state-" + settings["owner_generation"] + "-" + timestamp.strftime("%Y%m%dT%H%M%S%fZ")
    archive = store.archive(name + ".tar.gz", entries)
    record = {"schema_version": 1, "service": "qbittorrent", "created_at": timestamp.isoformat(),
              "owner_generation": settings["owner_generation"], "consistency": consistency,
              "recheck_may_be_required": consistency != "stopped-source-verified", "downloads_included": False, **archive}
    store.write_json(name + ".json", record)
    store.write_json("latest-" + settings["owner_generation"] + ".json", record)
    if protect:
        try:protected = store.read_json("retention-protected.json")
        except FileNotFoundError:protected = {"service": "qbittorrent", "manifests": []}
        if protected.get("service") != "qbittorrent":raise ValueError("Foreign baseline protection")
        protected["manifests"] = sorted(set(protected["manifests"]) | {name + ".json"})
        store.write_json("retention-protected.json", protected)
    retention = prune_archives(store, "qbittorrent")
    return {"healthy": True, "timestamp": int(timestamp.timestamp()), "files": len(entries),
            "consistency": consistency, "manifest": name + ".json",
            "retention_healthy": retention["healthy"], "retained_pairs": retention["kept_pairs"]}


def snapshot(settings):
    validate(settings)
    roots = {name: require_local_directory(path)
             for name, path in settings["state_roots"].items()}
    if not owner_running(settings):
        raise RuntimeError("Configured downloader owner is not running")
    with NASStore(settings["nas_root"], settings["relative_directory"]) as store:
        check_store_owner(settings, store)
        entries = snapshot_entries(roots)
        if not owner_running(settings):
            raise RuntimeError("Downloader ownership changed during snapshot")
        check_store_owner(settings, store)
        return publish_snapshot(settings, entries, store, consistency="live-best-effort")


def stopped_snapshot(settings, container_ids):
    """Only after the five exact source PIDs are zero and restart policies off.

    Controller must first prove the candidate is scaled to zero/no CRI process.
    The backup timer must be paused for this cooperative manual state operation.
    """
    validate(settings)
    if settings.get("backend", "docker") != "docker" or not source_stopped(container_ids):
        raise RuntimeError("Former downloader stop proof is incomplete")
    roots = {name: require_local_directory(path) for name, path in settings["state_roots"].items()}
    with NASStore(settings["nas_root"], settings["relative_directory"]) as store:
        entries = snapshot_entries(roots)
        if not source_stopped(container_ids):
            raise RuntimeError("Former downloader restarted during final snapshot")
        return publish_snapshot(settings, entries, store, consistency="stopped-source-verified", protect=True)


def operational_receipt(result):
    directory = Path("/run/homelab-services")
    directory.mkdir(mode=0o755, exist_ok=True)
    target = directory / "qbittorrent-backup.json"
    pending = directory / ".qbittorrent-backup.pending"
    descriptor = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with os.fdopen(descriptor, "w") as output:
        # Operational counts/status only; the unprivileged shared exporter must
        # read this even though the backup unit deliberately uses UMask=0077.
        os.fchmod(output.fileno(), 0o644)
        json.dump(result, output)
        output.flush(); os.fsync(output.fileno())
    os.replace(pending, target)


def protect_process():
    """Disable ordinary and piped-handler core dumps before private state."""
    if not sys.platform.startswith("linux"):
        raise RuntimeError("Downloader backup protection requires Linux")
    import ctypes
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    libc = ctypes.CDLL(None)
    if libc.prctl(4, 0, 0, 0, 0) != 0 or libc.prctl(3, 0, 0, 0, 0) != 0:
        raise RuntimeError("Downloader backup must be non-dumpable")
    if resource.getrlimit(resource.RLIMIT_CORE) != (0, 0):
        raise RuntimeError("Downloader backup core limit was not applied")
    return {"dumpable": 0, "core_soft": 0, "core_hard": 0}


def own_swap_limits():
    lines = Path("/proc/self/cgroup").read_text().splitlines()
    relative = next(line.split(":", 2)[2] for line in lines if line.startswith("0::"))
    if not relative.startswith("/") or ".." in Path(relative).parts:
        raise RuntimeError("Unexpected backup cgroup path")
    root = Path("/sys/fs/cgroup") / relative.lstrip("/")
    return {"memory_swap_max": (root / "memory.swap.max").read_text().strip(),
            "memory_swap_current": (root / "memory.swap.current").read_text().strip()}


def protect_backup_process():
    protection = protect_process()
    swap = own_swap_limits()
    if swap != {"memory_swap_max": "0", "memory_swap_current": "0"}:
        raise RuntimeError("Downloader backup requires zero allowed and current swap")
    return {**protection, **swap}


def main():
    if sys.argv[1:] == ["--finish"]:
        # This hook reads no settings or application state. It also runs when
        # timeout/OOM prevented the main interpreter from reporting its failure.
        if os.geteuid() != 0:
            raise SystemExit("Backup supervisor hook requires root")
        result = os.environ.get("SERVICE_RESULT", "unknown")
        if result != "success":
            result = result if re.fullmatch(r"[a-z-]+", result) else "unknown"
            operational_receipt({"healthy": False, "timestamp": int(time.time()),
                                 "error_type": "SupervisedFailure", "service_result": result})
        return
    try:
        protection = protect_backup_process()
        if os.geteuid() != 0:
            raise RuntimeError("Downloader backup requires root")
        if len(sys.argv) != 2:
            raise ValueError("Expected a root-private backup settings file")
        source = Path(sys.argv[1])
        info = source.stat()
        if (not source.is_absolute() or source.resolve(strict=True) != source or not stat.S_ISREG(info.st_mode)
                or info.st_uid != 0 or info.st_mode & 0o077):
            raise RuntimeError("Backup settings must be an absolute root-private regular file")
        settings = json.loads(source.read_text())
        result = snapshot(settings)
        result["process_protection"] = protection
        operational_receipt(result)
        print(json.dumps(result))
    except Exception as error:
        # File paths and library/queue names never enter journal output.
        failure = {"healthy": False, "timestamp": int(time.time()),
                   "error_type": type(error).__name__}
        operational_receipt(failure)
        print(json.dumps(failure))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
