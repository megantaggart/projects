"""Prepare a private zero-replica K3s candidate on the existing downloader host.

Reads nonsecret runtime configuration and mount references only. Password/token
files are never opened. Optional code-image staging does not change containers.
No Kubernetes apply, downloader stop/start, VPN or mount mutation is performed.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit


def run(arguments, timeout=45):
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError("Downloader candidate preparation prerequisite failed")
    return result.stdout


def main():
    request = json.load(sys.stdin)
    if os.geteuid() != 0:
        raise RuntimeError("Candidate image/mount inspection requires root on the original host")
    renderer = {"__name__": "downloader_renderer"}
    exec(request["renderer"], renderer)
    sys.path.insert(0, "/usr/local/libexec/homelab-downloader")
    from service_state import NASStore
    settings = {"namespace": "homelab-downloads", "node": request["node"],
                "client_cidrs": request["client_cidrs"], "containers": []}
    identifiers = run(["docker", "ps", "-q"]).split()
    all_items = json.loads(run(["docker", "inspect", *identifiers]))
    items = {item["Config"].get("Labels", {}).get("com.docker.compose.service"): item
             for item in all_items if item["Name"].lstrip("/").startswith("torrent-desk-")}
    if set(items) != renderer["ROLES"]:
        raise ValueError("The running downloader project changed")
    vpn_id = items["vpn"]["Id"]
    if any(item["HostConfig"]["NetworkMode"] != "container:" + vpn_id
           for role, item in items.items() if role != "vpn"):
        raise ValueError("Downloader namespace ownership changed")
    alias_ids = {}
    blockers = []
    for role, item in sorted(items.items()):
        environment = dict(value.split("=", 1) for value in item["Config"].get("Env", []) if "=" in value)
        safe_environment = {key: value for key, value in environment.items()
                            if key in renderer["ALLOWED_ENVIRONMENT"][role]}
        if "PROXY_URL" in safe_environment and urlsplit(safe_environment["PROXY_URL"]).username is not None:
            raise ValueError("Proxy credential transfer requires separate review")
        if role == "vpn":
            safe_environment.update(OPENVPN_USER_SECRETFILE="/run/secrets/openvpn_user",
                                    OPENVPN_PASSWORD_SECRETFILE="/run/secrets/openvpn_password")
            # No direct private-network bypass is needed for localhost peers or
            # the kernel's NAS filesystem I/O. Review old post-rules separately.
            safe_environment["FIREWALL_OUTBOUND_SUBNETS"] = ""
        if role == "qbittorrent":
            settings["webui_port"] = int(environment["QBT_WEBUI_PORT"])
        command = (item["Config"].get("Entrypoint") or []) + (item["Config"].get("Cmd") or [])
        if isinstance(command, str) or any(not re.fullmatch(r"[-a-zA-Z0-9_./:=,+]+", value)
                                           or re.search(r"(?i)(?:password|token|credential|authorization)", value)
                                           for value in command):
            blockers.append("entry-command-review:" + role)
            command = None
        alias = "homelab/downloader-image:sha256-" + item["Image"].removeprefix("sha256:")
        alias_ids[alias] = item["Image"]
        mounts = [{"source": mount["Source"], "destination": mount["Destination"],
                   "writable": mount["RW"]} for mount in item["Mounts"]
                  if mount["Destination"] in renderer["ALLOWED_MOUNTS"][role]]
        row = {"role": role, "image": alias, "environment": safe_environment, "mounts": mounts}
        if role != "vpn":
            status = Path(f'/proc/{item["State"]["Pid"]}/status').read_text().splitlines()
            row["uid"] = int(next(line for line in status if line.startswith("Uid:")).split()[2])
            row["gid"] = int(next(line for line in status if line.startswith("Gid:")).split()[2])
        if command:
            row["command"] = command
        settings["containers"].append(row)
    vpn_environment = next(item for item in settings["containers"] if item["role"] == "vpn")["environment"]
    vpn_environment["FIREWALL_INPUT_PORTS"] = str(settings["webui_port"])
    # Root-owned host policy is inspected, never changed. Parent owns any later
    # LAN/VIP routing update after comparing it with the actual interface prefix.
    policy = json.loads(Path("/etc/homelab-vpn/policy.json").read_text())
    lan = ipaddress.IPv4Network(request["required_lan_prefix"])
    lan_covers = any(lan.subnet_of(ipaddress.IPv4Network(value)) for value in policy["lan_ipv4_cidrs"])
    internal_covers = any(lan.subnet_of(ipaddress.IPv4Network(value)) for value in policy["internal_ipv4_cidrs"])
    source_records = [{"role": role, "id": item["Id"],
                       "restart_policy": item["HostConfig"]["RestartPolicy"],
                       "published_ports": item["NetworkSettings"].get("Ports")}
                      for role, item in sorted(items.items())]
    present = set(run(["k3s", "ctr", "images", "list", "-q"]).split())
    imported = all(alias in present or "docker.io/" + alias in present for alias in alias_ids)
    if request.get("stage_images") and not imported:
        for alias, identity in alias_ids.items():
            run(["docker", "tag", identity, alias])
        producer = subprocess.Popen(["docker", "save", *alias_ids], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            consumer = subprocess.run(["k3s", "ctr", "images", "import", "-"],
                                      stdin=producer.stdout, capture_output=True, timeout=600)
            producer.stdout.close()
            _, producer_error = producer.communicate(timeout=30)
            if producer.returncode or consumer.returncode:
                raise RuntimeError("Code-image import failed")
        finally:
            if producer.poll() is None:
                producer.kill(); producer.wait()
        present = set(run(["k3s", "ctr", "images", "list", "-q"]).split())
        imported = all(alias in present or "docker.io/" + alias in present for alias in alias_ids)
        if not imported:
            raise RuntimeError("Imported code-image aliases could not be verified")
    manifest = None
    if not blockers:
        manifest = renderer["render"](settings)
    plan = {"schema_version": 1, "status": "prepared-not-applied", "settings": settings,
            "source_containers": source_records, "images": alias_ids,
            "images_imported": imported, "blockers": blockers,
            "lan_prefix_covers_vip_pool": lan_covers and internal_covers,
            "handover": {"automatic_takeover": False, "unreachable_owner": "hold-and-alarm-until-fenced",
                         "requires": sorted(renderer["REQUIRED_PROOFS"]),
                         "backup_generation": "docker-source-1",
                         "disable_old_backup_timer_before_cutover": True,
                         "fresh_stopped_snapshot_before_start": True},
            "review_required": ["existing-gluetun-post-rules-pod-compatibility",
                                "preserved-nonroot-image-entrypoints-and-filesystem-writes",
                                "inner-and-outer-vpn-loss-dns-no-fallback-tests",
                                "stable-service-address-and-retained-original-url",
                                "restore-drill-and-new-owner-backup-timer"]}
    with NASStore(request["nas_root"], "review/infrastructure/qbittorrent") as store:
        store.write_json("migration-plan.json", plan)
        if manifest is not None:
            store.write_json("candidate-inactive.json", manifest)
        store.write_json("candidate-preparation.json", {
            "images_imported": imported, "image_count": len(alias_ids),
            "settings_sha256": hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest(),
            "source_container_ids": [item["Id"] for item in items.values()]})
    after = json.loads(run(["docker", "inspect", *[item["Id"] for item in items.values()]]))
    unchanged = all(item["State"]["Running"] for item in after)
    assert unchanged
    print(json.dumps({"candidate_rendered": manifest is not None, "replicas": 0,
                      "namespace_members": len(items), "unique_code_images": len(alias_ids),
                      "images_imported": imported, "command_review_blockers": len(blockers),
                      "lan_prefix_covers_vip_pool": lan_covers and internal_covers,
                      "source_containers_unchanged": unchanged,
                      "password_or_token_files_read": False}))


if __name__ == "__main__":
    main()
