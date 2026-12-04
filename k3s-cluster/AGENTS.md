# Cluster project rules

- Read README.md, ARCHITECTURE.md and ROLLOUT.md before changing the cluster plan.
- Both Pi 5s are intended as full voting K3s servers, with ordinary application
  scheduling blocked. Kodi and Bluetooth capture are local host services.
- The starting voter set is k3s-cp-01, k3s-cp-02 and k3s-cp-03. k3s-gpu-01 and later PCs
  provide worker capacity. Do not quietly change the Pis to workers.
- The user authorises fresh Pi images and discarding old SD-card contents.
  No old-content backup is required. Verify the physical target before writing.
- After Kodi and Bluetooth migration, the user also authorises repurposing,
  cleaning or wiping the old mini PC and renaming it k3s-cp-01. Inspect remaining
  service dependencies before removing packages; retain working remote access.
- During this setup the user authorises changes needed on both Pis to make them
  work, including boot/display/service fixes and necessary reboots. Do not ask
  again for routine work already within that scope; preserve recoverable SSH and
  back up changed boot settings on NAS. Health storage restrictions still apply.
- Routine Kodi maintenance reboots are authorised when idle, with a check around
  04:00 Europe/London and retries. Require a pending reboot, synchronized time and
  two distinct healthy peer voters; never force playback interruption at 04:00.
- Keep real health data, captures, keys, credentials, detailed live inventories
  and private operational evidence on NAS. No local fallback or cloud transfer.
- The user has authorised periodic ordinary-file NAS backups onto the specifically
  inspected USB backup disks. This is a backup-copy exception only: live health
  storage stays on NAS, applications never fall back to USB, and backup access
  must preserve private permissions. Assignment manifests and detailed copy logs
  stay NAS-only; source code, GitHub and cloud storage remain prohibited for data.
- Keep tokens, passwords, real kubeconfigs and private keys out of this repo.
- OS login keys and root-only mount bootstrap credentials may live on their
  intended hosts where required for boot and access. Transfer them directly,
  protect permissions, and never print them. This does not permit local health
  records, health capture files or health-device pairing keys.
- Kodi's non-health runtime library/cache may use local disk; preserve its source
  profile and migration evidence on NAS. Avoid placing a live Kodi SQLite database
  on SMB merely to satisfy an overbroad reading of the health storage rule.
- Use fresh hostnames from machine-names.json when provisioning. Preserve current
  PC service endpoints until their planned migration; update private live mappings on NAS.
- Preserve existing services until their replacements pass explicit acceptance.
- Inspect resource, network and storage state before applying host changes.
- Local commits are authorised. Push or publication requires user instruction.
