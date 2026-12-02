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
- [ ] Boot on wired Ethernet, confirm model/storage/network/SSH and update NAS inventory.
- [x] User manually imaged and booted the second Pi and confirmed SSH and package updates.
- [ ] Verify the second Pi's identity independently and record both fresh runtime inventories.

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
- [ ] Review SSD/NVMe storage for the Pi voters and measure disk health/latency.
- [ ] Reserve stable node addresses and plan resilient API and application endpoints.
- [ ] Review existing routes, DNS, ports, firewall rules and resource reservations.
- [ ] Verify cgroup memory support, swap handling, time synchronisation and networking on every host.
  Both Pi kernels support memory cgroups but inherit a disabling boot argument.
  Their original/proposed command lines are preserved on NAS; the minimal
  `cgroup_enable=memory` override is staged on both. Reboots and effective
  controller verification are still pending. Kodi was playing during staging.
- [ ] Select and pin a supported K3s version shared by all nodes.
- [ ] Prepare private join credentials and backup destinations outside this repository.

Apply OS-specific boot or networking changes only when the inspected setup needs
them. Do not replace functioning settings with older instructions blindly.

## 3 Establish the three voters and first worker

- [ ] Initialise embedded etcd on k3s-cp-01 and join both Pis as full K3s servers.
- [ ] Apply matching cluster settings and block ordinary application pods on both Pis.
- [ ] Migrate the GPU workstation as k3s-gpu-01 and verify the chosen GPU integration separately.
- [ ] Verify all three voters, API access, cluster DNS and node-to-node networking.
- [ ] Deploy a small synthetic test application across eligible application hosts.
- [ ] Back up cluster snapshots plus the server token to NAS and test restoration.
- [ ] Test loss and return of each voter, including continued API access and application behaviour.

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
- [ ] Retire the corresponding k3s-cp-01 duties only after each replacement passes.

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

- [ ] Move the read-only health dashboard first, with replicas on separate application hosts.
- [ ] Verify NAS guards, authentication, stable access, restart and failover.
- [ ] Design and test writer fencing and ownership recovery before moving database writers.
- [ ] Add checked Dell PCs and other machines as workers one at a time.
- [ ] Identify the Home Assistant installation type and plan its migration separately.
- [ ] Inventory AI containers, standalone runtimes and Python environments; automate daily release checks and versioned, tested rollouts separately from OS patching.
- [ ] Record acceptance results, rollback instructions and remaining dependencies on NAS.

## Current next action

Bluetooth collector restart recovery has passed. The mini PC is prepared in
place as k3s-cp-01 and has passed a headless reboot with no failed units. No K3s
installation has started. Next verify the two wired voters and Wi-Fi Bluetooth
voter's connectivity, cgroup
memory support, stable addressing and local datastore storage before the
three-server installation. Keep sustained radio coverage, CEC and real NAS outage
acceptance visible as outstanding checks. Both Pis retain their full voting-server
role; k3s-cp-01 remains eligible for applications.
