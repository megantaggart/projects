"""Render a prepared, single-host downloader Pod from private JSON settings.

Default replicas are zero. Activation is a separate coordinated operation after
the former Docker owner is stopped, its restart policy disabled and state saved.
This renderer does not provision secrets, import images, mount NAS, fence a node
or perform any Kubernetes operation. It keeps the existing five-part namespace.
"""
from __future__ import annotations

import ipaddress
import json
from pathlib import PurePosixPath
import re
import sys


ROLES = {"vpn", "qbittorrent", "maintenance", "search-browser", "search-tor"}
ALLOWED_ENVIRONMENT = {
    "vpn": {"VPN_SERVICE_PROVIDER", "VPN_TYPE", "OPENVPN_PROTOCOL", "SERVER_CATEGORIES",
            "OPENVPN_USER_SECRETFILE", "OPENVPN_PASSWORD_SECRETFILE", "SERVER_HOSTNAMES",
            "OPENVPN_ENDPOINT_IP", "OPENVPN_ENDPOINT_PORT", "FIREWALL_INPUT_PORTS",
            "FIREWALL_OUTBOUND_SUBNETS", "DNS_UPSTREAM_RESOLVER_TYPE", "DNS_UPSTREAM_RESOLVERS",
            "DNS_REBINDING_PROTECTION_EXEMPT_HOSTNAMES", "TZ", "LOG_LEVEL", "HTTP_CONTROL_SERVER_LOG"},
    "qbittorrent": {"HOME", "QBT_LEGAL_NOTICE", "QBT_WEBUI_PORT", "QBT_TORRENTING_PORT", "QBT_EULA", "TZ", "UMASK"},
    "maintenance": {"QB_USERNAME", "QB_PASSWORD_FILE", "STALL_SECONDS", "HISTORY_LIMIT",
                    "STATE_FILE", "TRACKER_STATE_FILE", "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED"},
    "search-browser": {"HOME", "HOST", "PORT", "PROXY_URL", "LOG_HTML", "LOG_LEVEL", "TZ"},
    "search-tor": set(),
}
ALLOWED_MOUNTS = {
    "vpn": {"/iptables/post-rules.txt", "/run/secrets/openvpn_user", "/run/secrets/openvpn_password"},
    "qbittorrent": {"/config", "/downloads", "/app/start-qbittorrent.sh"},
    "maintenance": {"/state", "/app/maintenance.py", "/app/public_trackers.py", "/run/secrets/qb_password"},
    "search-browser": set(), "search-tor": set(),
}
REQUIRED_PROOFS = {"old_owner_stopped", "old_restart_disabled", "final_snapshot_verified",
                   "nas_downloads_verified", "host_vpn_guard_verified", "images_imported_verified"}
NETWORK_GUARD = '''awk '
$5 == "/downloads" { for (i=1;i<=NF;i++) if ($i == "-") { fs=$(i+1); if (fs == "cifs" || fs == "nfs" || fs == "nfs4") ok=1 } }
END { exit !ok }' /proc/self/mountinfo || exit 78
exec "$@" >/dev/null 2>&1
'''


def image_identity(value):
    if not isinstance(value, str) or not (
        re.fullmatch(r"[a-zA-Z0-9./:_-]+@sha256:[0-9a-f]{64}", value)
        or re.fullmatch(r"homelab/[a-z0-9._/-]+:sha256-[0-9a-f]{64}", value)
    ):
        raise ValueError("A pre-imported content-addressed image identity is required")
    return value


def absolute_path(value):
    if not isinstance(value, str) or not value.startswith("/") or value == "/" or any(c in value for c in "\n\r\x00\\"):
        raise ValueError("Expected a scoped absolute host path")
    path = PurePosixPath(value)
    if ".." in path.parts or str(path) != value or path.parts[1] in {"proc", "sys", "dev"}:
        raise ValueError("Host path is not a scoped application path")
    return value


def render(settings, *, active=False, handover=None):
    if active and (not isinstance(handover, dict) or any(handover.get(key) is not True for key in REQUIRED_PROOFS)):
        raise ValueError("Activation requires the coordinated former-owner handover proof")
    namespace = settings.get("namespace", "homelab-downloads")
    node = settings["node"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", namespace) or not re.fullmatch(r"k3s-[a-z0-9-]+", node):
        raise ValueError("Expected scoped namespace and inspected application node")
    definitions = settings["containers"]
    host_double = settings.get("internet_mode") == "host-double-vpn"
    split_core = settings.get("bundle_layout") == "core-with-search-service"
    if split_core and not host_double:
        raise ValueError("The split core requires the guarded host Double VPN")
    expected_roles = {"qbittorrent", "maintenance"} if split_core else ROLES - {"vpn"} if host_double else ROLES
    if {item["role"] for item in definitions} != expected_roles or len(definitions) != len(expected_roles):
        raise ValueError("Preserve every reviewed downloader application")
    if host_double and settings.get("host_guard_boot_dependency") is not True:
        raise ValueError("Host Double VPN requires an installed kubelet boot guard dependency")
    port = settings["webui_port"]
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ValueError("Expected the inspected nonprivileged WebUI port")
    uid, gid = settings.get("uid", 1000), settings.get("gid", 1000)
    if any(isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535 for value in (uid, gid)):
        raise ValueError("Downloader applications must retain nonroot ownership")
    clients = [str(ipaddress.IPv4Network(value, strict=True)) for value in settings["client_cidrs"]]
    private_ranges = [ipaddress.IPv4Network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
    if not clients or any(not any(ipaddress.IPv4Network(value).subnet_of(network) for network in private_ranges) for value in clients):
        raise ValueError("Downloader WebUI ingress must be explicit private networks")
    volumes = [] if host_double else [{"name": "tun", "hostPath": {"path": "/dev/net/tun", "type": "CharDevice"}}]
    applications, vpn = [], None
    for definition in sorted(definitions, key=lambda item: item["role"]):
        role = definition["role"]
        role_uid, role_gid = definition.get("uid", uid), definition.get("gid", gid)
        if role != "vpn" and any(isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535 for value in (role_uid, role_gid)):
            raise ValueError("Preserve nonroot ownership for each application image")
        environment = definition.get("environment", {})
        if not isinstance(environment, dict) or set(environment) - ALLOWED_ENVIRONMENT[role] or any(not isinstance(value, str) or "\x00" in value for value in environment.values()):
            raise ValueError("Only reviewed nonsecret environment and secret-file references are accepted")
        if host_double and role == "qbittorrent":
            for key in ("QBT_WEBUI_PORT",):
                value = environment.get(key, "")
                if not value.isdecimal() or not 1024 <= int(value) <= 65535:
                    raise ValueError("Preserve the inspected nonsecret qBittorrent WebUI port")
            torrent_port = environment.get("QBT_TORRENTING_PORT", "")
            if torrent_port and (not torrent_port.isdecimal() or not 1024 <= int(torrent_port) <= 65535):
                raise ValueError("Preserve an inspected valid torrent port when supplied")
            if int(environment["QBT_WEBUI_PORT"]) != port:
                raise ValueError("The entrypoint WebUI port must match its Service")
        mounts, seen = [], set()
        for index, mount in enumerate(definition["mounts"]):
            destination = mount["destination"]
            if destination not in ALLOWED_MOUNTS[role] or destination in seen:
                raise ValueError("Unexpected downloader mount")
            seen.add(destination)
            writable = destination in {"/config", "/downloads", "/state"}
            if mount.get("writable", False) != writable:
                raise ValueError("Code and secret-file mounts must remain read-only")
            name = f"{role}-{index}"
            kind = "Directory" if writable else "File"
            volumes.append({"name": name, "hostPath": {"path": absolute_path(mount["source"]), "type": kind}})
            mounts.append({"name": name, "mountPath": destination, "readOnly": not writable})
        if seen != ALLOWED_MOUNTS[role]:
            raise ValueError("A required existing downloader mount is missing")
        # Keep temporary container state separate; no downloaded data lives here.
        temporary = role + "-tmp"
        volumes.append({"name": temporary, "emptyDir": {"sizeLimit": "256Mi"}})
        mounts.append({"name": temporary, "mountPath": "/tmp"})
        container = {"name": role, "image": image_identity(definition["image"]),
                     "imagePullPolicy": "Never", "volumeMounts": mounts,
                     "env": [{"name": key, "value": value} for key, value in sorted(environment.items())],
                     "securityContext": {"runAsUser": role_uid, "runAsGroup": role_gid, "runAsNonRoot": True,
                                         "allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
                     "resources": {"requests": {"cpu": "50m", "memory": "96Mi"},
                                   "limits": {"memory": "768Mi"}}}
        command = definition.get("command")
        if command is not None:
            if not command or any(not isinstance(value, str) or not value or "\x00" in value for value in command):
                raise ValueError("Invalid preserved entry command")
            container["command"] = command
        if role == "vpn":
            for value in environment.get("FIREWALL_OUTBOUND_SUBNETS", "").split(","):
                if value and not any(ipaddress.IPv4Network(value).subnet_of(network) for network in private_ranges):
                    raise ValueError("VPN direct subnet exceptions must remain private")
            required = {"VPN_SERVICE_PROVIDER": "nordvpn", "VPN_TYPE": "openvpn",
                        "SERVER_CATEGORIES": "Double VPN", "OPENVPN_USER_SECRETFILE": "/run/secrets/openvpn_user",
                        "OPENVPN_PASSWORD_SECRETFILE": "/run/secrets/openvpn_password"}
            if any(environment.get(key) != value for key, value in required.items()):
                raise ValueError("The downloader requires the retained Nord Double VPN and file credentials")
            container.pop("command", None)
            container["securityContext"] = {"runAsUser": 0, "runAsGroup": 0, "privileged": False,
                 "allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"],
                 "add": ["NET_ADMIN", "NET_RAW", "NET_BIND_SERVICE", "SETUID", "SETGID", "CHOWN", "DAC_OVERRIDE"]}}
            container["volumeMounts"].append({"name": "tun", "mountPath": "/dev/net/tun"})
            container["restartPolicy"] = "Always"
            container["startupProbe"] = {"exec": {"command": ["/gluetun-entrypoint", "healthcheck"]},
                                         "periodSeconds": 5, "timeoutSeconds": 5, "failureThreshold": 60}
            container["readinessProbe"] = {"exec": {"command": ["/gluetun-entrypoint", "healthcheck"]},
                                           "periodSeconds": 10, "timeoutSeconds": 5, "failureThreshold": 2}
            vpn = container
        else:
            if role == "qbittorrent":
                if not command:
                    raise ValueError("Preserve the inspected qBittorrent startup wrapper")
                container["command"] = ["/bin/sh", "-ec", NETWORK_GUARD, "nas-guard", *command]
                container["ports"] = [{"name": "webui", "containerPort": port}]
                container["readinessProbe"] = {"tcpSocket": {"port": "webui"}, "periodSeconds": 5}
            applications.append(container)
    labels = {"app.kubernetes.io/name": "qbittorrent"}
    deployment = {"apiVersion": "apps/v1", "kind": "Deployment",
                  "metadata": {"name": "qbittorrent", "namespace": namespace},
                  "spec": {"replicas": 1 if active else 0, "strategy": {"type": "Recreate"},
                           "selector": {"matchLabels": labels},
                           "template": {"metadata": {"labels": labels}, "spec": {
                               "nodeSelector": {"homelab.local/workloads": "enabled"},
                               "affinity": {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {
                                   "nodeSelectorTerms": [{"matchFields": [{"key": "metadata.name", "operator": "In", "values": [node]}]}]}}},
                               "automountServiceAccountToken": False,
                               "hostNetwork": False, "dnsPolicy": "ClusterFirst" if host_double else "None",
                               "terminationGracePeriodSeconds": 1800,
                               "containers": applications, "volumes": volumes}}}}
    pod_spec = deployment["spec"]["template"]["spec"]
    if not host_double:
        pod_spec.update(initContainers=[vpn], dnsConfig={"nameservers": ["127.0.0.1"]})
    else:
        pod_spec["dnsConfig"] = {"options": [{"name": "ndots", "value": "1"}]}
        deployment["spec"]["template"]["metadata"]["annotations"] = {"homelab.local/internet-mode": "host-double-vpn"}
        if split_core:
            deployment["spec"]["template"]["metadata"]["annotations"]["homelab.local/bundle-layout"] = "core-with-search-service"
    service = {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "qbittorrent", "namespace": namespace},
               "spec": {"type": "ClusterIP", "selector": labels,
                        "ports": [{"name": "http", "port": 80, "targetPort": "webui"}]}}
    policy = {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
              "metadata": {"name": "qbittorrent", "namespace": namespace},
              "spec": {"podSelector": {"matchLabels": labels}, "policyTypes": ["Ingress", "Egress"],
                       "ingress": [{"from": [{"ipBlock": {"cidr": value}} for value in clients],
                                    "ports": [{"protocol": "TCP", "port": port}]}],
                       "egress": [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0",
                                    "except": ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]}}]}]}}
    if host_double:
        proxy = settings.get("host_proxy_cidr")
        if proxy is not None:
            network = ipaddress.IPv4Network(proxy, strict=True)
            if network.prefixlen != 32 or not network.subnet_of(ipaddress.IPv4Network("10.42.0.0/16")):
                raise ValueError("Host proxy ingress must be its inspected single CNI gateway")
            policy["spec"]["ingress"][0]["from"].append({"ipBlock": {"cidr": str(network)}})
        policy["spec"]["egress"].append({"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
            "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}],
            "ports": [{"protocol": protocol, "port": 53} for protocol in ("UDP", "TCP")]})
        if split_core:
            if settings.get("search_namespace") != "homelab-download-search":
                raise ValueError("Use the reviewed private search namespace")
            search_ports = settings.get("search_egress_ports", [])
            if not search_ports or any(type(value) is not int or not 1024 <= value <= 65535 for value in search_ports):
                raise ValueError("Search access needs its inspected TCP ports")
            policy["spec"]["egress"].append({"to": [{"namespaceSelector": {"matchLabels": {
                "kubernetes.io/metadata.name": "homelab-download-search"}}, "podSelector": {"matchLabels": {
                "app.kubernetes.io/name": "torrent-search"}}}], "ports": [{"protocol": "TCP", "port": value}
                for value in sorted(set(search_ports))]})
    return {"apiVersion": "v1", "kind": "List", "items": [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": namespace}}, deployment, service, policy]}


if __name__ == "__main__":
    # CLI preparation cannot activate a downloader accidentally.
    print(json.dumps(render(json.load(sys.stdin)), indent=2))
