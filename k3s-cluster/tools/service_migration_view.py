"""Fixed-upstream, memory-only HTTP view for the read-only health candidate.

The daemon has no Kubernetes credentials and never routes response bytes through
the Kubernetes API. It streams a fixed ClusterIP service directly. Configuration
contains addresses only; browser authentication is forwarded in memory.
"""

from __future__ import annotations

import ctypes
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
from urllib.parse import urlsplit


HOP_HEADERS = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade"}
PATHS = {"/", "/app.js", "/style.css", "/api/data", "/healthz", "/favicon.ico"}


def validate(config):
    if set(config) != {"bind_ip", "port", "upstream_ip", "upstream_port", "allowed_hosts", "lan_cidr"}:
        raise ValueError("Only fixed address configuration is accepted")
    for key in ("bind_ip", "upstream_ip"):
        address = ipaddress.ip_address(config[key])
        if address.version != 4 or not address.is_private or address.is_unspecified or address.is_multicast:
            raise ValueError("The health view requires explicit private IPv4 addresses")
    for key in ("port", "upstream_port"):
        if isinstance(config[key], bool) or not isinstance(config[key], int) or not 1024 <= config[key] <= 65535:
            raise ValueError("Invalid fixed health-view port")
    network = ipaddress.ip_network(config["lan_cidr"], strict=True)
    if network.version != 4 or not network.is_private or network.prefixlen == 0 or ipaddress.ip_address(config["bind_ip"]) not in network:
        raise ValueError("Bind address must be in the explicit private LAN")
    hosts = config["allowed_hosts"]
    if not isinstance(hosts, list) or config["bind_ip"] not in hosts or any(not isinstance(h, str) or not h or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789.-" for c in h) for h in hosts):
        raise ValueError("Explicit health-view hosts are required")
    return config


def stripped_headers(headers):
    excluded = HOP_HEADERS | {item.strip().lower() for item in headers.get("Connection", "").split(",")}
    return [(key, value) for key, value in headers.items() if key.lower() not in excluded]


def make_server(config):
    config = validate(config)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *_):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(30)

        def error(self, code):
            body = b'{"error":"Dashboard request unavailable"}'
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            self.close_connection = True

        def relay(self):
            self.close_connection = True
            if len(self.path) > 2048 or not self.path.startswith("/") or self.path.startswith("//"):
                self.error(400)
                return
            parsed = urlsplit(self.path)
            if parsed.scheme or parsed.netloc or parsed.path not in PATHS:
                self.error(404)
                return
            if self.headers.get("Host", "").split(":", 1)[0].lower() not in config["allowed_hosts"]:
                self.error(403)
                return
            if sum(len(k) + len(v) for k, v in self.headers.items()) > 16384 or self.headers.get("Transfer-Encoding"):
                self.error(400)
                return
            if self.headers.get("Expect"):
                self.error(417)
                return
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) > 1 or (lengths and not lengths[0].isdigit()):
                self.error(400)
                return
            length = int(lengths[0]) if lengths else 0
            if length > 65536 or (length and self.command != "POST"):
                self.error(413)
                return
            body = self.rfile.read(length) if length else None
            if body is not None and len(body) != length:
                self.error(400)
                return
            upstream = HTTPConnection(config["upstream_ip"], config["upstream_port"], timeout=15)
            started = False
            try:
                headers = {key: value for key, value in stripped_headers(self.headers) if key.lower() != "host"}
                headers["Host"] = "localhost"
                headers["Connection"] = "close"
                upstream.request(self.command, self.path, body=body, headers=headers)
                response = upstream.getresponse()
                self.send_response(response.status)
                for key, value in stripped_headers(response.headers):
                    if response.chunked and key.lower() == "content-length":
                        continue
                    self.send_header(key, value)
                # HTTPConnection decodes chunked upstream bodies. The HTTP/1.0
                # downstream is closed, so no new chunk framing is required.
                self.send_header("Connection", "close")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                started = True
                if self.command != "HEAD":
                    while data := response.read(16384):
                        self.wfile.write(data)
            except (OSError, ValueError, socket.timeout):
                if not started:
                    self.error(503)
            finally:
                upstream.close()

        do_GET = do_HEAD = do_POST = relay

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        request_queue_size = 32

        def __init__(self):
            self.slots = threading.BoundedSemaphore(32)
            super().__init__((config["bind_ip"], config["port"]), Handler)

        def process_request(self, request, address):
            if not self.slots.acquire(blocking=False):
                self.shutdown_request(request)
                return
            try:
                super().process_request(request, address)
            except BaseException:
                self.slots.release()
                raise

        def process_request_thread(self, request, address):
            try:
                super().process_request_thread(request, address)
            finally:
                self.slots.release()

        def handle_error(self, *_):
            pass

    return Server()


def render_unit():
    return """[Unit]
Description=LAN view of the K3s health dashboard candidate
After=network-online.target k3s.service k3s-agent.service homelab-health-view-firewall.service
Wants=network-online.target
Requires=homelab-health-view-firewall.service
StartLimitIntervalSec=0

[Service]
Type=simple
DynamicUser=yes
RuntimeDirectory=homelab-health-view
RuntimeDirectoryMode=0700
WorkingDirectory=/run/homelab-health-view
Environment=HOME=/run/homelab-health-view
Environment=TMPDIR=/run/homelab-health-view
ExecStart=/usr/bin/python3 /usr/local/libexec/homelab-health-view.py
Restart=always
RestartSec=5s
MemorySwapMax=0
MemoryMax=256M
LimitCORE=0
LimitNOFILE=256
TasksMax=64
StandardOutput=null
StandardError=null
NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectSystem=strict
ProtectHome=yes
PrivateDevices=yes
RestrictAddressFamilies=AF_INET AF_UNIX
ReadWritePaths=/run/homelab-health-view

[Install]
WantedBy=multi-user.target
"""


def render_firewall_unit():
    return """[Unit]
Description=Restrict the candidate health view to LAN clients
After=network-online.target nftables.service
Wants=network-online.target
Before=homelab-health-view.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /usr/local/libexec/homelab-health-view.py --firewall
RemainAfterExit=yes
MemorySwapMax=0
LimitCORE=0
StandardOutput=null
StandardError=null

[Install]
WantedBy=multi-user.target
"""


def firewall_rules(config, exists=False):
    config = validate(config)
    return (
        ("delete table inet homelab_health_view\n" if exists else "")
        + "table inet homelab_health_view {\n chain input {\n"
        + " type filter hook input priority -5; policy accept;\n"
        + f" ip daddr {config['bind_ip']} tcp dport {config['port']} ip saddr {config['lan_cidr']} accept\n"
        + f" ip daddr {config['bind_ip']} tcp dport {config['port']} reject\n"
        + " }\n}\n"
    )


def native_firewall_args(config):
    """An nft accept cannot bypass a later native UFW INPUT deny."""
    config = validate(config)
    return ["ufw", "allow", "from", config["lan_cidr"], "to", config["bind_ip"],
            "port", str(config["port"]), "proto", "tcp"]


def load_settings():
    settings = Path("/etc/homelab-health-view.json")
    if settings.stat().st_uid != 0 or settings.stat().st_mode & 0o022:
        raise RuntimeError("Health relay address configuration must be root-owned")
    return validate(json.loads(settings.read_text()))


def protect_process():
    """Block piped Linux core handlers too; RLIMIT_CORE alone is insufficient."""
    if not sys.platform.startswith("linux"):
        raise RuntimeError("Health relay process protection requires Linux")
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    libc = ctypes.CDLL(None, use_errno=True)
    prctl = libc.prctl
    prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    prctl.restype = ctypes.c_int
    if prctl(4, 0, 0, 0, 0) != 0 or prctl(3, 0, 0, 0, 0) != 0:
        raise RuntimeError("Health relay dumpability could not be disabled")


def main():
    protect_process()
    if sys.argv[1:] == ["--firewall"]:
        config = load_settings()
        exists = subprocess.run(["nft", "list", "table", "inet", "homelab_health_view"], capture_output=True).returncode == 0
        rules = firewall_rules(config, exists)
        for args in (["nft", "--check", "-f", "-"], ["nft", "-f", "-"]):
            subprocess.run(args, input=rules, text=True, capture_output=True, check=True)
        # Persist the exact LAN/address/port rule without enabling or disabling
        # UFW. The rule is recorded in UFW's persistent configuration for
        # subsequent reloads and reboots.
        if shutil.which("ufw") is not None:
            subprocess.run(native_firewall_args(config), text=True, capture_output=True, check=True)
        return
    if sys.argv[1:]:
        raise RuntimeError("Unsupported health-view mode")
    entries = [line.split(":", 2) for line in Path("/proc/self/cgroup").read_text().splitlines()]
    relative = next(fields[2] for fields in entries if fields[0] == "0" and fields[1] == "")
    if ".." in Path(relative).parts:
        raise RuntimeError("Invalid health relay cgroup")
    cgroup = Path("/sys/fs/cgroup") / relative.lstrip("/")
    if (cgroup / "memory.swap.max").read_text().strip() != "0":
        raise RuntimeError("Health relay requires kernel-enforced zero swap")
    runtime = Path("/run/homelab-health-view")
    buffer = (ctypes.c_long * 128)()
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.statfs(os.fsencode(runtime), ctypes.byref(buffer)) != 0 or buffer[0] & 0xFFFFFFFF != 0x01021994:
        raise RuntimeError("Health relay runtime requires tmpfs")
    # Operational proof only, on tmpfs, before accepting any clinical response.
    (runtime / "process-protection.json").write_text(json.dumps({
        "pid": os.getpid(), "dumpable": libc.prctl(3, 0, 0, 0, 0),
        "memory_swap_max": "0", "core_limit": 0,
    }) + "\n")
    make_server(load_settings()).serve_forever()


if __name__ == "__main__":
    main()
