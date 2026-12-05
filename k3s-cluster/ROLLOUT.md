# Staged rollout

## 1 Prepare and image the Pis

- [x] Identify both Pi 5s over SSH and record their hardware on NAS.
- [x] Agree that both Pis are voting servers with ordinary application placement blocked.
- [x] Authorise fresh images with no preservation of old card contents.
- [x] Establish that the card reader will be on the Windows workstation.
- [x] Insert the first SD card and identify the physical target by reader, capacity and device identity.
- [x] Select the official Raspberry Pi OS Lite 64-bit image and record its release and checksum.
- [x] User manually wrote the first card using Raspberry Pi Imager and reported completion.
- [x] Configure the first hostname/account/SSH; verify login and install the existing WSL public key.
- [x] Verify runtime model/storage/network/SSH: Kodi Pi uses wired Ethernet; Bluetooth Pi uses Wi-Fi by user choice. Inventories are on NAS.
- [x] User manually imaged and booted the second Pi and confirmed SSH and package updates.
- [x] Verify the second Pi's identity independently and record both fresh runtime inventories.

Use the fresh hostnames `k3s-cp-02` and `k3s-cp-03`. Use the approved card contents
policy; do not add a backup or preservation requirement. Check the physical disk
target immediately before every write. An attached USB disk is not evidence that
it is an SD card reader.

Official image source: [Raspberry Pi OS](https://www.raspberrypi.com/software/operating-systems/).
The selected release and both compressed/extracted checksums are recorded in
[image-selection.json](image-selection.json). The image has been downloaded to NAS
and both hashes verified. The user completed both manual card writes; fresh OS
build checks and live inventories are separate from the staged image's hashes.

## 2 Prepare shared infrastructure

- [x] Rename the former mini PC to k3s-cp-01 and verify DNS and SSH after reboot.
- [x] Retire its migrated Kodi/Bluetooth services and remove reviewed desktop/media/printing packages and orphaned dependencies.
- [x] Enable headless boot, disable its unused standalone container runtime and block automatic sleep; preserve network, DNS, time and monitoring services.
- [x] Configure and verify daily supported-release OS updates on all five available hosts, with staggered persistent timers and automatic reboots disabled. See [daily maintenance](UPDATES.md).
- [ ] Check the Dells' BIOS model, CPU, RAM, detected disks and diagnostics.
- [x] Inventory the first Dell and prepare k3s-worker-01; verify headless reboot, DNS, SSH, time sync and memory cgroups. Full disk diagnostics remain separate.
- [x] Inspect and add the Beelink M2 as k3s-worker-02: local root disk passed SMART, headless reboot and GPS time passed, daily supported-release updates are configured, and no USB disks were altered.
- [ ] Review SSD/NVMe storage for the Pi voters and measure disk health/latency.
- [x] Inspect the actual LAN/DHCP boundaries and allocate a separate service-address block outside DHCP. Install resilient L2 application addresses on wired application hosts; see [LAN ingress](LAN-INGRESS.md).
- [ ] Reserve stable node addresses and provide a resilient external API endpoint.
- [x] Review existing routes, DNS, ports, firewall rules and initial resource headroom; pod/service subnets do not overlap existing networks.
- [x] Verify cgroup memory support, swap handling, time synchronisation and networking on every host.
  Both Pi kernels support memory cgroups but inherit a disabling boot argument.
  Their original/proposed command lines are preserved on NAS; the minimal
  `cgroup_enable=memory` override is active after verified reboots. Both Pis use
  RAM-only zram with no SD backing. GPS-preferred time and internet fallback are configured.
- [x] Pin stable K3s v1.37.2+k3s1 on all five nodes.
- [x] Prepare private join credentials and backup destinations outside this repository.

Apply OS-specific boot or networking changes only when the inspected setup needs
them. Do not replace functioning settings with older instructions blindly.

## 3 Establish the three voters and first worker

- [x] Initialise embedded etcd on k3s-cp-01 and join both Pis as full K3s servers.
- [x] Apply matching cluster settings and block ordinary application pods on both Pis.
- [x] Join the first Dell and GPU workstation as workers. The GPU node advertises one NVIDIA GPU and a device-access pod passed; existing Docker AI services remain outside K3s.
- [x] Join and accept the M2 as a light worker on the same K3s version. Verify six Ready nodes and three voters, boot/VPN recovery, pod DNS, cross-node service HTTP and egress-policy denial/recovery before removing its commissioning hold. Preserve no-AVX2 placement information; add no NAS, GPU or ingress eligibility.
- [x] Add the M2 to both availability observers and both Prometheus scrape configurations, preserving the voter set and existing observer settings. Verify healthy scrapes from each Prometheus instance; add no writable NAS mount to the Kodi observer.
- [x] Verify all three voters, API access, cluster DNS and node-to-node service networking.
- [x] Deploy a synthetic three-replica HTTP service, initially one replica per application host.
- [x] Back up cluster snapshots plus the server token to NAS; an actual isolated snapshot/bootstrap restore passed. This is not a full application recovery exercise.
- [x] Test real Pi reboots and an initial-server K3s service outage, with API/HTTP probes passing. A worker reconnected while the bootstrap server was stopped.
- [x] Stop the dedicated worker and its K3s workloads; replacements recovered on survivors in about 61 seconds, with two failed HTTP samples before recovery. Restore all five nodes.
- [x] Advertise one NVIDIA GPU and pass a Kubernetes device-access pod.
- [x] Maintain at least two cluster-DNS replicas on distinct application hosts, with a disruption budget.

This is a three-voter topology. Extra application capacity joins as workers.

## 4 Move the local Pi duties

- [x] Install Pi-compatible Kodi on k3s-cp-02 (21.3+rpt3 installed; report on NAS).
- [x] Migrate portable Kodi settings and configure local startup; three library databases pass integrity checks.
- [ ] Verify HDMI, audio, CEC, real playback, memory headroom and control-plane stability together.
- [x] Prepare k3s-cp-03's scoped NAS/BlueZ storage, isolated scale profile and reader prerequisites.
- [x] Pair k3s-cp-03 with the existing application key and verify a normal capture, backlog import and deduplication.
- [ ] Verify sustained Bluetooth coverage at the final gateway location.
  The first normal weigh-in after the move passed over Wi-Fi and was imported
  successfully; longer idle/range testing remains separate.
- [ ] Test idle time, reboot, reconnect and NAS interruption for the Bluetooth reader.
- [x] Retire the corresponding k3s-cp-01 duties after each replacement passes.

Both Pi-local mount-loss/recovery checks pass. Kodi's media share is read-only;
the Bluetooth gateway rejects missing NAS storage without a local fallback and
restores BlueZ automatically. These checks did not power off the NAS server.
IPv4 wired preference (metric 100 versus Wi-Fi 600) is configured; physical
Ethernet failover and the Kodi Pi's Wi-Fi IPv6 default still need a live check.

The user confirmed Kodi's picture and sustained media playback after seating the
HDMI plug fully and reconnecting its NAS session over Ethernet. CEC and combined
control-plane load remain separate checks. See [Kodi setup](KODI.md).
The new Bluetooth collector is enabled; the old collector is disabled and stopped
after a successful normal capture and database integrity check. Its configuration
is retained for explicit rollback. Private acceptance evidence remains on NAS.

Kodi and Bluetooth capture run locally alongside the Pi control plane. They do
not open the Pis to ordinary cluster application placement.

## 5 Migrate shared services gradually

- [x] Establish replicated operational alarms and an independent LAN wall; see [monitoring and outbound policy](MONITORING.md). VPN, clock, K3s-process and collector receipts are covered; other adapters remain separate.
- [x] Install the Home Assistant alarm package and native dashboard, preserving the original configuration on NAS and passing HA's configuration check.
- [x] Verify a real HA feed failure produces a red link alarm, hides stale details and recovers after restoring the production target.
- [x] Run the alarm wall on the Dell's connected HDMI display with a dedicated restricted kiosk account and automatic browser recovery. Physical USB pen input remains unverified.
- [ ] Attach and verify the pen display's USB input, including any calibration needed.
- [x] Roll out the [host VPN policy](VPN.md) on all five hosts, preserving direct LAN and restricted APT-update access. Failure blocks Internet and raises an alarm; recovery and endpoint rotation passed.
- [x] Move the read-only health dashboard to two separate application hosts and cut its original URL over to K3s. Retain the stopped Docker container for rollback.
- [x] Verify health NAS guards, authentication, read-only API, replica replacement and scoped NAS-loss recovery. Its dedicated LAN address passed a controlled announcer-withdrawal test; physical host loss and established-session recovery remain separate tests.
- [x] Install consistent quarter-hour NAS state backups and bounded retention for Audiobookshelf and qBittorrent, with backup-status alarms.
- [x] Move Audiobookshelf to K3s with one active writer and verify a controlled stopped-owner restore on the other NAS-capable host. Confirm serving and byte-range responses through its dedicated and original addresses.
- [x] Implement controller convergence and host process checks before stateful owner handover or Docker rollback. This is explicit recovery after confirmed source shutdown, not automatic takeover of an isolated writer.
- [x] Complete downloader replacement acceptance: restored core state, actual legal NAS transfer and cleanup, plugin search, maintenance cycle, recurring backup and dedicated LAN access. Retain all five old Docker containers stopped with restart disabled; see [downloader migration](docs/qbittorrent-migration.md).
- [x] Resolve downloader LAN authentication bypass with the requested normal login, preserved maintenance/queue/settings and healthy before/after NAS backups. Clear both known-bypass latches only after fresh external LAN denial and authenticated login succeed; see [authentication acceptance](docs/qbittorrent-migration.md#lan-authentication-and-credentials).
- [ ] Add checked Dell PCs and other machines as workers one at a time.
- [x] Identify the existing Home Assistant OS installation and connect operational alarms without moving its host.
- [ ] Plan any Home Assistant host migration separately.
- [ ] Inventory AI containers, standalone runtimes and Python environments; automate daily release checks and versioned, tested rollouts separately from OS patching.
- [x] Record this rollout's acceptance results, rollback instructions and remaining dependencies on NAS. Continue doing so for each later migration.

## Platform design review before selecting new implementation work

On 5 December the user requested designing the complete shared IT/AI platform
before deciding what to implement first. The agreed baseline is
[local service platform design](docs/resilient-service-platform.md).

- [x] Capture the agreed local/offline, multi-device chat and voice requirements.
- [x] Record authenticated owner access, bounded service contracts, information/control,
  events/alarms and reversible project lifecycle requirements.
- [x] Draft edge-router redundancy, connectivity classes, local/Internet search,
  NAS/USB recovery and offline Git/build dependency boundaries.
- [x] Complete the major use-case and overall-behaviour review. The user agreed
  the overall structure and authorised commit/push; refine details as work proceeds.
- [x] Complete an initial documentation review of available software against
  this baseline; see [software review](docs/open-source-platform-review.md).
- [ ] Discuss candidate gaps/adjustments, verify installed and released versions,
  and complete proof-of-fit before final choices. No candidates are deployed by
  this review.
- [ ] Review the remaining design decisions with the user; choose implementation
  order afterwards. No host migration, network policy change, data promotion or
  failure drill is implied by this design review.
- [ ] Inspect and commission the incoming Ubuntu GPU worker before counting it
  as cluster capacity; preserve the three-voter topology.
- [ ] Define and prove recovery/data-loss targets and survival capacity for each
  essential service, including the full chat/voice/authentication dependency path.

The earlier infrastructure follow-ups below remain outstanding; their listing
does not override the request to finish the new platform design first.

## Existing operational position and follow-ups

The second GPU workstation has joined as an additional worker with its desktop
retained. It reserves 8 GiB RAM and two logical CPUs for the OS and interactive
apps, with a separate small kubelet reservation. GPU device access, pod DNS,
cross-node service access and network-policy denial/recovery passed. Required
Double VPN passed a loss/reconnect check while LAN and direct system updates
remained available. Permanent VPN acceptance is complete: its temporary bootstrap
rollback is disabled while the VPN guard remains enabled. Ordinary scheduling is
enabled, and a pod placed by the normal scheduler passed its DNS check. All seven
nodes were Ready at acceptance. No voter role changed.
Both availability rosters include it, and both Prometheus instances confirmed
healthy scrapes of its operational exporter. Its desktop stays active; a physical
reboot/desktop interaction check remains separate from these live service tests.

The lightweight Wi-Fi radar collector now runs as one K3s replica, with its
device directory mounted from NAS on two eligible application hosts. Live
capture, daily database publication, cross-host lock exclusion and a controlled
pod move to the second host passed. Existing sensor firmware was retained.
Factory API capture remains explicitly unauthenticated on the LAN; dashboard
integration is still pending. Physical host loss and NAS-outage recovery remain
separate drills. Private profiles, rendered manifests and acceptance evidence
stay on NAS.

The cluster now has three full voters and four accepted workers. Quorum,
worker replacement, GPU access, NAS backup and isolated restore checks have passed.
The Kodi maintenance reboot guard is installed and deferred correctly during
playback. GPS-preferred time with internet fallback is configured on all nodes.

Required Double VPN is accepted on all seven hosts. The M2 is accepted for light
workloads after its hardware, reboot and pod-network checks; its private
commissioning records remain on NAS. The read-only health dashboard
now runs with two replicas and its original URL uses a protected direct relay;
the old container is stopped for rollback. Replicated monitoring and the alarm
wall are live. A genuine morning weigh-in was verified in the NAS database on
4 December. A later collector startup fault was traced to interrupted status
publication and stale CIFS metadata. Its recovery fix preserves saved failures;
one collector and one worker remained stable across two heartbeat intervals.
The recovery timer is active, but fresh heartbeats alone cannot clear a retained
sync warning. A normal complete capture/import must establish recovery.

Dedicated LAN entry points are active for health, alarms, Audiobookshelf and the downloader.
The health/alarm announcer-withdrawal test passed with one sampled health timeout;
it did not power off a host. Audiobookshelf has one K3s writer and passed a
controlled restore to another host, with consistent NAS backups. The downloader
has a single K3s core writer and a separate stateless search pair. Its live
download, search, maintenance and backup checks passed; the old Docker stack is
stopped and retained for explicit rollback. The 4 December authentication repair
passed external root200, cookie-free API403 and fresh normal login/API200; both
observer bypass latches are clear. Native password administration used a
controlled same-owner restart; the later bypass-only change required no restart.
The new NAS-only credential has strict persistent read-only CIFS directory views
on the GPU host and cp01, with intended-user access and unrelated-user denial
verified. Cold-boot and physical NAS-outage drills remain separate.
Cross-host downloader restoration
remains a separate drill, and stateful recovery still requires confirmed fencing.
Home Assistant has the native alarm dashboard, and the Dell HDMI kiosk runs the
independent wall. USB pen input remains a physical check.

Next reserve node addresses and provide a resilient
external API endpoint. A third health-capable host is prepared in plan;
its scoped Dell NAS mount awaits specific credential-reuse approval. Add the
second Dell after its hardware check. Keep sustained radio coverage, CEC,
physical NAS interruption and TerraMaster time configuration visible as
outstanding checks.
