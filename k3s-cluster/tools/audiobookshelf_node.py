"""Single-owner Audiobookshelf manifests and consistent NAS state snapshots.

No API credentials are read or reused. A node move is an explicit controlled
handover after the former process is confirmed stopped, never lease expiry alone.
Live SQLite stays on local disk; complete state snapshots remain on guarded NAS.
"""

from __future__ import annotations

import datetime
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
import uuid

from service_migration_backup import files_under, sqlite_snapshot, stable_bytes
from service_state import NASStore, require_local_directory, prune_archives


def validate(config):
    if config.get("service") != "audiobookshelf" or not re.fullmatch(r"[a-z0-9-]+", config["node"]):
        raise ValueError("Invalid Audiobookshelf owner")
    if not re.fullmatch(r"[a-f0-9]{32}", config["generation"]):
        raise ValueError("An explicit owner generation is required")
    for field in ("config_path", "metadata_path"):
        path = Path(config[field])
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("Application state paths must be absolute")
    database = Path(config["database_relative_path"])
    if (database.is_absolute() or ".." in database.parts or "\\" in str(database)
            or not re.fullmatch(r"[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*", str(database))):
        raise ValueError("Database must stay in local config")
    return config


def snapshot(config, store, *, require_owner=True):
    config = validate(config)
    expected = {"node": config["node"], "generation": config["generation"]}
    if require_owner:
        owner = store.read_json("owner.json")
        if any(owner.get(key) != value for key, value in expected.items()):
            return {"status": "inactive_owner_skipped"}
    config_path = require_local_directory(config["config_path"])
    metadata_path = require_local_directory(config["metadata_path"])
    database = config_path / config["database_relative_path"]
    if database.resolve(strict=True) != database:
        raise ValueError("Database path must not be a symlink")
    started = datetime.datetime.now(datetime.timezone.utc).isoformat()
    payload = sqlite_snapshot(database)

    def entries():
        yield "config/" + database.relative_to(config_path).as_posix(), payload, 0o600
        for path in sorted(config_path.rglob("*")):
            if not path.is_file() or path == database or path.name in (database.name + "-wal", database.name + "-shm"):
                continue
            if path.is_symlink():
                raise ValueError("Config backup contains a symlink")
            yield "config/" + path.relative_to(config_path).as_posix(), stable_bytes(path), path.stat().st_mode
        for name in ("items", "authors"):
            directory = metadata_path / name
            if directory.exists():
                yield from files_under(directory, "metadata/" + name)

    identifier = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex
    receipt = store.archive("state-" + identifier + ".tar.gz", entries())
    receipt.update({"service": "audiobookshelf", **expected, "started_at": started,
                    "finished_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    "database": "consistent SQLite online backup; standalone integrity-checked snapshot",
                    "metadata": "per-file stable copies after database snapshot; not one atomic app transaction",
                    "original_media_included": False})
    manifest_name = "state-" + identifier + ".json"
    store.write_json(manifest_name, receipt)
    if not require_owner or all(store.read_json("owner.json").get(key) == value for key, value in expected.items()):
        store.write_json("latest-" + config["generation"] + ".json", {"manifest": manifest_name, "finished_at": receipt["finished_at"]})
    retention = prune_archives(store, "audiobookshelf")
    return {"status": "backup_complete", "manifest": manifest_name, "file_count": len(receipt["files"]),
            "retention": retention}


def manifest(config, *, replicas=0):
    validate(config)
    if replicas not in (0, 1):
        raise ValueError("Audiobookshelf permits only one active writer")
    for image in (config["image"], config["guard_image"]):
        if not re.fullmatch(r"[a-z0-9./:_-]+(?:@sha256:[a-f0-9]{64}|:k3s-[a-f0-9]{12,64})", image):
            raise ValueError("Use immutable preloaded code images")
    namespace = "audiobookshelf"
    label = {"app.kubernetes.io/name": "audiobookshelf"}
    if any(not ipaddress.ip_network(cidr, strict=True).is_private or ipaddress.ip_network(cidr, strict=True).prefixlen == 0 for cidr in config["client_cidrs"]):
        raise ValueError("Only explicit private client networks are accepted")
    volumes = [
        {"name": "config", "hostPath": {"path": config["config_path"], "type": "Directory"}},
        {"name": "metadata", "hostPath": {"path": config["metadata_path"], "type": "Directory"}},
        {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "128Mi"}},
    ]
    mounts = [{"name": "config", "mountPath": "/config"}, {"name": "metadata", "mountPath": "/metadata"}, {"name": "tmp", "mountPath": "/tmp"}]
    media_paths = []
    for index, media in enumerate(config["media"]):
        host, target = Path(media["host_path"]), Path(media["container_path"])
        if not host.is_absolute() or ".." in host.parts or not target.is_absolute() or ".." in target.parts or str(target) in ("/", "/config", "/metadata", "/tmp"):
            raise ValueError("Invalid NAS media path")
        volumes.append({"name": "media-" + str(index), "hostPath": {"path": str(host), "type": "Directory"}})
        mounts.append({"name": "media-" + str(index), "mountPath": str(target), "readOnly": True, "mountPropagation": "HostToContainer"})
        media_paths.append(str(target))
    if not media_paths:
        raise ValueError("NAS media mounts are required")
    guard = (
        "from healthdb.runtime_guard import protect_process; protect_process(); "
        "import os,pathlib,ctypes,sqlite3; from healthdb.storage import _is_network_filesystem; "
        "assert pathlib.Path('/sys/fs/cgroup/memory.swap.max').read_text().strip()=='0'; "
        "paths=" + repr(media_paths) + "; "
        "assert all(_is_network_filesystem(pathlib.Path(p)) and os.statvfs(p).f_flag&os.ST_RDONLY for p in paths); "
        "assert not _is_network_filesystem(pathlib.Path('/config')); "
        "assert os.access('/config',os.W_OK) and os.access('/metadata',os.W_OK); "
        "db=sqlite3.connect('file:/config/" + config["database_relative_path"] + "?mode=ro',uri=True); "
        "assert db.execute('PRAGMA quick_check').fetchone()==('ok',); db.close()"
    )
    # Image-provided tini/node argv contains code only. App output is suppressed;
    # operational availability and backup receipts provide monitoring signals.
    argv = config["application_argv"]
    if not isinstance(argv, list) or not argv or any(not isinstance(arg, str) or "\n" in arg for arg in argv):
        raise ValueError("Invalid pinned application command")
    environment = config.get("environment", {})
    if set(environment) - {"TZ", "PORT", "HOST", "CONFIG_PATH", "METADATA_PATH", "ROUTER_BASE_PATH", "LOG_LEVEL", "BACKUP_PATH"}:
        raise ValueError("Only noncredential application environment settings are accepted")
    if any(not isinstance(value, str) or "\n" in value for value in environment.values()):
        raise ValueError("Invalid application setting")
    env = {**environment, "PORT": "8080", "HOST": "0.0.0.0", "CONFIG_PATH": "/config", "METADATA_PATH": "/metadata"}
    deployment = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "audiobookshelf", "namespace": namespace}, "spec": {
        "replicas": replicas, "strategy": {"type": "Recreate"}, "revisionHistoryLimit": 2,
        "selector": {"matchLabels": label}, "template": {"metadata": {"labels": label, "annotations": {"homelab.local/owner-generation": config["generation"]}}, "spec": {
            "automountServiceAccountToken": False, "enableServiceLinks": False,
            "nodeSelector": {"homelab.local/workloads": "enabled", "kubernetes.io/hostname": config["node"]},
            "securityContext": {"runAsNonRoot": True, "runAsUser": 1000, "runAsGroup": 1000, "fsGroup": 1000, "seccompProfile": {"type": "RuntimeDefault"}},
            "terminationGracePeriodSeconds": 30,
            "initContainers": [{"name": "storage-guard", "image": config["guard_image"], "imagePullPolicy": "Never", "command": ["sh", "-c", 'exec python -c "$1" >/dev/null 2>&1', "guard", guard], "volumeMounts": mounts,
                "securityContext": {"readOnlyRootFilesystem": True, "allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}, "resources": {"requests": {"cpu": "20m", "memory": "32Mi"}, "limits": {"cpu": "500m", "memory": "256Mi"}}}],
            "containers": [{"name": "server", "image": config["image"], "imagePullPolicy": "Never", "command": ["/bin/sh", "-c", 'ulimit -c 0; exec "$@" >/dev/null 2>&1', "server", *argv],
                "env": [{"name": key, "value": value} for key, value in sorted(env.items())], "ports": [{"name": "http", "containerPort": 8080}], "volumeMounts": mounts,
                "securityContext": {"readOnlyRootFilesystem": True, "allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
                "resources": {"requests": {"cpu": "250m", "memory": "256Mi"}, "limits": {"cpu": "2", "memory": "1Gi"}},
                "startupProbe": {"httpGet": {"path": "/ping", "port": "http"}, "periodSeconds": 2, "failureThreshold": 60},
                "readinessProbe": {"httpGet": {"path": "/ping", "port": "http"}, "periodSeconds": 5, "failureThreshold": 2},
                "livenessProbe": {"tcpSocket": {"port": "http"}, "periodSeconds": 30, "failureThreshold": 3}}],
            "volumes": volumes,
        }}}}
    policy = {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {"name": "audiobookshelf", "namespace": namespace}, "spec": {
        "podSelector": {"matchLabels": label}, "policyTypes": ["Ingress", "Egress"],
        "ingress": [{"from": [{"ipBlock": {"cidr": cidr}} for cidr in config["client_cidrs"]], "ports": [{"protocol": "TCP", "port": 8080}]}],
        "egress": [{}],  # Host VPN enforces required Double VPN for pod Internet.
    }}
    service = {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "audiobookshelf", "namespace": namespace}, "spec": {"type": "ClusterIP", "selector": label, "ports": [{"name": "http", "port": 80, "targetPort": "http"}]}}
    return {"apiVersion": "v1", "kind": "List", "items": [{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": namespace}}, policy, deployment, service]}


def backup(config):
    validate(config)
    machine = hashlib.sha256(Path("/etc/machine-id").read_bytes()).hexdigest()
    if machine != config["machine_id_sha256"]:
        raise RuntimeError("Backup settings belong to a different host")
    with NASStore(config["nas_root"], config["relative_store"]) as store:
        owner = store.read_json("owner.json")
        if owner.get("node") != config["node"] or owner.get("generation") != config["generation"]:
            return {"status": "inactive_owner_skipped"}
        containers = json.loads(subprocess.check_output(["k3s", "crictl", "ps", "-o", "json"], text=True))["containers"]
        running = [item for item in containers if item.get("labels", {}).get("io.kubernetes.pod.namespace") == "audiobookshelf" and item["metadata"]["name"] == "server"]
        if len(running) != 1:
            return {"status": "application_not_running_skipped"}
        return snapshot(config, store)


def backup_units():
    return {
        "homelab-audiobookshelf-backup.service": """[Unit]
Description=Verified Audiobookshelf state backup to NAS
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /usr/local/libexec/homelab-app-state/audiobookshelf_node.py backup
ExecStopPost=/usr/bin/python3 /usr/local/libexec/homelab-app-state/audiobookshelf_node.py backup-finish
RuntimeDirectory=homelab-services
RuntimeDirectoryMode=0755
RuntimeDirectoryPreserve=yes
MemorySwapMax=0
MemoryMax=2G
LimitCORE=0
TimeoutStartSec=180s
Nice=15
IOSchedulingClass=idle
StandardOutput=null
StandardError=null
""",
        "homelab-audiobookshelf-backup.timer": """[Unit]
Description=Quarter-hour Audiobookshelf state backups

[Timer]
OnCalendar=*:0/15
RandomizedDelaySec=15s
Persistent=true
Unit=homelab-audiobookshelf-backup.service

[Install]
WantedBy=timers.target
""",
    }


def proxy_units(config):
    """Socket activation preserves HTTP ranges, WebSockets and existing auth."""
    bind = ipaddress.ip_address(config["bind_ip"])
    upstream = ipaddress.ip_address(config["upstream_ip"])
    network = ipaddress.ip_network(config["lan_cidr"], strict=True)
    if not bind.is_private or not upstream.is_private or bind not in network or not network.is_private:
        raise ValueError("Proxy endpoints must be private LAN/service addresses")
    port = config["port"]
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Invalid original application port")
    return {
        "homelab-audiobookshelf-proxy.socket": f"""[Unit]
Description=Audiobookshelf original LAN address
After=network-online.target homelab-audiobookshelf-firewall.service
Wants=network-online.target
Requires=homelab-audiobookshelf-firewall.service

[Socket]
ListenStream={bind}:{port}
NoDelay=true
FreeBind=true

[Install]
WantedBy=sockets.target
""",
        "homelab-audiobookshelf-proxy.service": f"""[Unit]
Description=Fixed TCP relay to the K3s Audiobookshelf service
Requires=homelab-audiobookshelf-proxy.socket
After=network-online.target k3s-agent.service

[Service]
ExecStart=/usr/lib/systemd/systemd-socket-proxyd --exit-idle-time=5min {upstream}:80
DynamicUser=true
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
CapabilityBoundingSet=
MemorySwapMax=0
MemoryMax=64M
LimitCORE=0
CoredumpFilter=0
StandardOutput=null
StandardError=null
""",
        "homelab-audiobookshelf-firewall.service": """[Unit]
Description=LAN-only Audiobookshelf original address
After=network-online.target nftables.service
Wants=network-online.target
Before=homelab-audiobookshelf-proxy.socket

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /usr/local/libexec/homelab-app-state/audiobookshelf_node.py proxy-firewall
RemainAfterExit=true
StandardOutput=null
StandardError=null

[Install]
WantedBy=multi-user.target
""",
    }


def proxy_firewall():
    source = Path("/etc/homelab-audiobookshelf-proxy.json")
    info = source.stat()
    if info.st_uid != 0 or info.st_mode & 0o022:
        raise RuntimeError("Proxy settings must be root-owned")
    config = json.loads(source.read_text())
    proxy_units(config)
    exists = subprocess.run(["nft", "list", "table", "inet", "homelab_audiobookshelf"], capture_output=True).returncode == 0
    rules = ("delete table inet homelab_audiobookshelf\n" if exists else "") + (
        "table inet homelab_audiobookshelf {\n chain input {\n type filter hook input priority -5; policy accept;\n"
        f" ip daddr {config['bind_ip']} tcp dport {config['port']} ip saddr {config['lan_cidr']} accept\n"
        f" ip daddr {config['bind_ip']} tcp dport {config['port']} reject\n }}\n}}\n"
    )
    for args in (["nft", "--check", "-f", "-"], ["nft", "-f", "-"]):
        subprocess.run(args, input=rules, text=True, capture_output=True, check=True)


def backup_receipt(result, previous, *, timestamp=None):
    """Only a completed archive is healthy; skips cannot hide a lost owner."""
    timestamp = time.time() if timestamp is None else timestamp
    now = datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc).isoformat()
    complete = result["status"] == "backup_complete"
    return {**result, "timestamp": timestamp, "healthy": complete, "checked_at": now,
            "last_success_at": now if complete else previous.get("last_success_at")}


def write_operational_receipt(result, directory=Path("/run/homelab-services")):
    directory.mkdir(exist_ok=True, mode=0o755)
    path = directory / "audiobookshelf-backup.json"
    try:
        previous = json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        previous = {}
    document = backup_receipt(result, previous)
    temporary = path.with_name(path.name + ".pending")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with os.fdopen(descriptor, "w") as output:
        os.fchmod(output.fileno(), 0o644)
        json.dump(document, output); output.write("\n"); output.flush(); os.fsync(output.fileno())
    temporary.replace(path)


def main():
    if sys.argv[1:] == ["proxy-firewall"] and os.geteuid() == 0:
        proxy_firewall()
        return
    if sys.argv[1:] == ["backup-finish"] and os.geteuid() == 0:
        result = os.environ.get("SERVICE_RESULT", "unknown")
        if result != "success":
            # ExecStopPost also runs for timeout/OOM, when Python cannot catch
            # the failure. Never leave an earlier healthy receipt looking fresh.
            result = result if re.fullmatch(r"[a-z-]+", result) else "unknown"
            write_operational_receipt({"status": "backup_failed", "service_result": result})
        return
    if sys.argv[1:] != ["backup"] or os.geteuid() != 0:
        raise SystemExit("Run the configured backup action as root")
    source = Path("/etc/homelab-audiobookshelf.json")
    info = source.stat()
    if info.st_uid != 0 or info.st_mode & 0o077:
        raise RuntimeError("Backup settings must be root-owned and private")
    import ctypes, resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    libc = ctypes.CDLL(None)
    if libc.prctl(4, 0, 0, 0, 0) != 0 or libc.prctl(3, 0, 0, 0, 0) != 0:
        raise RuntimeError("Application state backup requires non-dumpable memory")
    try:
        result = backup(json.loads(source.read_text()))
    except Exception as error:
        result = {"status": "backup_failed", "error_type": type(error).__name__}
    write_operational_receipt(result)
    print(json.dumps({"status": result["status"]}))
    if result["status"] == "backup_failed":
        raise SystemExit(1)


if __name__ == "__main__": main()
