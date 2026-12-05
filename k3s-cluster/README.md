# Home K3s cluster

The lightweight radar collector is rendered by
`tools/render_radar_collector.py`. It runs one replica on verified NAS-capable
application hosts, with only its device directory mounted. The deployer creates
its Lease once and preserves existing ownership on later applies. Confirm
cross-host NAS locking before enabling automatic takeover; a single Deployment
replica alone does not fence a partitioned previous writer.

Build a home cluster that keeps shared services available when one machine is
lost, then migrate existing services in small, tested steps.

The [local service platform design](docs/resilient-service-platform.md) records
the 5 December requirements for shared base services, chat and voice, owner
access, offline development, additional GPU capacity and tested failure modes.
The overall design is agreed as an adaptable baseline. The
[initial software review](docs/open-source-platform-review.md) records reuse
candidates, gaps and proof-of-fit checks. Final choices and implementation order
remain open.

The 3 December rollout added [required double VPN](VPN.md),
[shared operational alarms](MONITORING.md) and
[service-specific recovery policies](service-policies.json). The alarm wall and
read-only health dashboard now run with replicas on distinct application hosts.
The original health URL now forwards to K3s; its old Docker container is stopped
and retained for rollback. Dedicated [LAN service addresses](LAN-INGRESS.md) now
move between wired application hosts. Health and Audiobookshelf retain their
original addresses for compatibility.
Home Assistant has a native alarm dashboard. A restricted Dell kiosk displays
the independent wall over HDMI and automatically recovers its browser session.
Private URLs, manifests and acceptance records remain on NAS.

Ordinary-file NAS backups now have a separate [USB backup design](docs/usb-nas-backup.md):
independent ext4 disks, six-hour rsync schedules, guarded UUID mounts and
authenticated read-only browsing. Detailed assignments stay on NAS. An initial
copy is not a completed backup; status must distinguish progress from a verified
successful run.

## Agreed roles

| Machine | Cluster role | Local duties |
| --- | --- | --- |
| k3s-cp-01 | Full K3s server: control plane and embedded etcd; eligible for application workloads | Repurposed mini PC; Kodi and health Bluetooth moved to the Pis |
| k3s-cp-02 | Full voting K3s server; ordinary application scheduling blocked | Kodi installed on the host |
| k3s-cp-03 | Full voting K3s server; ordinary application scheduling blocked | Bluetooth health capture installed on the host |
| k3s-gpu-01 | Application worker, including GPU workloads | Existing GPU workstation services remain until individually migrated |
| k3s-gpu-02 | Running GPU application worker | Always-on desktop for VS Code, office apps and browsers; graphical login retained |
| k3s-worker-01 | Running application worker | First Dell, OptiPlex 9020 |
| k3s-worker-02 | Running light application worker | Beelink M2; no AVX2, NAS, GPU or ingress eligibility |
| Home Assistant mini PC | Deferred until its installation is identified | Existing Home Assistant |

The three initial voters are **k3s-cp-01 and both Pi 5s**. The Pis are not planned
as general application workers. Each voter runs the API server, controllers,
scheduler and a full etcd replica. Ordinary workload scheduling is blocked
on the Pis with an explicit taint and application placement rules. Host services
such as Kodi and Bluetooth capture run independently of pod scheduling.

These are fresh provisioning names, recorded in [machine-names.json](machine-names.json).

GPU workstation preparation supports `keep_desktop: true`; headless preparation
remains the default for other workers. The second GPU workstation reserves
8 GiB RAM and two logical CPUs for the OS and interactive use, plus a small
separate kubelet allowance. These reservations reduce Kubernetes allocatable
capacity; they do not pin desktop processes to particular CPUs. Sleep is blocked,
graphical login stays active, and APT-triggered automatic reboots remain disabled.
Existing PCs receive their new names during their controlled migration; current
service addresses keep working until their replacements and DNS changes pass
acceptance. The Pi images use the new names from first boot.

Three voters require two votes and can tolerate one voter failing. Adding a
fourth voter would still tolerate only one failure. Keep the voter set at three
while adding worker machines. See [K3s embedded etcd HA](https://docs.k3s.io/datastore/ha-embedded).

## Current position

As of 5 December 2026, **K3s v1.37.2+k3s1 has seven joined nodes**:
three full embedded-etcd/control-plane servers and four workers, including the
new desktop GPU workstation. That workstation passed GPU device and pod network
checks, permanent VPN acceptance and a normal scheduler/DNS probe. Its temporary
rollback is disabled and ordinary workload scheduling is enabled.
The M2 passed root-disk health, headless reboot,
GPS time, VPN-loss recovery and real pod DNS, cross-node HTTP and egress-policy
checks before its commissioning hold was removed. Its capacity and no-AVX2 labels
are persistent; it has no NAS, GPU or LAN-ingress eligibility. Existing
NAS-dependent applications keep their explicit placement restrictions.
Both availability observers expect the seven-node roster with the original three
voters. Both Prometheus instances have verified healthy scrapes of the M2 and
new GPU workstation; the Kodi observer retains its read-only NAS boundary.
The read-only health dashboard,
Audiobookshelf and downloader now run in K3s. Audiobookshelf has passed a
controlled stopped-owner restore on the other NAS-capable host; it has one
active writer, consistent quarter-hour NAS backups and bounded retention.
The downloader has one active
core writer and a separate stateless browser/Tor search pair. A bounded legal
transfer to NAS, an actual plugin search and a normal maintenance cycle passed.
On 4 December, external LAN denial and a fresh normal password login verified
the downloader authentication repair. Both observer bypass latches were cleared;
queue/settings, maintenance and healthy NAS backups were preserved.
See [its recovery guide](docs/qbittorrent-migration.md) for the exact acceptance
and controlled recovery limits. Other retained applications remain in Docker
until their individual migrations pass acceptance.

All seven hosts passed required Double VPN acceptance with direct LAN access,
restricted direct APT updates and no ordinary Internet fallback. Replicated
monitoring and the operational wall are live. A genuine morning weigh-in was
verified in the NAS database on 4 December. A later collector startup fault
exposed interrupted status publication and stale CIFS metadata; its recovery fix
preserves saved failures. A fresh heartbeat alone does not clear a retained sync
warning or establish a new successful capture.

Both Pis run Raspberry Pi OS Lite 64-bit, with memory cgroups enabled and RAM-only
compressed swap. Kodi and Bluetooth capture restart alongside K3s. The moved
Bluetooth gateway has passed a normal Wi-Fi capture; its old reader is disabled.

A synthetic HTTP service spread across all three application hosts. API and HTTP
checks passed during sequential Pi reboots and an initial-server service outage.
A worker restarted and renewed its lease through alternate servers while the
initial server was stopped. Stopping a worker and its K3s workloads caused replicas
to recover on survivors in about one minute; two sampled HTTP requests failed
before recovery. This does not establish zero-downtime stateful application failover.

Cluster DNS has at least two replicas on distinct application hosts, maintained
by an autoscaler and protected by a disruption budget. Recheck replica placement
after K3s upgrades. Synthetic acceptance workloads were removed after their
results were retained on NAS.

Scheduled NAS backups include the matching server token. A real isolated
snapshot/bootstrap restore passed with the live cluster protected by separate
networking and filesystem paths. Private node configurations are also backed up
on NAS. Synthetic checks cover rendered deployments, ownership fencing, backup
and restore guards, network policy and monitoring. Separate health and
browser-script tests cover the dashboard and alarm wall.

Both GPU workers advertise NVIDIA resources and passed Kubernetes device-access
tests. Existing Docker GPU workloads remain outside K3s resource accounting
until migrated. All seven hosts are configured to prefer GPS time with internet
fallback; see [time policy](TIME.md).

Both Pis have 2 GB RAM and boot from microSD. Measured initial control-plane/Kodi
headroom is recorded on NAS. Local SSD storage remains the recommended etcd
reliability improvement; these initial tests do not establish SD-card endurance.
See [K3s requirements](https://docs.k3s.io/installation/requirements).

Registration currently uses the initial server's DNS name. Joined workers learn
all server endpoints and have passed alternate-server reconnection testing.
DHCP reservations and a resilient external API entry point remain separate
infrastructure tasks; fresh installations need a live bootstrap address.
Dedicated application addresses now use L2 announcement on wired hosts; see
[the controlled withdrawal test and its limits](docs/lan-ingress-acceptance.md).

## Storage and records

This folder holds architecture, rollout decisions, generic configuration and
synthetic checks. Detailed live inventories and private operational records are
on NAS at `N:\Health\health-monitor\review\infrastructure\hardware-inventory.json`.
Node probe snapshots are in the adjacent `nodes` directory. Future infrastructure
storage can be separated from the health application without copying private
records into this repository.

Health records, original reports, device keys, captures, images and snapshots use
protected NAS storage normally, with approved USB backups. On 5 December the user
also authorised temporary live USB recovery during NAS failure, including health;
that recovery path remains to be implemented and accepted. Current mount guards
are unchanged. K3s cluster metadata lives on each voting
server's local disk; keep health payloads and health credentials out of cluster
manifests, environment variables, Kubernetes Secrets and container logs.

See [architecture and failure behaviour](ARCHITECTURE.md) and
[the staged rollout](ROLLOUT.md). The daily OS patch policy and its limits are in
[daily maintenance](UPDATES.md).
Retained applications, placement and failover limits are tracked in the
[service migration plan](SERVICES.md).

The agent/GPU host has passed a headless reboot after OS, NVIDIA and Docker
updates. Its desktop and Firefox have been retired, with GPU compute and host
services retained. Its current service hostname stays in use until endpoint aliases
are handled together.

See [VPN acceptance and its limits](docs/vpn-acceptance.md) for the fail-closed
Internet policy, update exception and per-service recovery checks. Bluetooth
infrastructure checks do not replace a new physical reading or clear a latched
capture warning.

The [cluster DNS ownership policy](docs/cluster-dns.md) records guarded proxy
failover, persistent CoreDNS overrides and the required replacement-server and
upgrade procedure.
