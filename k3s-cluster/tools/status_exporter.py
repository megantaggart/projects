"""Expose allowlisted operational receipts as Prometheus metrics.

No subprocesses, NAS access, application databases, secrets or payload logging.
Root-owned status producers publish small JSON receipts atomically on local disk.
Run unprivileged with a root-managed configuration. No producer is installed by
this tool: an absent, malformed or stale receipt is explicitly unhealthy.
"""

import argparse
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import stat
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


SOURCE_NAME = re.compile(r"[a-z][a-z0-9_]{0,47}")
VPN_FIELDS = ("connected", "double_vpn", "guard_enforced", "direct_fallback")


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate_config(config):
    bind = ipaddress.ip_address(config["bind"])
    if not bind.is_private or bind.is_unspecified or bind.version != 4:
        raise ValueError("Bind to an explicit private IPv4 address or loopback")
    port = config.get("port", 9918)
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ValueError("Invalid unprivileged exporter port")
    peers = config.get("allow_clients", [])
    if not peers:
        raise ValueError("An explicit client subnet allowlist is required")
    for peer in peers:
        network = ipaddress.ip_network(peer, strict=True)
        if network.version != 4 or not network.network_address.is_private or not network.broadcast_address.is_private:
            raise ValueError("Client subnets must be private IPv4 ranges")
    sources = config["sources"]
    if not sources or len(sources) > 32:
        raise ValueError("Configure between one and 32 named operational sources")
    for name, source in sources.items():
        if not SOURCE_NAME.fullmatch(name):
            raise ValueError("Invalid operational source name")
        path = Path(source["path"])
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("Receipt paths must be absolute")
        age = source["max_age_seconds"]
        if not number(age) or not 15 <= age <= 604800:
            raise ValueError("Invalid receipt freshness window")
        if source.get("kind", "receipt") not in {"receipt", "vpn"}:
            raise ValueError("Unknown receipt kind")
    return config


def read_receipt(path, trusted_uid=0):
    """A FIFO or symlink must not hang a scrape or redirect it to secret data."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 8192:
            raise ValueError("Not a bounded regular receipt")
        if info.st_uid != trusted_uid or info.st_mode & 0o022:
            raise ValueError("Receipt must be owned by its trusted producer and not writable by others")
        raw = os.read(fd, 8193)
        if len(raw) > 8192:
            raise ValueError("Receipt exceeds maximum size")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("Receipt must be an object")
        if not number(value.get("timestamp")) or value["timestamp"] <= 0:
            raise ValueError("Receipt must include a Unix timestamp")
        if type(value.get("healthy")) is not bool:
            raise ValueError("Receipt health must be a boolean")
        return value
    finally:
        os.close(fd)


def metrics(config, now=None, reader=read_receipt):
    now = time.time() if now is None else now
    lines = [
        "# HELP homelab_status_exporter_scrape_timestamp_seconds Exporter response time; not source freshness.",
        "# TYPE homelab_status_exporter_scrape_timestamp_seconds gauge",
        f"homelab_status_exporter_scrape_timestamp_seconds {now:.3f}",
    ]
    for name, source in sorted(config["sources"].items()):
        label = '{source="' + name + '"}'
        try:
            receipt = reader(source["path"])
            if source.get("kind") == "vpn" and any(type(receipt.get(field)) is not bool for field in VPN_FIELDS):
                raise ValueError("Incomplete VPN receipt")
            present = 1
        except (OSError, ValueError, TypeError, KeyError):
            receipt = {}
            present = 0
        timestamp = receipt.get("timestamp", 0)
        fresh = int(bool(present) and -30 <= now - timestamp <= source["max_age_seconds"])
        healthy = int(bool(fresh) and receipt.get("healthy") is True)
        for metric, value in (("present", present), ("fresh", fresh), ("healthy", healthy),
                              ("last_checked_timestamp_seconds", timestamp)):
            lines.append(f"homelab_status_source_{metric}{label} {value}")
        if source.get("kind") == "vpn":
            for field in VPN_FIELDS:
                # Unknown state is visible through fresh=0, never inferred healthy.
                value = int(bool(fresh) and receipt.get(field) is True)
                lines.append(f"homelab_vpn_{field}{label} {value}")
    return "\n".join(lines) + "\n"


def handler(config):
    networks = tuple(ipaddress.ip_network(peer) for peer in config["allow_clients"])

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            client = ipaddress.ip_address(self.client_address[0])
            if not any(client in network for network in networks):
                self.send_error(403)
                return
            if self.path == "/metrics":
                body = metrics(config).encode()
                content_type = "text/plain; version=0.0.4; charset=utf-8"
            elif self.path == "/healthz":
                # Only proves that this exporter can answer, not producer health.
                body, content_type = b"exporter-ready\n", "text/plain; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    config = validate_config(json.loads(Path(args.config).read_text()))
    ThreadingHTTPServer((config["bind"], config.get("port", 9918)), handler(config)).serve_forever()


if __name__ == "__main__":
    main()
