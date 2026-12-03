"""Read running downloader metadata and save a private NAS preparation record.

Run on the existing Docker host as its authorised Docker-group user, with JSON
on stdin. This does not read environment secrets, API passwords, torrent payloads
or session contents and never stops, starts or changes a container. The supplied
NAS helper pins the actual network filesystem before publishing the inventory.
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import stat
import subprocess
import sys


def command(arguments):
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError("Downloader metadata inspection failed")
    return result.stdout


def filesystem(path):
    """No mount options: those can carry credential-file names or credentials."""
    result = subprocess.run(
        ["findmnt", "-J", "-T", path, "-o", "TARGET,SOURCE,FSTYPE"],
        capture_output=True, text=True, timeout=15)
    return json.loads(result.stdout).get("filesystems", []) if not result.returncode else []


def state_metadata(path):
    root = Path(path)
    record = {"source": path, "filesystem": filesystem(path), "files": []}
    try:
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode):
            record["unavailable"] = True
            return record
        record.update(uid=info.st_uid, gid=info.st_gid, mode=stat.S_IMODE(info.st_mode))
        for base, directories, names in os.walk(root, followlinks=False):
            directories[:] = [name for name in directories
                              if not Path(base, name).is_symlink()]
            for name in names:
                item = Path(base, name)
                item_info = item.lstat()
                record["files"].append({
                    "name": item.relative_to(root).as_posix(),
                    "bytes": item_info.st_size,
                    "mtime_ns": item_info.st_mtime_ns,
                    "uid": item_info.st_uid, "gid": item_info.st_gid,
                    "mode": stat.S_IMODE(item_info.st_mode),
                    "regular": stat.S_ISREG(item_info.st_mode),
                    "symlink": stat.S_ISLNK(item_info.st_mode),
                })
                if len(record["files"]) > 20000:
                    raise RuntimeError("Downloader state inventory is unexpectedly large")
    except PermissionError:
        record["permission_denied"] = True
    return record


def inspect():
    identifiers = command(["docker", "ps", "-q"]).split()
    if not identifiers:
        raise RuntimeError("No running Docker applications")
    running = json.loads(command(["docker", "inspect", *identifiers]))
    selected = [item for item in running
                if item["Name"].lstrip("/").startswith("torrent-desk-")]
    if not selected:
        raise RuntimeError("Running downloader project was not found")
    records, states = [], {}
    allowed_environment = {"VPN_SERVICE_PROVIDER", "VPN_TYPE", "OPENVPN_PROTOCOL",
                           "SERVER_CATEGORIES", "QBT_WEBUI_PORT", "QBT_TORRENTING_PORT",
                           "PUID", "PGID", "TZ", "UMASK"}
    for item in selected:
        config = item["Config"]
        labels = config.get("Labels") or {}
        image = json.loads(command(["docker", "image", "inspect", item["Image"]]))[0]
        environment = dict(value.split("=", 1) for value in config.get("Env", []) if "=" in value)
        mounts = [{key: mount.get(key) for key in
                   ("Type", "Source", "Destination", "RW", "Propagation")}
                  for mount in item.get("Mounts", [])]
        record = {
            "name": item["Name"].lstrip("/"), "id": item["Id"],
            "image": config["Image"], "image_id": item["Image"],
            "image_digests": image.get("RepoDigests", []),
            "architecture": image.get("Architecture"),
            "state": {key: item["State"].get(key) for key in ("Status", "Running", "StartedAt")},
            "health": item["State"].get("Health", {}).get("Status"),
            "network_mode": item["HostConfig"].get("NetworkMode"),
            "networks": list(item["NetworkSettings"].get("Networks", {})),
            "ports": item["NetworkSettings"].get("Ports"),
            "mounts": mounts,
            "cap_add": item["HostConfig"].get("CapAdd"),
            "devices": [{key: value.get(key) for key in ("PathOnHost", "PathInContainer", "CgroupPermissions")}
                        for value in item["HostConfig"].get("Devices") or []],
            "user": config.get("User"),
            "restart_policy": item["HostConfig"].get("RestartPolicy"),
            "stop_timeout": config.get("StopTimeout"),
            "compose": {key.removeprefix("com.docker.compose."): value for key, value in labels.items()
                        if key in {"com.docker.compose.project", "com.docker.compose.service",
                                   "com.docker.compose.project.working_dir",
                                   "com.docker.compose.project.config_files",
                                   "com.docker.compose.depends_on"}},
            "environment_keys": sorted(environment),
            "nonsecret_environment": {key: value for key, value in environment.items()
                                      if key in allowed_environment},
        }
        records.append(record)
        for mount in mounts:
            if mount["Destination"] in {"/config", "/state"} and mount["RW"]:
                states[mount["Source"]] = state_metadata(mount["Source"])
            elif mount["Destination"] == "/downloads":
                record["downloads_filesystem"] = filesystem(mount["Source"])
    return {"containers": records, "state_roots": list(states.values()),
            "running_docker_total": len(running)}


def main():
    request = json.load(sys.stdin)
    result = inspect()
    result["created_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    helper = {"__name__": "nas_destination"}
    exec(request["nas_helper"], helper)
    descriptor = helper["open_destination"](request["nas_root"],
                    ["review", "infrastructure", "qbittorrent"])
    try:
        helper["atomic_write"](descriptor, "migration-inspection.json",
                               [json.dumps(result, indent=2).encode()])
    finally:
        os.close(descriptor)
    qbit = [item for item in result["containers"] if item["name"].endswith("-qbittorrent")]
    vpn = [item for item in result["containers"] if item["name"].endswith("-vpn")]
    maintenance = [item for item in result["containers"] if item["name"].endswith("-maintenance")]
    if len(qbit) != 1 or len(vpn) != 1 or len(maintenance) != 1:
        raise RuntimeError("Downloader topology requires manual review")
    dependency = "container:" + vpn[0]["id"]
    print(json.dumps({
        "inspected_running_containers": len(result["containers"]),
        "running_docker_total": result["running_docker_total"],
        "vpn_healthy": vpn[0]["health"] == "healthy",
        "qbit_shares_vpn_namespace": qbit[0]["network_mode"] == dependency,
        "maintenance_shares_vpn_namespace": maintenance[0]["network_mode"] == dependency,
        "state_roots": len(result["state_roots"]),
        "state_files": sum(len(item["files"]) for item in result["state_roots"]),
        "state_inventory_readable": not any(item.get("permission_denied") or item.get("unavailable")
                                             for item in result["state_roots"]),
        "sqlite_named_files": sum(Path(item["name"]).suffix in {".sqlite", ".sqlite3", ".db"}
                                  for root in result["state_roots"] for item in root["files"]),
        "evidence": "review/infrastructure/qbittorrent/migration-inspection.json",
    }))


if __name__ == "__main__":
    main()
