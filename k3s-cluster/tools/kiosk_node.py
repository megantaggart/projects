"""Render or run a minimal Cage/Firefox alarm-wall kiosk.

The installer/controller must review rendered files, create the dedicated locked
user, back up existing files on NAS, install the viewer UID firewall, and validate
PAM/Snap/DRM before enabling the unit. No desktop, account or service is changed
by this tool. Its default CLI renders a plan from private JSON on stdin.
"""

from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit
import urllib.error
import urllib.request


def validate(config: dict) -> dict:
    user = config.get("user", "homelab-kiosk")
    if not isinstance(user, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", user) or user == "root":
        raise ValueError("Use a dedicated unprivileged kiosk account")
    uid = config["uid"]
    if isinstance(uid, bool) or not isinstance(uid, int) or not 1000 <= uid <= 59999:
        raise ValueError("Use the verified UID of the dedicated local viewer")
    url = config["url"]
    if not isinstance(url, str) or any(character.isspace() for character in url):
        raise ValueError("Invalid kiosk URL")
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Use a LAN URL without credentials, tokens, query or fragment")
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise ValueError("Invalid kiosk port")
    host = parsed.hostname.lower()
    try:
        address = ipaddress.ip_address(host)
        if not address.is_private or address.is_unspecified or address.is_multicast:
            raise ValueError("The viewer must use the LAN")
    except ValueError:
        if host != "localhost" and not re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.(?:home\.arpa|local)", host):
            raise ValueError("Use a private address or an internal LAN hostname") from None
    cidrs = config["allowed_networks"]
    if not isinstance(cidrs, list) or not cidrs:
        raise ValueError("Explicit LAN networks are required")
    networks = [ipaddress.ip_network(value, strict=True) for value in cidrs]
    if any(not n.is_private or n.prefixlen == 0 for n in networks):
        raise ValueError("Kiosk traffic must stay on explicitly allowed private networks")
    # DNS can later change, but the UID firewall still prevents public Internet.
    if "address" in locals() and not any(address in network for network in networks if network.version == address.version) and not address.is_loopback:
        raise ValueError("Kiosk address is outside the allowed LAN networks")
    return {"user": user, "uid": uid, "url": url, "allowed_networks": [str(n) for n in networks]}


def firewall(config: dict) -> str:
    config = validate(config)
    networks = [ipaddress.ip_network(n) for n in config["allowed_networks"]]
    ipv4 = ["127.0.0.0/8"] + [str(n) for n in networks if n.version == 4]
    ipv6 = ["::1/128"] + [str(n) for n in networks if n.version == 6]
    uid = config["uid"]
    return (
        "table inet homelab_kiosk {\n"
        " chain output {\n"
        # Classify the original LAN/VIP destination before kube-proxy DNAT
        # (-100) and the host DNS redirect (-110). Later VPN/CNI rules still run.
        "  type filter hook output priority -120; policy accept;\n"
        f"  meta skuid {uid} ip daddr {{ {', '.join(ipv4)} }} accept\n"
        f"  meta skuid {uid} ip6 daddr {{ {', '.join(ipv6)} }} accept\n"
        f"  meta skuid {uid} reject\n"
        " }\n}\n"
    )


def render(config: dict) -> dict:
    config = validate(config)
    user = config["user"]
    service = f"""[Unit]
Description=Local alarm wall display
After=systemd-user-sessions.service systemd-logind.service dbus.socket network-online.target homelab-kiosk-firewall.service user@{config['uid']}.service
Requires=homelab-kiosk-firewall.service
Wants=systemd-logind.service dbus.socket network-online.target user@{config['uid']}.service
Conflicts=getty@tty1.service
After=getty@tty1.service
ConditionPathExists=/dev/tty0
StartLimitIntervalSec=0

[Service]
Type=simple
User={user}
Group={user}
SupplementaryGroups=render video
PAMName=homelab-kiosk
UtmpIdentifier=tty1
UtmpMode=user
TTYPath=/dev/tty1
TTYReset=yes
TTYVHangup=yes
TTYVTDisallocate=yes
StandardInput=tty-fail
StandardOutput=null
StandardError=null
Environment=MOZ_ENABLE_WAYLAND=1
Environment=XDG_SESSION_TYPE=wayland
Environment=LIBSEAT_BACKEND=logind
ExecStart=/usr/bin/python3 /usr/local/libexec/homelab-kiosk.py --launch
ExecStartPost=+/usr/bin/chvt 1
Restart=always
RestartSec=10s
TimeoutStopSec=20s
KillMode=control-group
Nice=10
OOMScoreAdjust=500
MemoryHigh=512M
MemoryMax=768M
MemorySwapMax=0
TasksMax=512
LimitCORE=0
RuntimeDirectory=homelab-kiosk
RuntimeDirectoryMode=0750
RuntimeDirectoryPreserve=restart

[Install]
WantedBy=multi-user.target
"""
    return {
        "state": "prepared-only-not-installed",
        "required_packages": ["cage", "libpam-systemd", "dbus-daemon", "dbus-user-session", "libgl1-mesa-dri", "snapd"],
        "browser": "Existing official Firefox snap; install only if absent after review",
        "user": {"name": user, "uid": config["uid"], "home": "/home/" + user, "password_locked": True, "shell": "/usr/sbin/nologin", "sudo_access": False},
        "files": {
            "/etc/homelab-kiosk/settings.json": {"mode": "0640", "owner": "root:" + user, "content": json.dumps(config, indent=2) + "\n"},
            "/etc/systemd/system/homelab-kiosk.service": {"mode": "0644", "owner": "root:root", "content": service},
            "/etc/pam.d/homelab-kiosk": {"mode": "0644", "owner": "root:root", "content": "auth required pam_deny.so\naccount required pam_unix.so\nsession required pam_unix.so\nsession required pam_systemd.so\n"},
            "/etc/homelab-kiosk/uid-firewall.nft": {"mode": "0640", "owner": "root:root", "content": firewall(config)},
            f"/etc/systemd/system/user-{config['uid']}.slice.d/90-homelab-kiosk.conf": {"mode": "0644", "owner": "root:root", "content": """[Slice]
# Snap moves browser processes into this dedicated user's app scopes.
MemoryHigh=1G
MemoryMax=2G
MemorySwapMax=0
TasksMax=1024
"""},
            "/etc/systemd/system/homelab-kiosk-firewall.service": {"mode": "0644", "owner": "root:root", "content": """[Unit]
Description=Restrict the local alarm viewer to its LAN
After=network-online.target nftables.service homelab-vpn-guard.service
Before=homelab-kiosk.service
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /usr/local/libexec/homelab-kiosk.py --firewall
RemainAfterExit=yes
StandardOutput=null
StandardError=null

[Install]
WantedBy=multi-user.target
"""},
        },
        "launcher_source": "Copy this reviewed kiosk_node.py to /usr/local/libexec/homelab-kiosk.py (root:root 0755)",
        "enablement": "Parent review required; no account creation, package installation, autologin or service enablement was performed",
    }


def browser_argv(config: dict) -> list[str]:
    config = validate(config)
    profile = "/home/" + config["user"] + "/snap/firefox/common/alarm-wall-profile"
    return ["/usr/bin/cage", "--", "/snap/bin/firefox", "--no-remote", "--profile", profile, "--kiosk", "--private-window", config["url"]]


def backend_available(url: str) -> bool:
    try:
        request = urllib.request.Request(url, method="GET")
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5) as response:
            return 200 <= response.status < 400
    except (OSError, urllib.error.URLError):
        return False


def apply_firewall() -> None:
    if os.geteuid() != 0:
        raise RuntimeError("The viewer firewall requires root")
    source = Path("/etc/homelab-kiosk/settings.json")
    info = source.stat()
    if source.is_symlink() or info.st_uid != 0 or info.st_mode & 0o027:
        raise RuntimeError("Viewer settings must be root-owned and protected")
    config = validate(json.loads(source.read_text()))
    exists = subprocess.run(["nft", "list", "table", "inet", "homelab_kiosk"], capture_output=True).returncode == 0
    rules = ("delete table inet homelab_kiosk\n" if exists else "") + firewall(config)
    for args in (["nft", "--check", "-f", "-"], ["nft", "-f", "-"]):
        subprocess.run(args, input=rules, text=True, check=True, capture_output=True)


def launch() -> int:
    import pwd
    path = Path("/etc/homelab-kiosk/settings.json")
    status = path.stat()
    if status.st_uid != 0 or status.st_mode & 0o027:
        raise RuntimeError("Kiosk settings must be root-owned and not world-accessible/writable")
    config = validate(json.loads(path.read_text()))
    account = pwd.getpwnam(config["user"])
    if os.getuid() != config["uid"] or account.pw_uid != config["uid"] or account.pw_dir != "/home/" + config["user"] or os.getuid() == 0:
        raise RuntimeError("Kiosk must run as its dedicated viewer")
    runtime = Path("/run/user") / str(os.getuid())
    if not runtime.is_dir() or runtime.stat().st_uid != os.getuid() or runtime.stat().st_mode & 0o077:
        raise RuntimeError("PAM/logind did not establish a private runtime directory")
    profile = Path(account.pw_dir) / "snap/firefox/common/alarm-wall-profile"
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    (profile / "user.js").write_text(
        'user_pref("browser.shell.checkDefaultBrowser", false);\n'
        'user_pref("browser.aboutwelcome.enabled", false);\n'
        'user_pref("browser.startup.homepage_override.mstone", "ignore");\n'
        'user_pref("browser.sessionstore.resume_from_crash", false);\n'
        'user_pref("datareporting.healthreport.uploadEnabled", false);\n'
        'user_pref("datareporting.policy.dataSubmissionEnabled", false);\n'
        'user_pref("toolkit.telemetry.enabled", false);\n'
    )
    os.environ["XDG_RUNTIME_DIR"] = str(runtime)
    bus = runtime / "bus"
    if not bus.is_socket():
        raise RuntimeError("The logind user bus is required for Firefox snap scopes")
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=" + str(bus)
    was_available = backend_available(config["url"])
    child = subprocess.Popen(browser_argv(config))
    try:
        while child.poll() is None:
            time.sleep(10)
            available = backend_available(config["url"])
            if available and not was_available:
                # Reload even if Firefox initially showed its connection error
                # page. Systemd restarts the whole session and clears child procs.
                return 0
            was_available = available
        return child.returncode or 0
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=15)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def main() -> None:
    if sys.argv[1:] == ["--firewall"]:
        apply_firewall()
        return
    if sys.argv[1:] == ["--launch"]:
        raise SystemExit(launch())
    if sys.argv[1:]:
        raise SystemExit("Only render-on-stdin or reviewed --launch is supported")
    json.dump(render(json.load(sys.stdin)), sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
