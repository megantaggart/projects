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
Double VPN server category. Its credentials were supplied by mounted secret files.
Configuration and container health alone do not prove both hops or leak freedom.
That inspection made no downloader changes. The accepted K3s replacement now
uses the required host Double VPN; the old Docker stack is retained stopped.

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

A local REST-pull Home Assistant package and native Cluster alarms dashboard are
installed. Configuration validation and a live unavailable/recovery test passed;
see [HA acceptance](docs/home-assistant-alarms.md). They need no HA API token,
cloud service, MQTT or HACS. The wall remains available independently of HA.
The Dell kiosk is installed; physical pen input remains a separate check.

## Current coverage and limits

Connected sources are required-VPN state, systemd cluster-service state and Chrony
synchronisation on all five hosts, plus Pi03's read-only collector status adapter.
Two voting hosts independently check API readiness, the expected Ready node and
voter roster, a local etcd linearizable read, and the operational health and alarm
frontends, Audiobookshelf and the downloader. Downloader authentication policy
is checked separately from endpoint availability. Availability requires HTTP 200
from the same origin's static root as well as a responding version API; Host
validation failures cannot become false healthy status. A working frontend with
an unauthenticated API produces a distinct policy warning. A confirmed external
LAN bypass stays flagged when node-origin traffic receives a denial; clearing
that known fault requires fresh external LAN denial and a successful normal
password login. Both observers' known-bypass latches were cleared on 4 December
2026 after root200, cookie-free API403 and fresh authenticated API200 were proved
from the LAN. Queue/settings, maintenance and healthy NAS backups were preserved;
see [downloader authentication acceptance](docs/qbittorrent-migration.md).
Recurring downloader and active Audiobookshelf-owner backups also
publish monitored receipts.
See [continuous availability checks](docs/availability-checks.md).

The existing cp01 node exporter supplies its local memory/disk checks. The
expanded check on 3 December had two Ready replicas each of the wall, Prometheus
and Alertmanager on distinct hosts, seven healthy scrape targets and 30 fresh
source receipts. The wall was amber with one retained collector warning; it was
not an all-clear and no collector warning was manually cleared. Later service
backup adapters and their current owners are recorded in private NAS acceptance
records.

The later pre-repair checkpoint had 36 of 36 fresh receipts and seven healthy
scrapes, with two Ready replicas each of the wall, Prometheus and Alertmanager.
Both the standalone wall and native HA panel showed two real warnings: the
retained collector fault and the downloader's then-unauthenticated LAN API.
There were no critical or unknown alarms at that checkpoint. The downloader
warning has since been resolved as described above. A genuine morning capture
was verified in the NAS database on 4 December. A later collector startup fault
was traced to interrupted status publication and stale CIFS metadata. Its
recovery fix preserves saved failures, so heartbeat recovery alone does not
establish an overall green wall.
After deployment, one collector and one worker remained stable across two worker
heartbeat intervals. The shared wall then showed 36 of 36 fresh receipts, seven
healthy scrapes and one retained collector warning, with no critical or unknown
alarms. A normal complete capture/import must establish its recovery.
This is current adapter coverage, not proof that every desired alarm below is implemented.

The following shared-wall adapters are still pending:

- General NAS availability, mount health and I/O checks. The collector's status
  read can detect its own missing NAS input, not complete NAS health.
- Backup types without an installed producer and ongoing restore verification;
  update completion/failure, pending reboots, temperature and GPS-source versus
  Internet-fallback selection.
- Application endpoint checks for chat and AI, and additional
  device collectors. Existing application readiness checks and one-off acceptance
  requests do not establish continuous shared alarm coverage.
- External notifications and an independent monitoring watchdog.

The read-only wall has no acknowledgement or silence control. Its private LAN
virtual address now survives the tested serving-host outage; see
[LAN ingress acceptance](docs/lan-ingress-acceptance.md). The original host-bound
view remains a separate bridge. Alarm history and silences use transient storage,
as described in the implementation notes.

The wall view shows an overall green/amber/red state, critical/warning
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
The user later supplied an authenticated HA session. The local alarm package and
native dashboard were installed without retrieving an API token or modifying
existing packages. A temporary failure of only that package's pull target proved
the critical monitoring-link alarm and its recovery.

Next connect the remaining application/storage/recovery/maintenance adapters.
Do not claim those checks exist merely because their alarm categories are listed.
VPN, stale-source, disconnect and recovery states have synthetic tests; physical
pen verification and Home Assistant acknowledgement remain separate.

References: [Alertmanager](https://prometheus.io/docs/alerting/latest/alertmanager/)
and [Home Assistant REST command responses](https://www.home-assistant.io/integrations/rest_command/).
