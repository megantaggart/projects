# Monitoring foundation implementation

This generic source contains no live addresses, credentials or medical records.
The initial internal services and two host exporters were deployed on 3 December
2026. Private targets, digest pins and actual acceptance results are retained on
NAS under `review/infrastructure/monitoring`. The local Home Assistant pull
integration and native dashboard are now installed and tested separately below.

The initial deployment uses official Prometheus 3.16.0 and Alertmanager 0.35.1
images, verified and pinned by registry digest. All four pods became Ready with
zero restarts; each component's pair occupied two distinct application hosts.
Both Alertmanagers reported two gossip peers and received active alerts. Four
configured scrape targets were healthy: two operational exporters, one existing
node exporter and Prometheus itself. This does not establish all-host coverage
or a host-loss acceptance test. Operational receipt exporters and service/clock
probes were subsequently installed on all five hosts, with Prometheus expanded
to five operational targets plus the existing cp01 node exporter and self-scrape.
Full CPU/memory/disk exporter coverage is still limited to cp01. Actual expanded
scrape and reboot observations are retained in `all-host-coverage.json` on NAS.
The expanded check passed with seven of seven scrape targets healthy, six
monitoring/wall pods Ready and all five hosts shown on the wall. Four VPN sources
were still unconfigured at that point, correctly producing unknown status rather
than an all-clear. Dell's exporter and probe restarted after its VPN acceptance
reboot. Its brief scrape failure recovered with node/network recovery; UFW was
inactive, not the cause. Narrow future UFW rules for port 9918 were staged without
enabling UFW. No VPN routing/firewall tables were changed by monitoring work.

## Read-only alarm wall

The separate [alarm wall](../alarm-wall/README.md) now has two Ready application
replicas on distinct hosts. Its wall LAN virtual address uses port 19091 and has
passed serving-host failover acceptance. The original supervised host-bound wall
view remains available separately; the Prometheus administration view still uses
a supervised private host bind on port 19090. The wall has
critical/warning/unknown counts, source freshness, large filter/detail controls
and an explicit disconnected state. It exposes no mutation or arbitrary proxy
route. The [HA REST-pull package and native cards](home-assistant-alarms.md) are
installed. HA configuration validation, six live entities, a native dashboard
and an unavailable/recovery test passed. The independent Dell kiosk is installed;
physical pen input remains a separate acceptance check.

The wall's LAN ingress policy also accepts only the reviewed individual node
CNI/Flannel interface /32 addresses needed for node-origin service translation.
The wider pod subnet is not permitted. TCP-header and policy-counter evidence
identified the missing translated sources before these scoped additions. Both
independent observers now check the redundant health and wall addresses; all
twelve checks passed after sixteen repeated operational frontend requests.

## Collector operational warning

Pi03 now has a separate read-only NAS status adapter for the automatic scale
collector. It opens only `devices/withings-collector-status.json`, verifies the
opened descriptor belongs to a network filesystem, bounds input size and refuses
symlink paths. It never opens the database, captures, discovery logs or device
keys. Only a publication timestamp and boolean health flags reach local metrics.

The collector publishes `updated_at` approximately every five seconds even while
idle. The adapter uses that publication heartbeat with a 90-second freshness
window; it does not infer faults from the age of the last weigh-in or last
successful capture. Ready health, no pending backlog, no consecutive failures
and a current publication are all required for healthy status. Missing NAS or an
invalid/stale publication immediately yields an unknown/stale receipt.

The adapter has its own 30-second timer and bounded oneshot unit, independent of
the clock/service checks. Its filesystem is read-only except for the boolean
runtime receipt directory; swap and core dumps are disabled. A read/search-only
DAC capability permits access to the collector-user-owned NAS file without
changing NAS permissions. Standard output/error are discarded, and no raw error
messages or payloads are copied to local storage.

The previously latched reader warning is deliberately retained. Adding this
adapter does not modify the collector status or clear pending backlog/failure
state. A genuine successful capture must satisfy the collector's existing recovery
rules before its operational warning resolves. Private install and wall acceptance
receipts are `collector-adapter-*.json` and `collector-warning-acceptance.json` on NAS.

## Host receipt exporter

`tools/status_exporter.py` is a standard-library, unprivileged HTTP exporter.
Configure an explicit private host bind address, explicit allowed scraper subnets
and named local operational receipts. Listen on port 9918 by default. Restrict
the host firewall to the inspected monitoring sources as well as using the
exporter's application allowlist. Never forward this port from the router.

Deploy its executable root-owned and a dedicated unprivileged service account.
Its configuration must be root-managed. Recommended service hardening includes
`NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`,
`PrivateDevices=yes`, `RestrictAddressFamilies=AF_INET AF_UNIX`, and an empty
capability bounding set. The exporter reads receipts; it must not execute root
commands, inspect application databases or follow paths into health storage.

Example configuration uses only loopback and synthetic source paths:

```json
{
  "bind": "127.0.0.1",
  "port": 9918,
  "allow_clients": ["127.0.0.1/32"],
  "sources": {
    "vpn": {
      "path": "/run/homelab-vpn/status.json",
      "kind": "vpn",
      "max_age_seconds": 90
    },
    "updates": {
      "path": "/run/homelab-status/updates.json",
      "max_age_seconds": 129600
    }
  }
}
```

Root-owned producers must write a temporary file and atomically rename it into
place, readable by the exporter and not writable by other users. A general
receipt is `{"timestamp": 1234567890, "healthy": true}`. The Unix timestamp is
when the condition was actually checked, never an exporter's polling time.

VPN receipts additionally require four boolean fields:

- `connected`: a fresh successful tunnel/egress check, not just a running process.
- `double_vpn`: the selected endpoint's provider Double VPN category has been
  verified. This does not imply independent observation of both provider hops.
- `guard_enforced`: the fail-closed egress guard is confirmed installed and
  enforcing. It can remain true while the tunnel is disconnected.
- `direct_fallback`: unexpected service egress bypassing the VPN. Its presence
  raises a critical alarm under the current no-fallback policy.

The producer's `healthy` field should reflect the complete required condition.
The exporter treats absent, malformed, oversized, untrusted, future-dated or stale
receipts as unknown/unhealthy. Extra fields are never exported. Source names are
restricted, rather than turning arbitrary application messages into labels.
`/healthz` proves only that the exporter answers; source freshness must be checked
using the metrics. Root must publish receipts after reboot; missing files do not
reuse an old healthy state.

`tools/status_probe.py` supplies root-run checks for a named local systemd service
and Chrony synchronisation. `tools/monitoring_node.py` installs it and the
unprivileged exporter with hardened systemd units on an inspected node. It does
not modify the VPN, read application databases or probe NAS health records.
Two voting hosts now run [continuous API, node, quorum and fixed frontend
checks](availability-checks.md). The downloader and active Audiobookshelf owner's
recurring backups supply monitored freshness/health receipts. Only the active
owner's backup is attached; a future owner handover must move that source rather
than treating an inactive-host skip as success. Other backup types, update
completion, further application endpoints and device collectors still need
explicit adapters exposing only operational booleans/timestamps.
Pi03's scale collector adapter is described above. A successful import
must not export a weight or lab value.
Do not configure a missing adapter as green or mark an absent measurement as a
fault without an agreed measurement schedule.

## Internal cluster services

`tools/render_monitoring.py` takes private JSON on stdin with `prometheus_image`,
`alertmanager_image` and a `targets` list. Images require version or digest pins.
Each target has a unique `name`, private LAN `host`, optional `status_port` and
optional `node_exporter_port`. Supply inspected addresses and currently verified
images at deployment. Never save rendered private manifests in this repository.

The result is a Kubernetes JSON List containing two Prometheus instances and two
gossip-connected Alertmanager instances. Ordinary application hosts are selected;
Pi control-plane taints are not tolerated. Each component's replicas require
different hosts. Prometheus sends alerts to both Alertmanager peers directly.

Cluster Services are internal only, with no host port, NodePort, external IP or Ingress.
The namespace ingress policy permits only its own pods. To review initially, use
an authenticated administrator's local-only `kubectl port-forward`. The initial
LAN read-only Prometheus view instead uses a supervised port-forward bound to
the inspected private host address; writable Prometheus admin/lifecycle APIs
remain disabled. This entry point depends on that host and is not a redundant
LAN address. Alertmanager's writable administrative UI remains internal.
Broader access to administrative interfaces requires authenticated ingress and a
matching network policy. The read-only wall and installed HA REST pull do not
expose Alertmanager's mutation interface.

The rules cover exporter loss, stale or failed operational receipts, VPN
outage/guard failure/direct fallback, optional node-exporter loss, low memory and
low local disk space. They also produce a monitoring heartbeat. Fresh observations
from independent API/quorum observers are combined without accepting stale
healthy state. Coverage beyond the installed adapters is not implied by an empty
alarm list.

This foundation intentionally has no dependency on NAS for live alert evaluation.
Prometheus keeps six hours of transient history. Alertmanager silences and
notification state are also transient; active rules repopulate alarms following
restart. No persistent alarm history or external notification receiver is
configured. Home Assistant independently pulls the read-only wall every fifteen
seconds and marks failed or stale responses as a critical connection problem.

## Acceptance before claiming readiness

1. Run `promtool check config` and `promtool check rules` using the selected
   Prometheus image, and `amtool check-config` using the selected Alertmanager.
2. Verify all intended sources are scraped and identify deliberately absent
   adapters. An empty alarm list must not be described as complete coverage.
3. Inject synthetic failure, malformed/stale receipts, blocked VPN and recovery.
4. Stop one monitoring host and verify rule evaluation plus alarm visibility.
5. Recheck the installed Home Assistant package's freshness alarm after relevant
   changes. Its live unavailable/recovery test passed. The current wall has no
   acknowledgement control; any future acknowledgement must remain distinct
   from resolution.

References: [Prometheus configuration](https://prometheus.io/docs/prometheus/latest/configuration/configuration/),
[Alertmanager HA](https://prometheus.io/docs/alerting/latest/high_availability/),
[Home Assistant MQTT sensors](https://www.home-assistant.io/integrations/sensor.mqtt/).
