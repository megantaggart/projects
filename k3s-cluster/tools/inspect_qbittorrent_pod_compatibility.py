"""Inspect existing application firewall/config compatibility without mutation.

The custom firewall text/rule dump remains on NAS. No password or token file is
opened; qBittorrent settings are selected by a narrow nonsecret key allowlist.
"""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys

request = json.load(sys.stdin)
sys.path.insert(0, "/usr/local/libexec/homelab-downloader")
from service_state import NASStore

def run(arguments):
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise RuntimeError("Downloader compatibility inspection failed")
    return result.stdout

vpn, qbit = json.loads(run(["docker", "inspect", "torrent-desk-vpn", "torrent-desk-qbittorrent"]))
source = next(item["Source"] for item in vpn["Mounts"] if item["Destination"] == "/iptables/post-rules.txt")
descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
with os.fdopen(descriptor) as stream:
    info = os.fstat(stream.fileno())
    assert stat.S_ISREG(info.st_mode) and info.st_size <= 1024 * 1024
    text = stream.read()
lines = [shlex.split(line, comments=True) for line in text.splitlines()]
lines = [line for line in lines if line]
source_networks = []
for arguments in lines:
    for index, argument in enumerate(arguments[:-1]):
        if argument in {"-s", "--source"}:
            try:source_networks.append(str(ipaddress.ip_network(arguments[index + 1], strict=False)))
            except ValueError:pass
rules = run(["nsenter", "-t", str(vpn["State"]["Pid"]), "-n", "iptables-save"])
root = Path(next(item["Source"] for item in qbit["Mounts"] if item["Destination"] == "/config"))
config = root / "qBittorrent/config/qBittorrent.conf"
selected = {}
allowed = {"Session\\Interface", "Session\\InterfaceName", "Session\\Port", "Session\\DefaultSavePath",
           "Session\\TempPath", "Session\\TempPathEnabled", "Session\\ResumeDataStorageType",
           "WebUI\\Port", "WebUI\\Address", "WebUI\\LocalHostAuth", "WebUI\\AuthSubnetWhitelistEnabled",
           "WebUI\\HostHeaderValidation", "WebUI\\CSRFProtection", "WebUI\\ServerDomains"}
section = ""
with config.open() as stream:
    for line in stream:
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
        elif "=" in line:
            key, value = line.split("=", 1)
            if key in allowed:
                selected[section + "/" + key] = value
summary = {"custom_rule_lines": len(lines),
           "custom_rules_simple_iptables": all(Path(line[0]).name in {"iptables", "ip6tables"} for line in lines),
           "references_docker_chain_or_interface": bool(re.search(r"DOCKER|\bbr-[0-9a-f]+", text)),
           "source_restrictions_cover_planned_lan": not source_networks or any(
               ipaddress.ip_network(request["required_lan_prefix"]).subnet_of(ipaddress.ip_network(value))
               for value in source_networks if ipaddress.ip_network(value).version == 4),
           "qbit_explicit_tun_binding": any(value in {"tun0", "hvpn0"} for key, value in selected.items() if key.endswith("Interface")),
           "config_nonsecret_keys_inspected": len(selected)}
with NASStore(request["nas_root"], "review/infrastructure/qbittorrent") as store:
    store.write_json("pod-compatibility.json", {"summary": summary, "custom_firewall": text,
                     "custom_firewall_sha256": hashlib.sha256(text.encode()).hexdigest(),
                     "current_namespace_rules": rules, "source_networks": source_networks,
                     "nonsecret_config": selected})
print(json.dumps(summary))
