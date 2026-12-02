# Cluster project rules

- Read README.md, ARCHITECTURE.md and ROLLOUT.md before changing the cluster plan.
- Both Pi 5s are intended as full voting K3s servers, with ordinary application
  scheduling blocked. Kodi and Bluetooth capture are local host services.
- The starting voter set is ShackUbu, lab-pi-a and lab-pi-b. Agent and later PCs
  provide worker capacity. Do not quietly change the Pis to workers.
- The user authorises fresh Pi images and discarding old SD-card contents.
  No old-content backup is required. Verify the physical target before writing.
- Keep real health data, captures, keys, credentials, detailed live inventories
  and private operational evidence on NAS. No local fallback or cloud transfer.
- Keep tokens, passwords, real kubeconfigs and private keys out of this repo.
- Preserve existing services until their replacements pass explicit acceptance.
- Inspect resource, network and storage state before applying host changes.
- Local commits are authorised. Push or publication requires user instruction.
