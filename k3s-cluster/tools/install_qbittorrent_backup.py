"""Install state-only recurring snapshots for the existing Docker downloader.

Root JSON stdin supplies reviewed source modules and the existing NAS root.
No downloader/VPN start, stop, settings change, credentials read or mount change.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


SOURCE_NAMES = {"backup_k3s.py", "service_migration_backup.py", "service_state.py",
                "qbittorrent_state.py"}


def run(arguments, timeout=40):
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError("Downloader backup prerequisite failed")
    return result.stdout


def private_file(path, payload, mode=0o600):
    path = Path(path)
    if path.is_symlink():
        raise ValueError("Refusing symlink at backup installation path")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    with os.fdopen(descriptor, "w") as destination:
        os.fchmod(destination.fileno(), mode)
        destination.write(payload)
        destination.flush(); os.fsync(destination.fileno())


def main():
    request = json.load(sys.stdin)
    if os.geteuid() != 0 or set(request["sources"]) != SOURCE_NAMES:
        raise ValueError("Expected root and the reviewed state-backup modules")
    target = Path("/usr/local/libexec/homelab-downloader")
    config_root = Path("/etc/homelab-services")
    config_path = config_root / "qbittorrent-backup.json"
    unit_path = Path("/etc/systemd/system/homelab-qbittorrent-backup.service")
    timer_path = unit_path.with_suffix(".timer")
    if any(path.exists() or path.is_symlink() for path in (config_path, unit_path, timer_path)):
        raise ValueError("An existing downloader backup installation requires explicit review")
    names = ["torrent-desk-qbittorrent", "torrent-desk-maintenance"]
    initial = json.loads(run(["docker", "inspect", *names]))
    if len(initial) != 2 or not all(item["State"]["Running"] for item in initial):
        raise RuntimeError("Expected downloader and maintenance owner are not running")
    roots = {}
    for item, destination, prefix in zip(initial, ("/config", "/state"), ("config", "state")):
        mounts = [mount for mount in item["Mounts"]
                  if mount["Destination"] == destination and mount["RW"]]
        if len(mounts) != 1:
            raise ValueError("Downloader state mount does not match the inspected topology")
        roots[prefix] = mounts[0]["Source"]
    target.mkdir(mode=0o755, parents=True, exist_ok=True)
    config_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.resolve() != target or config_root.resolve() != config_root:
        raise ValueError("Backup installation directories must not be symlinks")
    for name, source in request["sources"].items():
        compile(source, name, "exec")
        private_file(target / name, source, 0o644)
    sys.path.insert(0, str(target))
    from service_state import NASStore, require_local_directory
    for path in roots.values():
        require_local_directory(path)
    settings = {"schema_version": 1, "owner_generation": "docker-source-1",
                "source_containers": names, "state_roots": roots,
                "nas_root": request["nas_root"],
                "relative_directory": "review/infrastructure/qbittorrent/backups"}
    with NASStore(settings["nas_root"], "review/infrastructure/qbittorrent") as store:
        store.write_json("backup-installation.json", {"settings": settings,
                         "former_container_ids": [item["Id"] for item in initial],
                         "interval_minutes": 15, "state_only": True})
    # Create/verify the exact network-backed destination before a systemd bind.
    with NASStore(settings["nas_root"], settings["relative_directory"]):
        pass
    private_file(config_path, json.dumps(settings, indent=2) + "\n")
    state_destination = str(Path(settings["nas_root"]) / settings["relative_directory"])
    if any(char in state_destination for char in "\n\r\x00% "):
        raise ValueError("State backup unit requires a simple absolute NAS path")
    unit = f'''[Unit]
Description=Private qBittorrent state snapshot to NAS
After=network-online.target docker.service
RequiresMountsFor={state_destination}

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 {target}/qbittorrent_state.py {config_path}
ExecStopPost=/usr/bin/python3 {target}/qbittorrent_state.py --finish
User=root
UMask=0077
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=180
MemorySwapMax=0
MemoryMax=2G
LimitCORE=0
StandardOutput=null
StandardError=null
RuntimeDirectory=homelab-services
RuntimeDirectoryMode=0755
RuntimeDirectoryPreserve=yes
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths={state_destination} /run/homelab-services
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes
'''
    timer = '''[Unit]
Description=Snapshot downloader state every fifteen minutes

[Timer]
OnBootSec=3min
OnCalendar=*-*-* *:00/15:00
Persistent=yes
RandomizedDelaySec=30
Unit=homelab-qbittorrent-backup.service

[Install]
WantedBy=timers.target
'''
    private_file(unit_path, unit, 0o644)
    private_file(timer_path, timer, 0o644)
    run(["systemd-analyze", "verify", str(unit_path), str(timer_path)])
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "start", unit_path.name], timeout=195)
    run(["systemctl", "enable", "--now", timer_path.name])
    final = json.loads(run(["docker", "inspect", *names]))
    if [item["Id"] for item in initial] != [item["Id"] for item in final] or not all(item["State"]["Running"] for item in final):
        raise RuntimeError("Source downloader ownership changed during backup installation")
    status = json.loads(Path("/run/homelab-services/qbittorrent-backup.json").read_text())
    print(json.dumps({"backup_healthy": status["healthy"], "files": status.get("files"),
                      "timer_active": run(["systemctl", "is-active", timer_path.name]).strip() == "active",
                      "source_containers_unchanged": True, "state_only": True,
                      "consistency": "live-best-effort"}))


if __name__ == "__main__":
    main()
