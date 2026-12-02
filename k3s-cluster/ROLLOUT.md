# Staged rollout

## 1 Prepare and image the Pis

- [x] Identify both Pi 5s over SSH and record their hardware on NAS.
- [x] Agree that both Pis are voting servers with ordinary application placement blocked.
- [x] Authorise fresh images with no preservation of old card contents.
- [x] Establish that the card reader will be on the Windows workstation.
- [x] Insert the first SD card and identify the physical target by reader, capacity and device identity.
- [x] Select the official Raspberry Pi OS Lite 64-bit image and record its release and checksum.
- [ ] Write and verify that card using Raspberry Pi Imager.
- [ ] Configure the correct hostname, SSH access and local account without committing credentials.
- [ ] Boot on wired Ethernet, confirm model/storage/network/SSH and update NAS inventory.
- [ ] Repeat for the second Pi; verify its identity independently.

Keep the hostnames `lab-pi-a` and `lab-pi-b`. Use the approved card contents
policy; do not add a backup or preservation requirement. Check the physical disk
target immediately before every write. An attached USB disk is not evidence that
it is an SD card reader.

Official image source: [Raspberry Pi OS](https://www.raspberrypi.com/software/operating-systems/).
The selected release and both compressed/extracted checksums are recorded in
[image-selection.json](image-selection.json). The image has been downloaded to NAS
and both hashes verified. The first card write has not started.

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

- [ ] Initialise embedded etcd on ShackUbu and join both Pis as full K3s servers.
- [ ] Apply matching cluster settings and block ordinary application pods on both Pis.
- [ ] Join Agent as an application worker and verify the chosen GPU integration separately.
- [ ] Verify all three voters, API access, cluster DNS and node-to-node networking.
- [ ] Deploy a small synthetic test application across eligible application hosts.
- [ ] Back up cluster snapshots plus the server token to NAS and test restoration.
- [ ] Test loss and return of each voter, including continued API access and application behaviour.

This is a three-voter topology. Extra application capacity joins as workers.

## 4 Move the local Pi duties

- [ ] Install Kodi from the Pi-compatible repository on lab-pi-a and configure local startup.
- [ ] Verify HDMI, audio, CEC, real playback, memory headroom and control-plane stability together.
- [ ] Prepare lab-pi-b's folder-only NAS-backed BlueZ storage and supervised health reader.
- [ ] Verify pairing, exact readings, full backlog, deduplication and final-location Bluetooth coverage.
- [ ] Test idle time, reboot, reconnect and NAS interruption for the Bluetooth reader.
- [ ] Retire the corresponding ShackUbu duties only after each replacement passes.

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

Open Raspberry Pi Imager with the privileges needed to write the identified SD
card, configure the first image for lab-pi-a, then write and verify it. The current
terminal context is not an administrator and automatic Imager launch failed;
manual app launch is pending. Recheck the physical target immediately before
writing. No cards have been erased and no K3s services have been installed.
