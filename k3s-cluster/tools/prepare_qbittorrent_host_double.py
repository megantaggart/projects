"""Prepare the four-app host-Double-VPN candidate without stopping its source.

No app state or credential file is read. The new state directory is created only
by the protected, verified stopped-source restore during coordinated handover.
"""
import json
import ipaddress
import re
import os
from pathlib import Path
import subprocess
import sys

p = json.load(sys.stdin)
sys.path.insert(0, "/usr/local/libexec/homelab-downloader")
from service_state import NASStore, require_local_directory

def run(args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=30)
    if result.returncode:raise RuntimeError("Host Double VPN preparation prerequisite failed")
    return result.stdout.strip()

assert run(["systemctl", "is-active", "homelab-vpn-guard.service"]) == "active"
assert run(["systemctl", "is-enabled", "homelab-vpn-guard.service"]) == "enabled"
receipt = json.loads(Path("/run/homelab-vpn/status.json").read_text())
assert receipt["healthy"] and receipt["guard_enforced"] and receipt["double_vpn"] and not receipt["direct_fallback"]
assert run(["systemctl", "is-active", "k3s-agent.service"]) == "active"
interfaces = json.loads(run(["ip", "-j", "-4", "address", "show", "dev", "cni0"]))
addresses = [ipaddress.IPv4Address(item["local"]) for link in interfaces for item in link.get("addr_info", []) if item["family"] == "inet"]
assert len(addresses) == 1 and addresses[0] in ipaddress.IPv4Network("10.42.0.0/16")
dropin = Path("/etc/systemd/system/k3s-agent.service.d/95-homelab-vpn-guard.conf")
dropin.parent.mkdir(mode=0o755, exist_ok=True)
assert not dropin.is_symlink()
content = "[Unit]\nRequires=homelab-vpn-guard.service\nAfter=homelab-vpn-guard.service\n"
before = dropin.read_text() if dropin.exists() else None
dropin.write_text(content);os.chmod(dropin, 0o644)
run(["systemctl", "daemon-reload"])
for field in ("Requires", "After"):
    assert "homelab-vpn-guard.service" in run(["systemctl", "show", "k3s-agent.service", "-p", field, "--value"]).split()
parent = Path("/var/lib/homelab-services/qbittorrent")
parent.mkdir(parents=True, mode=0o711, exist_ok=True)
require_local_directory(parent)
generation = p.get("owner_generation", "k3s-gpu-owner-2")
assert re.fullmatch(r"k3s-gpu-owner-[2-9][0-9]*", generation)
target = parent / generation
assert not target.exists() and not target.is_symlink()
renderer = {"__name__": "renderer"};exec(p["renderer"], renderer)
with NASStore(p["nas_root"], "review/infrastructure/qbittorrent") as store:
    plan = store.read_json("migration-plan.json")
    try:store.read_json("migration-plan-before-host-double.json")
    except FileNotFoundError:store.write_json("migration-plan-before-host-double.json", plan)
    definitions = [item for item in plan["settings"]["containers"] if item["role"] != "vpn"]
    apps = {item["role"]: item for item in definitions}
    assert (apps["qbittorrent"]["uid"], apps["qbittorrent"]["gid"]) == (apps["maintenance"]["uid"], apps["maintenance"]["gid"])
    roots = {"config": str(target / "config"), "state": str(target / "state")}
    for definition in definitions:
        for mount in definition["mounts"]:
            if mount["destination"] in {"/config", "/state"}:
                mount["source"] = roots[mount["destination"].lstrip("/")]
    plan["settings"].update(containers=definitions, internet_mode="host-double-vpn", host_guard_boot_dependency=True,
        host_proxy_cidr=str(addresses[0]) + "/32")
    plan.update(status="host-double-prepared-zero", owner_generation=generation,
        candidate_state_directory=str(target), candidate_state_roots=roots,
        review_required=["host-double-pod-egress-failclosed-proof", "single-owner-handover", "legal-transfer-proof"])
    manifest = renderer["render"](plan["settings"])
    store.write_json("host-guard-boot-dependency.json", {"unit": "k3s-agent.service", "dropin": str(dropin),
        "before": before, "content": content, "service_not_restarted": True, "requires_and_after_verified": True})
    store.write_json("migration-plan.json", plan)
    store.write_json("candidate-inactive.json", manifest)
print(json.dumps({"four_app_candidate_prepared": True, "replicas": 0, "source_untouched": True,
    "new_state_directory_not_created": True, "boot_dependency_installed": True}))
