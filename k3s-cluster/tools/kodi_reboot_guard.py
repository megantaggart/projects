"""Reboot a Kodi voter only for a pending request and verified idle/HA guards.

Check-only by default; --apply may request reboot. Configuration is root-owned
0600 JSON at /etc/kodi-tv/reboot-guard.json: other_api_servers (two HTTPS URLs),
kodi_url (loopback JSON-RPC), kubeconfig, and either kodi_auth {username,password}
or kodi_settings_xml. Credentials and responses are never logged.

Suggested timer: 04:00 Europe/London plus a 15-minute retry. Four AM never
overrides playback or health checks. Unit SuccessExitStatus may include 10.
Exit 0: no request, ready, or reboot requested; 10: deferred; 20: guard/config error.
"""

import argparse
import base64
import datetime
import ipaddress
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
from urllib.parse import urlsplit
from urllib.request import Request, ProxyHandler, HTTPRedirectHandler, build_opener
import uuid
import xml.etree.ElementTree as ET


CONFIG = Path("/etc/kodi-tv/reboot-guard.json")
STATE = Path("/run/kodi-tv/reboot-state.json")
REQUESTS = (Path("/run/reboot-required"), Path("/run/kodi-tv/reboot-requested"))


class GuardError(Exception):
    pass


def private_regular(path, private=False, limit=65536):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022
                or (private and (info.st_uid != 0 or info.st_mode & 0o077))):
            raise GuardError("unsafe_configuration")
        data = source.read(limit + 1)
        if len(data) > limit:
            raise GuardError("oversized_configuration")
        return data


def valid_marker(info):
    return stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022


def pending_reboot():
    pending = False
    for path in REQUESTS:
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not valid_marker(info):
            raise GuardError("unsafe_reboot_marker")
        pending = True
    return pending


def validate_config(config):
    servers = config["other_api_servers"]
    if not isinstance(servers, list) or len(servers) != 2:
        raise GuardError("two_other_voters_required")
    names = []
    for value in servers:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment):
            raise GuardError("invalid_voter_endpoint")
        host = parsed.hostname.lower()
        if host == "localhost":
            raise GuardError("other_voter_cannot_be_loopback")
        try:
            address = ipaddress.ip_address(host)
            if address.is_loopback or address.is_unspecified or address.is_multicast or address.is_link_local:
                raise GuardError("other_voter_cannot_be_loopback")
        except ValueError:
            pass
        names.append(host)
    if names[0] == names[1]:
        raise GuardError("two_distinct_voters_required")
    kodi = urlsplit(config["kodi_url"])
    if (kodi.scheme not in ("http", "https") or kodi.username is not None
            or kodi.password is not None or kodi.path != "/jsonrpc" or kodi.query or kodi.fragment):
        raise GuardError("invalid_local_kodi_endpoint")
    try:
        loopback = ipaddress.ip_address(kodi.hostname).is_loopback
    except ValueError:
        loopback = kodi.hostname == "localhost"
    if not loopback:
        raise GuardError("kodi_endpoint_must_be_local")
    if not Path(config["kubeconfig"]).is_absolute():
        raise GuardError("kubeconfig_must_be_absolute")
    if not Path(config.get("k3s_binary", "/usr/local/bin/k3s")).is_absolute():
        raise GuardError("k3s_binary_must_be_absolute")
    if "kodi_auth" not in config and not Path(config["kodi_settings_xml"]).is_absolute():
        raise GuardError("kodi_settings_must_be_absolute")
    return config


def credentials(config):
    if "kodi_auth" in config:
        auth = config["kodi_auth"]
        username, password = auth["username"], auth["password"]
    else:
        data = private_regular(config["kodi_settings_xml"], limit=4 * 1024 * 1024)
        settings = {item.get("id"): item.text or "" for item in ET.fromstring(data).iter("setting")}
        username = settings["services.webserverusername"]
        password = settings["services.webserverpassword"]
    if not isinstance(username, str) or not isinstance(password, str):
        raise GuardError("kodi_credentials_unavailable")
    return username, password


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def kodi_idle(config):
    username, password = credentials(config)
    auth = base64.b64encode((username + ":" + password).encode()).decode()
    request = Request(config["kodi_url"], method="POST",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "Player.GetActivePlayers"}).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Basic " + auth})
    # Local credentials must not be sent through proxy or redirect configuration.
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(request, timeout=5) as response:
        data = response.read(65537)
        if response.status != 200 or len(data) > 65536:
            raise GuardError("kodi_unavailable")
    result = json.loads(data)
    if (result.get("jsonrpc") != "2.0" or type(result.get("id")) is not int
            or result["id"] != 1 or "error" in result or not isinstance(result.get("result"), list)):
        raise GuardError("kodi_response_uncertain")
    return result["result"] == []


def clock_synchronized(run):
    result = run(["timedatectl", "show", "--property=NTPSynchronized", "--value"],
                 capture_output=True, text=True, timeout=5)
    return result.returncode == 0 and result.stdout.strip() == "yes"


def peers_ready(config, run):
    outcomes = []
    for server in config["other_api_servers"]:
        result = run([config.get("k3s_binary", "/usr/local/bin/k3s"), "kubectl",
            "--kubeconfig=" + config["kubeconfig"], "--server=" + server,
            "--request-timeout=6s", "get", "--raw=/readyz"],
            capture_output=True, text=True, timeout=10)
        outcomes.append(result.returncode == 0 and result.stdout.strip() == "ok")
    return all(outcomes)


def distinct_other_voters(config, run):
    """Bind the two endpoints to actual, distinct peer voters, excluding this node."""
    try:
        result = run([config.get("k3s_binary", "/usr/local/bin/k3s"), "kubectl",
            "--kubeconfig=" + config["kubeconfig"], "--server=" + config["other_api_servers"][0],
            "--request-timeout=6s", "get", "nodes", "-o", "json"],
            capture_output=True, text=True, timeout=10)
        if result.returncode:
            return False
        voters = {}
        for node in json.loads(result.stdout)["items"]:
            if ("node-role.kubernetes.io/etcd" not in node["metadata"].get("labels", {})
                    or not any(c.get("type") == "EtcdIsVoter" and c.get("status") == "True"
                               for c in node["status"].get("conditions", []))):
                continue
            addresses = set()
            for item in node["status"].get("addresses", []):
                if item["type"] in ("InternalIP", "ExternalIP"):
                    addresses.add(ipaddress.ip_address(item["address"]))
            voters[node["metadata"]["name"]] = addresses
        local_name = config.get("local_node_name", socket.gethostname().split(".")[0])
        if local_name not in voters or len(voters) != 3:
            return False
        selected = []
        for server in config["other_api_servers"]:
            parsed = urlsplit(server)
            resolved = {ipaddress.ip_address(entry[4][0].split("%")[0]) for entry in
                        socket.getaddrinfo(parsed.hostname, parsed.port or 6443, type=socket.SOCK_STREAM)}
            if not resolved or resolved & voters[local_name]:
                return False
            matches = [name for name, addresses in voters.items()
                       if name != local_name and resolved <= addresses]
            if len(matches) != 1:
                return False
            selected.append(matches[0])
        return len(set(selected)) == 2
    except Exception:
        return False


def attempt(config, apply=False, run=subprocess.run, probe=kodi_idle, requested=pending_reboot,
            before_reboot=lambda state: None):
    def outcome(status, reason, code):
        return {"status": status, "reason": reason, "mode": "apply" if apply else "check"}, code
    if not requested():
        return outcome("not_needed", "no_pending_request", 0)
    if not clock_synchronized(run):
        return outcome("deferred", "clock_not_synchronized", 10)
    try:
        if not probe(config):
            return outcome("deferred", "playback_active", 10)
    except Exception:
        return outcome("deferred", "kodi_unavailable", 10)
    if not distinct_other_voters(config, run):
        return outcome("deferred", "other_voter_identity_uncertain", 10)
    if not peers_ready(config, run):
        return outcome("deferred", "other_voters_not_ready", 10)
    # Reconfirm playback after API checks, immediately before requesting reboot.
    try:
        if not probe(config):
            return outcome("deferred", "playback_active", 10)
    except Exception:
        return outcome("deferred", "kodi_unavailable", 10)
    if not clock_synchronized(run):
        return outcome("deferred", "clock_not_synchronized", 10)
    if not apply:
        return outcome("ready", "all_guards_passed", 0)
    if not requested():
        return outcome("not_needed", "request_cleared", 0)
    before_reboot(outcome("requesting_reboot", "all_guards_passed", 0)[0])
    result = run(["systemctl", "reboot"], capture_output=True, text=True, timeout=10)
    if result.returncode:
        return outcome("error", "reboot_request_failed", 20)
    return outcome("reboot_requested", "all_guards_passed", 0)


def write_state(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    directory = os.open(STATE.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    name = ".reboot-state-" + uuid.uuid4().hex
    try:
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=directory)
        with os.fdopen(fd, "w") as output:
            json.dump(dict(state, checked_at=datetime.datetime.now(datetime.timezone.utc).isoformat()), output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(name, STATE.name, src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        os.close(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=CONFIG)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        if os.geteuid() != 0:
            raise GuardError("root_required")
        if pending_reboot():
            config = validate_config(json.loads(private_regular(args.config, private=True)))
            private_regular(config["kubeconfig"], private=True, limit=1024 * 1024)
            state, code = attempt(config, args.apply, before_reboot=write_state)
        else:
            state, code = {"status": "not_needed", "reason": "no_pending_request",
                           "mode": "apply" if args.apply else "check"}, 0
    except Exception:
        state, code = {"status": "error", "reason": "guard_unavailable",
                       "mode": "apply" if args.apply else "check"}, 20
    try:
        write_state(state)
    except Exception:
        state, code = {"status": "error", "reason": "state_write_failed"}, 20
    print(json.dumps(state))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
