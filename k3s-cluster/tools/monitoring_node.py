"""Install a minimal operational status exporter on an inspected Linux node.

Run as root with private JSON stdin: bind, allow_clients, k3s_unit, and sources
mapping status_exporter.py/status_probe.py to reviewed source text. No credentials,
NAS data or application records are used. Returns an operational receipt for NAS.
"""

import hashlib
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys


def run(command):
    return subprocess.run(command, capture_output=True, text=True, check=True, timeout=45)


def install(settings):
    if os.geteuid() != 0:
        raise PermissionError("Root installation required")
    # Compile all source and validate settings before writing host files.
    sources = settings["sources"]
    if set(sources) != {"status_exporter.py", "status_probe.py"}:
        raise ValueError("Unexpected executable source")
    for filename in ("status_exporter.py", "status_probe.py"):
        compile(sources[filename], filename, "exec")
    exporter = {"__name__": "validation"}
    exec(sources["status_exporter.py"], exporter)
    configured_sources = {"vpn": {"path": "/run/homelab-vpn/status.json", "kind": "vpn", "max_age_seconds": 90},
                          "cluster_service": {"path": "/run/homelab-status/cluster_service.json", "max_age_seconds": 90},
                          "clock": {"path": "/run/homelab-status/clock.json", "max_age_seconds": 90}}
    previous_config = Path("/etc/homelab-monitoring/exporter.json")
    if previous_config.is_file():
        previous_sources = json.loads(previous_config.read_text()).get("sources", {})
        configured_sources.update({name: source for name, source in previous_sources.items() if name not in configured_sources})
    configured_sources.update(settings.get("extra_status_sources", {}))
    config = exporter["validate_config"]({
        "bind": settings["bind"], "port": 9918,
        "allow_clients": settings["allow_clients"],
        "sources": configured_sources,
    })
    if settings["k3s_unit"] not in {"k3s.service", "k3s-agent.service"}:
        raise ValueError("Inspect the actual K3s unit before deploying")
    active = subprocess.run(["systemctl", "is-active", "--quiet", settings["k3s_unit"]], capture_output=True)
    if active.returncode:
        raise ValueError("K3s service is not active")
    existing = subprocess.run(["systemctl", "is-active", "--quiet", "homelab-status-exporter.service"], capture_output=True).returncode == 0
    if not existing and run(["ss", "-H", "-ltn", "sport = :9918"]).stdout.strip():
        raise ValueError("Inspect the existing exporter port owner first")
    try:
        account = pwd.getpwnam("homelab-monitor")
    except KeyError:
        run(["useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin", "homelab-monitor"])
        account = pwd.getpwnam("homelab-monitor")
    root = Path("/etc/homelab-monitoring")
    root.mkdir(mode=0o750, exist_ok=True)
    root.chmod(0o750); os.chown(root, 0, account.pw_gid)
    exporter_config = root / "exporter.json"
    exporter_config.write_text(json.dumps(config)); exporter_config.chmod(0o640)
    os.chown(exporter_config, 0, account.pw_gid)
    probe_config = root / "probe.json"
    probe_config.write_text(json.dumps({"checks": {"cluster_service": {"kind": "service", "unit": settings["k3s_unit"]}, "clock": {"kind": "clock"}}}))
    probe_config.chmod(0o600)
    for filename, source in sources.items():
        path = Path("/usr/local/libexec") / ("homelab-" + filename.replace("_", "-"))
        path.parent.mkdir(mode=0o755, exist_ok=True)
        path.write_text(source); path.chmod(0o755)
    shared = "NoNewPrivileges=yes\nProtectSystem=strict\nProtectHome=yes\nPrivateTmp=yes\nPrivateDevices=yes\nCapabilityBoundingSet=\nRestrictAddressFamilies=AF_INET AF_UNIX\n"
    units = {
        "homelab-status-exporter.service": "[Unit]\nDescription=Payload-free operational status exporter\nAfter=network-online.target\nWants=network-online.target\n[Service]\nUser=homelab-monitor\nGroup=homelab-monitor\nExecStart=/usr/bin/python3 /usr/local/libexec/homelab-status-exporter.py --config /etc/homelab-monitoring/exporter.json\nRestart=always\nRestartSec=5\n" + shared + "[Install]\nWantedBy=multi-user.target\n",
        "homelab-status-probe.service": "[Unit]\nDescription=Local operational service and clock checks\n[Service]\nType=oneshot\nExecStart=/usr/bin/python3 /usr/local/libexec/homelab-status-probe.py --config /etc/homelab-monitoring/probe.json\nRuntimeDirectory=homelab-status\nRuntimeDirectoryMode=0755\nRuntimeDirectoryPreserve=yes\nReadWritePaths=/run/homelab-status\n" + shared,
        "homelab-status-probe.timer": "[Unit]\nDescription=Refresh operational status every 30 seconds\n[Timer]\nOnBootSec=30s\nOnUnitActiveSec=30s\nAccuracySec=1s\n[Install]\nWantedBy=timers.target\n",
    }
    for name, source in units.items():
        path = Path("/etc/systemd/system") / name
        path.write_text(source); path.chmod(0o644)
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "enable", "--now", "homelab-status-probe.timer", "homelab-status-exporter.service"])
    run(["systemctl", "start", "homelab-status-probe.service"])
    # Never enable/disable a host firewall. Persist narrow rules even when UFW is
    # currently inactive, so later activation does not silently lose monitoring.
    ufw = subprocess.run(["which", "ufw"], capture_output=True, text=True)
    if ufw.returncode == 0:
        for subnet in settings["allow_clients"]:
            if subnet != "127.0.0.1/32":
                run(["ufw", "allow", "from", subnet, "to", settings["bind"], "port", "9918", "proto", "tcp"])
    return {"exporter_active": subprocess.run(["systemctl", "is-active", "--quiet", "homelab-status-exporter.service"], capture_output=True).returncode == 0,
            "probe_active": subprocess.run(["systemctl", "is-active", "--quiet", "homelab-status-probe.timer"], capture_output=True).returncode == 0,
            "sources_configured": list(config["sources"]),
            "source_sha256": {name: hashlib.sha256(value.encode()).hexdigest() for name, value in sources.items()}}


if __name__ == "__main__":
    print(json.dumps(install(json.load(sys.stdin))))
