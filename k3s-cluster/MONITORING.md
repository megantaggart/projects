# Shared alarms and wall display

## Agreed behaviour

Use one shared alarm system across hosts, cluster services and device collectors.
Home Assistant is the wall-display destination. Keep the detailed alarm view
available independently of Home Assistant, and have Home Assistant detect a
missing monitoring heartbeat rather than continuing to show green.

The requested outbound policy is double-hop NordVPN on each cluster host,
selective direct access for OS updates, and direct LAN communication. The user's
latest decision supersedes the earlier fallback discussion: **VPN required, no
direct fallback, and an alarm on failure**, unless they explicitly assign another
policy to an individual service. This includes Audiobookshelf, qBittorrent and
Kodi. Local playback, remote controls, NAS and cluster access remain available.
Restore Internet activity automatically after VPN recovery has been verified.
Include forwarded Docker/K3s traffic, DNS and IPv6 in acceptance checks. See the
[host VPN policy](VPN.md).

The existing downloader VPN was inspected read-only on 3 December 2026. Its
Gluetun container reported healthy, configured for NordVPN, OpenVPN UDP and the
Double VPN server category. Credentials are supplied by mounted secret files.
Configuration and container health alone do not prove both hops or leak freedom.
The inspection made no downloader changes; host rollout is tracked separately.

## Initial alarms

This table describes desired coverage. Only the adapters listed under current
coverage below are connected; listing a condition here does not make it monitored.

| Area | Conditions |
| --- | --- |
| Connectivity | Required VPN unavailable, guard failure, unexpected direct egress; explicit fallback active if later authorised |
| Cluster | Missing node, voter/quorum risk, failed or repeatedly restarting workloads |
| Storage | NAS unavailable, low disk space, mount failures |
| Recovery | Failed or stale backup, failed restore verification |
| Maintenance | Failed OS updates, pending reboot, excessive temperature |
| Time | GPS source unavailable, Internet fallback active, clock unsynchronised |
| Applications | Dashboard, media, download or AI endpoint unavailable |
| Collection | Collector unavailable, repeated capture/import failure, overdue heartbeat |
| Monitoring | Missing scraper, alarm router, bridge or source heartbeat |

Collection availability is distinct from an expected daily measurement. Configure
measurement schedules explicitly before treating an absent weigh-in as a fault.
Publish operational health only: no weights, lab values, raw captures or medical
records in Home Assistant, broker messages, metrics or alert labels.

## Implementation

Prometheus and Alertmanager now run as two replicas each on distinct application
hosts. All five hosts expose operational service/clock receipts and required-VPN
state, with missing producers shown as unknown. The wall application has two
read-only replicas, large controls and client-side stale/disconnect protection.
See [implementation and limits](docs/monitoring-foundation.md).

A local REST-pull Home Assistant package and native dashboard cards are prepared
on NAS; installation remains pending authorised HA management access and its own
configuration checks. They need no HA API token, cloud service, MQTT or HACS.
The wall page is already available independently of Home Assistant. Physical
kiosk installation and pen/display verification remain pending.

## Current coverage and limits

Connected sources are required-VPN state, systemd cluster-service state and Chrony
synchronisation on all five hosts, plus Pi03's read-only collector status adapter.
The existing cp01 node exporter supplies its local memory/disk checks. The final
check on 3 December had two Ready replicas each of the wall, Prometheus and
Alertmanager on distinct hosts, seven healthy scrape targets and 16 fresh source
receipts. The wall was amber with one retained collector warning; it was not an
all-clear and no collector warning was manually cleared.

The following shared-wall adapters are still pending:

- Kubernetes NodeReady, voter membership and quorum risk; a running systemd unit
  does not prove API readiness or quorum.
- General NAS availability, mount health and I/O checks. The collector's status
  read can detect its own missing NAS input, not complete NAS health.
- Backup age/failure and restore verification, update completion/failure, pending
  reboots, temperature and GPS-source versus Internet-fallback selection.
- Application endpoint checks for media, downloads, chat and AI, and additional
  device collectors. Existing application readiness checks and one-off acceptance
  requests do not establish continuous shared alarm coverage.
- HA installation, external notifications and an independent monitoring watchdog.

The read-only wall has no acknowledgement or silence control. Its private LAN
entry point still depends on one host; distributed application replicas do not
yet provide a redundant LAN address. Alarm history and silences use transient
storage, as described in the implementation notes.

The wall view should show an overall green/amber/red state, critical/warning
counts, active problems with source and age, and monitoring freshness. Unknown or
stale telemetry must never produce a healthy state. Acknowledgement records that
a problem has been seen; it must not remove the active fault. Group dependent
failures so a NAS outage does not create dozens of separate primary alarms.

Place monitoring replicas across application hosts, with explicit resource
requests. Keep alert evaluation independent of NAS availability. Verify loss of
an application host, monitoring component and Home Assistant before claiming
resilience. Monitoring cannot report a total LAN or power outage through that
same failed LAN; independent notification paths are a separate decision.

## Discovery and next steps

Initial discovery found a responding HA web interface with an authenticated API,
one existing node exporter and no central monitoring stack on the two inspected
hosts. Prometheus, Alertmanager and the independent alarm wall were then deployed.
No Home Assistant credentials have been retrieved or changes made.

Next obtain authorised HA management access to review/install the prepared local
package, and connect the remaining application/storage/recovery/maintenance
adapters.
Do not claim those checks exist merely because their alarm categories are listed.
VPN, stale-source, disconnect and recovery states have synthetic tests; physical
display/pen verification and Home Assistant acknowledgement remain separate.

References: [Alertmanager](https://prometheus.io/docs/alerting/latest/alertmanager/)
and [Home Assistant REST command responses](https://www.home-assistant.io/integrations/rest_command/).
