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

- [ ] Check the Dells' BIOS model, CPU, RAM, detected disks and diagnostics.
- [ ] Review SSD/NVMe storage for the Pi voters and measure disk health/latency.
- [ ] Reserve stable node addresses and plan resilient API and application endpoints.
- [ ] Review existing routes, DNS, ports, firewall rules and resource reservations.
- [ ] Verify cgroup memory support, swap handling, time synchronisation and networking on every host.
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

- [ ] Install Kodi from the Pi-compatible repository on k3s-cp-02 and configure local startup.
- [ ] Verify HDMI, audio, CEC, real playback, memory headroom and control-plane stability together.
- [ ] Prepare k3s-cp-03's folder-only NAS-backed BlueZ storage and supervised health reader.
- [ ] Verify pairing, exact readings, full backlog, deduplication and final-location Bluetooth coverage.
- [ ] Test idle time, reboot, reconnect and NAS interruption for the Bluetooth reader.
- [ ] Retire the corresponding k3s-cp-01 duties only after each replacement passes.

Kodi and Bluetooth capture run locally alongside the Pi control plane. They do
not open the Pis to ordinary cluster application placement.

## 5 Migrate shared services gradually

- [ ] Move the read-only health dashboard first, with replicas on separate application hosts.
- [ ] Verify NAS guards, authentication, stable access, restart and failover.
- [ ] Design and test writer fencing and ownership recovery before moving database writers.
- [ ] Add checked Dell PCs and other machines as workers one at a time.
- [ ] Identify the Home Assistant installation type and plan its migration separately.
- [ ] Record acceptance results, rollback instructions and remaining dependencies on NAS.

## Current next action

Finish Kodi installation and configuration on k3s-cp-02, matching the existing
player's portable settings while adjusting Pi-specific hardware choices. In
parallel, prepare k3s-cp-03's NAS-backed Bluetooth gateway for the Withings scales.
Keep the old player and scale reader available until their replacements pass
acceptance. K3s remains a later step; both Pis retain their full voting-server role.
