"""Render a small internal Prometheus/Alertmanager foundation from private stdin.

Required JSON: prometheus_image, alertmanager_image, targets. Each target has
name, host, status_port (default 9918), optional node_exporter_port. Images must
be explicitly versioned or digest pinned. No live Kubernetes operations occur.
The rendered manifest contains private target addresses: pipe directly to the
authorised cluster or save on NAS, never in the source repository.
"""

import ipaddress
import json
import re
import sys


NAMESPACE = "homelab-monitoring"


def image_ref(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_./:@-]+", value):
        raise ValueError("Invalid image reference")
    if "@sha256:" in value:
        if not re.fullmatch(r".+@sha256:[0-9a-f]{64}", value):
            raise ValueError("Invalid image digest")
    elif ":" not in value.rsplit("/", 1)[-1] or value.rsplit(":", 1)[-1] == "latest":
        raise ValueError("Pin a version or digest; latest is not allowed")
    return value


def target_address(target, key, default=None):
    host = target["host"]
    try:
        address = ipaddress.ip_address(host)
        if address.version != 4 or not address.is_private or address.is_unspecified or address.is_loopback:
            raise ValueError("Exporter targets must be private LAN IPv4 hosts")
    except ValueError:
        # Explicit LAN DNS names only; no provider/webhook URLs or credentials.
        if not isinstance(host, str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.(?:home\.arpa|local)", host):
            raise ValueError("Exporter targets must use private LAN addresses or local DNS")
    port = target.get(key, default)
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ValueError("Invalid exporter port")
    return f"{host}:{port}"


def rules():
    def rule(name, expr, severity, summary, duration="2m"):
        return {"alert": name, "expr": expr, "for": duration,
                "labels": {"severity": severity}, "annotations": {"summary": summary}}
    def observed(source):
        return ('(homelab_status_source_healthy{source="' + source + '"} and on(instance, source) '
                '(homelab_status_source_fresh{source="' + source + '"} == 1))')
    def none_healthy(source):
        values = observed(source)
        return '(max(' + values + ') == 0) or absent(' + values + ')'
    def any_degraded(source):
        values = observed(source)
        return '(min(' + values + ') == 0) or absent(' + values + ')'
    core_observers = '(homelab_status_source_healthy{source=~"cluster_api|cluster_quorum"} and on(instance, source) (homelab_status_source_fresh == 1))'
    return {"groups": [{"name": "homelab-operational", "rules": [
        rule("HomelabStatusExporterMissing", 'up{job="homelab-status"} == 0', "critical", "Operational monitoring is unreachable on {{ $labels.node }}"),
        rule("HomelabStatusStale", 'homelab_status_source_fresh == 0', "warning", "{{ $labels.source }} status is missing or stale on {{ $labels.node }}"),
        rule("HomelabSourceUnhealthy", '(homelab_status_source_healthy{source!~"vpn|cluster_api|cluster_nodes|cluster_quorum|cluster_voters|qbittorrent_authentication"} == 0) and on(instance, source) (homelab_status_source_fresh == 1)', "warning", "{{ $labels.source }} reports failure on {{ $labels.node }}", "1m"),
        rule("HomelabHealthFrontendUnconfirmed", none_healthy('frontend_health'), "critical", "No fresh healthy observer confirms the health dashboard", "1m"),
        rule("HomelabAlarmFrontendUnconfirmed", none_healthy('frontend_alarms'), "critical", "No fresh healthy observer confirms the alarm wall", "1m"),
        rule("HomelabAudiobookshelfFrontendUnconfirmed", none_healthy('frontend_audiobookshelf'), "critical", "No fresh healthy observer confirms Audiobookshelf", "1m"),
        rule("HomelabDownloaderFrontendUnconfirmed", none_healthy('frontend_qbittorrent'), "critical", "No fresh healthy observer confirms the downloader", "1m"),
        rule("HomelabDownloaderAuthenticationDisabled", 'min((' + observed('qbittorrent_authentication') + ' == 0) and on(instance) (' + observed('frontend_qbittorrent') + ' == 1)) == 0', "warning", "Downloader API allows unauthenticated LAN access", "1m"),
        rule("HomelabClusterAPIUnconfirmed", none_healthy('cluster_api'), "critical", "No fresh healthy cluster API observer is reporting", "1m"),
        rule("HomelabClusterQuorumUnconfirmed", none_healthy('cluster_quorum'), "critical", "No fresh observer confirms a linearizable datastore read", "1m"),
        rule("HomelabClusterNodesDegraded", any_degraded('cluster_nodes'), "warning", "Cluster node readiness or expected membership is degraded", "1m"),
        rule("HomelabClusterVotersDegraded", any_degraded('cluster_voters'), "warning", "Control-plane voter membership or failure margin is degraded", "1m"),
        rule("HomelabClusterObserverDegraded", '(min by(source) (' + core_observers + ') == 0) and on(source) (max by(source) (' + core_observers + ') == 1)', "warning", "An observer reports a degraded {{ $labels.source }} check while another remains healthy", "2m"),
        rule("HomelabVPNUnavailable", '(homelab_vpn_connected == 0) and on(instance, source) (homelab_status_source_fresh == 1)', "warning", "VPN unavailable on {{ $labels.node }}; required Internet traffic should be blocked", "30s"),
        rule("HomelabVPNGuardMissing", '(homelab_vpn_guard_enforced == 0) and on(instance, source) (homelab_status_source_fresh == 1)', "critical", "VPN egress guard is not confirmed on {{ $labels.node }}", "0s"),
        rule("HomelabVPNDirectFallback", '(homelab_vpn_direct_fallback == 1) and on(instance, source) (homelab_status_source_fresh == 1)', "critical", "Unexpected direct Internet fallback on {{ $labels.node }}", "0s"),
        rule("HomelabVPNDoubleHopMissing", '(homelab_vpn_double_vpn == 0) and on(instance, source) (homelab_vpn_connected == 1) and on(instance, source) (homelab_status_source_fresh == 1)', "critical", "Connected VPN is not confirmed as the required Double VPN category on {{ $labels.node }}", "30s"),
        rule("HomelabNodeExporterMissing", 'up{job="node"} == 0', "warning", "Host metrics are unreachable on {{ $labels.node }}"),
        rule("HomelabLowMemory", 'node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes < 0.1', "warning", "Less than 10% memory available on {{ $labels.node }}", "10m"),
        rule("HomelabLocalDiskSpaceLow", '(node_filesystem_avail_bytes{fstype=~"ext4|xfs|btrfs|f2fs",mountpoint!~"/run/.*|/var/lib/kubelet/.*"} / node_filesystem_size_bytes < 0.1) and (node_filesystem_readonly == 0)', "warning", "Local disk space below 10% on {{ $labels.node }}", "10m"),
        rule("HomelabMonitoringHeartbeat", 'vector(1)', "info", "Monitoring rule evaluation is running", "0s"),
    ]}]}


def render(settings):
    images = {name: image_ref(settings[name + "_image"]) for name in ("prometheus", "alertmanager")}
    targets = settings["targets"]
    if not isinstance(targets, list) or not targets or len(targets) > 64:
        raise ValueError("Provide one to 64 inspected host targets")
    status_targets, node_targets, names = [], [], set()
    for target in targets:
        name = target["name"]
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name) or name in names:
            raise ValueError("Provide unique, valid node labels")
        names.add(name)
        labels = {"node": name}
        status_targets.append({"targets": [target_address(target, "status_port", 9918)], "labels": labels})
        if "node_exporter_port" in target:
            node_targets.append({"targets": [target_address(target, "node_exporter_port")], "labels": labels})
    prom_config = {
        "global": {"scrape_interval": "30s", "evaluation_interval": "30s", "external_labels": {"cluster": "homelab"}},
        "rule_files": ["/etc/prometheus/rules.json"],
        # Send to EACH peer; an Alertmanager load-balancer is not the HA pattern.
        "alerting": {"alertmanagers": [{"static_configs": [{"targets": [f"alertmanager-{i}.alertmanager:9093" for i in range(2)]}]}]},
        "scrape_configs": [
            {"job_name": "homelab-status", "scrape_timeout": "5s", "static_configs": status_targets},
            {"job_name": "prometheus", "static_configs": [{"targets": ["localhost:9090"]}]},
        ],
    }
    if node_targets:
        prom_config["scrape_configs"].append({"job_name": "node", "scrape_timeout": "5s", "static_configs": node_targets})
    am_config = {
        "global": {"resolve_timeout": "3m"},
        "route": {"receiver": "local-ui", "group_by": ["alertname", "node"], "group_wait": "15s", "group_interval": "2m", "repeat_interval": "4h",
                  "routes": [{"matchers": ['alertname="HomelabMonitoringHeartbeat"'], "receiver": "local-ui"}]},
        # Home Assistant pulls the read-only wall; no HA token or remote push
        # receiver is stored in Alertmanager.
        "receivers": [{"name": "local-ui"}],
        "inhibit_rules": [{"source_matchers": ['alertname="HomelabStatusExporterMissing"'],
                           "target_matchers": ['alertname=~"HomelabStatusStale|HomelabSourceUnhealthy|HomelabVPN.*"'], "equal": ["node"]}],
    }
    def metadata(name, labels=None):
        result = {"name": name, "namespace": NAMESPACE}
        if labels:
            result["labels"] = labels
        return result
    items = [{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NAMESPACE}},
             {"apiVersion": "v1", "kind": "ConfigMap", "metadata": metadata("prometheus"),
              "data": {"prometheus.yml": json.dumps(prom_config), "rules.json": json.dumps(rules())}},
             {"apiVersion": "v1", "kind": "ConfigMap", "metadata": metadata("alertmanager"), "data": {"alertmanager.yml": json.dumps(am_config)}}]
    for app in ("prometheus", "alertmanager"):
        port = 9090 if app == "prometheus" else 9093
        args = (["--config.file=/etc/prometheus/prometheus.yml", "--storage.tsdb.path=/data", "--storage.tsdb.retention.time=6h", "--web.listen-address=:9090"]
                if app == "prometheus" else ["--config.file=/etc/alertmanager/alertmanager.yml", "--storage.path=/data", "--web.listen-address=:9093", "--cluster.listen-address=0.0.0.0:9094", "--cluster.advertise-address=$(POD_IP):9094", *[f"--cluster.peer=alertmanager-{i}.alertmanager:9094" for i in range(2)]])
        pod = {
            "automountServiceAccountToken": False,
            "nodeSelector": {"homelab.local/workloads": "enabled"},
            "securityContext": {"runAsNonRoot": True, "runAsUser": 65534, "runAsGroup": 65534, "fsGroup": 65534, "seccompProfile": {"type": "RuntimeDefault"}},
            "affinity": {"podAntiAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": [{"labelSelector": {"matchLabels": {"app": app}}, "topologyKey": "kubernetes.io/hostname"}]}},
            "containers": [{"name": app, "image": images[app], "args": args,
                            "env": [{"name": "POD_IP", "valueFrom": {"fieldRef": {"fieldPath": "status.podIP"}}}],
                            "ports": [{"name": "http", "containerPort": port}] + ([{"name": "gossip", "containerPort": 9094}, {"name": "gossip-udp", "containerPort": 9094, "protocol": "UDP"}] if app == "alertmanager" else []),
                            "resources": {"requests": {"cpu": "50m", "memory": "128Mi" if app == "prometheus" else "32Mi"}, "limits": {"cpu": "500m", "memory": "512Mi" if app == "prometheus" else "128Mi"}},
                            "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                            "readinessProbe": {"httpGet": {"path": "/-/ready", "port": "http"}, "initialDelaySeconds": 5, "periodSeconds": 10},
                            "livenessProbe": {"httpGet": {"path": "/-/healthy", "port": "http"}, "initialDelaySeconds": 30, "periodSeconds": 15},
                            "volumeMounts": [{"name": "config", "mountPath": "/etc/" + app, "readOnly": True}, {"name": "data", "mountPath": "/data"}]}],
            "volumes": [{"name": "config", "configMap": {"name": app}}, {"name": "data", "emptyDir": {"sizeLimit": "2Gi" if app == "prometheus" else "64Mi"}}],
        }
        spec = {"replicas": 2, "selector": {"matchLabels": {"app": app}}, "template": {"metadata": {"labels": {"app": app}}, "spec": pod}}
        if app == "alertmanager":
            spec["serviceName"] = "alertmanager"
            spec["podManagementPolicy"] = "Parallel"
        items.append({"apiVersion": "apps/v1", "kind": "Deployment" if app == "prometheus" else "StatefulSet", "metadata": metadata(app), "spec": spec})
        items.append({"apiVersion": "v1", "kind": "Service", "metadata": metadata(app),
                      "spec": {"selector": {"app": app}, "ports": [{"name": "http", "port": port, "targetPort": "http"}] + ([{"name": "gossip", "port": 9094, "targetPort": "gossip"}, {"name": "gossip-udp", "port": 9094, "targetPort": "gossip-udp", "protocol": "UDP"}] if app == "alertmanager" else []), **({"clusterIP": "None", "publishNotReadyAddresses": True} if app == "alertmanager" else {})}})
        items.append({"apiVersion": "policy/v1", "kind": "PodDisruptionBudget", "metadata": metadata(app), "spec": {"minAvailable": 1, "selector": {"matchLabels": {"app": app}}}})
    # No NodePort, hostPort or Ingress: review authenticated wall/HA access later.
    # Egress is host-VPN controlled; namespace ingress is limited to its own pods.
    items.append({"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": metadata("internal-monitoring"),
                  "spec": {"podSelector": {}, "policyTypes": ["Ingress"], "ingress": [{"from": [{"podSelector": {}}], "ports": [{"port": p, "protocol": protocol} for p, protocol in [(9090, "TCP"), (9093, "TCP"), (9094, "TCP"), (9094, "UDP")]]}]}})
    return {"apiVersion": "v1", "kind": "List", "items": items}


def main():
    print(json.dumps(render(json.load(sys.stdin)), separators=(",", ":")))


if __name__ == "__main__":
    main()
