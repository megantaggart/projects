"""Render the read-only health dashboard candidate from private JSON on stdin.

This is a renderer, not a deployer. Capture its output on NAS or pipe it directly
to a reviewed kubectl invocation. It never reads records, credentials or kubeconfig.
Before deployment, import the code-only image on the approved nodes and verify
their actual scoped NAS mount identity and permissions. The primary dashboard
already uses K3s; its superseded Docker container stays stopped for reviewed
rollback. Updates must preserve authentication, NAS guards and replica placement.
"""

from __future__ import annotations

import ipaddress
import json
from pathlib import PurePosixPath
import re
import sys


def _name(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", value):
        raise ValueError("Expected a DNS label")
    return value


def resources(config: dict) -> dict:
    """Return code-only K8s objects; all host-specific input stays outside Git."""
    image = config["image"]
    if not isinstance(image, str) or not re.fullmatch(
        r"[a-z0-9./:_-]+(?:@sha256:[a-f0-9]{64}|:k3s-[a-f0-9]{12,64})", image
    ):
        raise ValueError("Use a pinned digest or a code-content-addressed local tag")
    namespace = _name(config.get("namespace", "health-dashboard"))
    nodes = [_name(n) for n in config["eligible_nodes"]]
    if len(set(nodes)) != len(nodes) or len(nodes) < 2:
        raise ValueError("At least two distinct, NAS-verified nodes are required")
    nas_path = config["nas_health_path"]
    if not isinstance(nas_path, str):
        raise ValueError("NAS mount path is required")
    path = PurePosixPath(nas_path)
    if not path.is_absolute() or ".." in path.parts or str(path) != nas_path or not nas_path.startswith("/mnt/"):
        raise ValueError("Use a normalized absolute NAS mount below /mnt")
    data_path = config.get("readonly_data_path", nas_path + "/health-monitor")
    if not isinstance(data_path, str) or data_path != nas_path + "/health-monitor":
        raise ValueError("Scoped dashboard data must use the project subtree")
    hosts = config["allowed_hosts"]
    if not isinstance(hosts, list) or not hosts:
        raise ValueError("Allowed dashboard hostnames are required")
    if any(not isinstance(h, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", h) for h in hosts):
        raise ValueError("Invalid dashboard hostname")
    hosts = sorted(set(hosts + ["localhost", "127.0.0.1"]))
    cidrs = config["client_cidrs"]
    if not isinstance(cidrs, list) or not cidrs:
        raise ValueError("Explicit private ingress CIDRs are required")
    networks = [ipaddress.ip_network(cidr, strict=True) for cidr in cidrs]
    if any(not network.is_private or network.prefixlen == 0 for network in networks):
        raise ValueError("Only private LAN/cluster ingress networks are allowed")
    label = {"app.kubernetes.io/name": "health-dashboard"}
    meta = {"name": "health-dashboard", "namespace": namespace}
    probe = ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz',timeout=4).read()"]
    # Prevent a Python/core dump from persisting an in-memory medical snapshot.
    # Request/error logging is suppressed too; the application's HTTP access log
    # is already disabled. Readiness and process status provide generic telemetry.
    command = (
        "ulimit -c 0 && exec python -c \"from healthdb.runtime_guard import protect_process; protect_process(); "
        "from pathlib import Path; import resource; "
        "assert Path('/sys/fs/cgroup/memory.swap.max').read_text().strip() == '0'; "
        "assert resource.getrlimit(resource.RLIMIT_CORE)[0] == 0; "
        "from healthdb.storage import data_root, require_nas_path; "
        "data_root(); require_nas_path(data_root() / 'dashboard-auth.json').stat(); "
        "from healthdb.dashboard import main; main()\" >/dev/null 2>&1"
    )
    objects = [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": namespace}},
        {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": meta, "spec": {
            "replicas": 2,
            "revisionHistoryLimit": 2,
            "strategy": {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}},
            "selector": {"matchLabels": label},
            "template": {"metadata": {"labels": label}, "spec": {
                "automountServiceAccountToken": False,
                "enableServiceLinks": False,
                "terminationGracePeriodSeconds": 15,
                "nodeSelector": {"homelab.local/workloads": "enabled"},
                "affinity": {
                    "nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [{"matchExpressions": [{"key": "kubernetes.io/hostname", "operator": "In", "values": nodes}]}]}},
                    "podAntiAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": [{"labelSelector": {"matchLabels": label}, "topologyKey": "kubernetes.io/hostname"}]},
                },
                "securityContext": {"runAsNonRoot": True, "runAsUser": 1000, "runAsGroup": 1000, "seccompProfile": {"type": "RuntimeDefault"}},
                "containers": [{
                    "name": "dashboard", "image": image, "imagePullPolicy": "Never",
                    "command": ["sh", "-c", command],
                    "env": [
                        {"name": "HEALTHDB_NAS_ROOT", "value": nas_path},
                        {"name": "HEALTHDB_READONLY_DATA_ROOT", "value": data_path},
                        {"name": "HEALTHDB_ALLOWED_HOSTS", "value": ",".join(hosts)},
                        {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
                        {"name": "PYTHONUNBUFFERED", "value": "1"},
                    ],
                    "ports": [{"name": "http", "containerPort": 8080}],
                    "resources": {"requests": {"cpu": "50m", "memory": "128Mi"}, "limits": {"cpu": "1", "memory": "512Mi"}},
                    "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                    "volumeMounts": [{"name": "nas-health", "mountPath": data_path, "readOnly": True, "mountPropagation": "HostToContainer"}],
                    "startupProbe": {"tcpSocket": {"port": "http"}, "periodSeconds": 2, "failureThreshold": 30},
                    "readinessProbe": {"exec": {"command": probe}, "periodSeconds": 15, "timeoutSeconds": 5, "failureThreshold": 2},
                    "livenessProbe": {"tcpSocket": {"port": "http"}, "periodSeconds": 30, "failureThreshold": 3},
                }],
                "volumes": [{"name": "nas-health", "hostPath": {"path": data_path, "type": "Directory"}}],
            }},
        }},
        {"apiVersion": "v1", "kind": "Service", "metadata": meta, "spec": {"type": "ClusterIP", "selector": label, "ports": [{"name": "http", "port": 8080, "targetPort": "http"}]}},
        {"apiVersion": "policy/v1", "kind": "PodDisruptionBudget", "metadata": meta, "spec": {"minAvailable": 1, "selector": {"matchLabels": label}}},
        {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": meta, "spec": {
            "podSelector": {"matchLabels": label}, "policyTypes": ["Ingress", "Egress"], "egress": [],
            "ingress": [{"from": [{"ipBlock": {"cidr": str(network)}} for network in networks], "ports": [{"protocol": "TCP", "port": 8080}]}],
        }},
    ]
    # Install the policy before admitting the first application pod. Its namespace
    # remains LAN-only until a separately reviewed ingress proxy is available.
    objects = [objects[0], objects[4], *objects[1:4]]
    return {"apiVersion": "v1", "kind": "List", "items": objects}


def main() -> None:
    json.dump(resources(json.load(sys.stdin)), sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
