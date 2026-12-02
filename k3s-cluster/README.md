# Home K3s cluster

Build a home cluster that keeps shared services available when one machine is
lost, then migrate existing services in small, tested steps.

## Agreed roles

| Machine | Cluster role | Local duties |
| --- | --- | --- |
| k3s-cp-01 | Full K3s server: control plane and embedded etcd; eligible for application workloads | Repurposed mini PC; Kodi and health Bluetooth moved to the Pis |
| k3s-cp-02 | Full voting K3s server; ordinary application scheduling blocked | Kodi installed on the host |
| k3s-cp-03 | Full voting K3s server; ordinary application scheduling blocked | Bluetooth health capture installed on the host |
| k3s-gpu-01 | Application worker, including GPU workloads | Existing GPU workstation services remain until individually migrated |
| k3s-worker-01 | Application worker; host prepared, K3s not installed | First Dell, OptiPlex 9020 |
| k3s-worker-02 | Additional worker after hardware and disk checks | Second Dell, pending |
| Home Assistant mini PC | Deferred until its installation is identified | Existing Home Assistant |

The three initial voters are **k3s-cp-01 and both Pi 5s**. The Pis are not planned
as general application workers. Each voter runs the API server, controllers,
scheduler and a full etcd replica. Ordinary workload scheduling will be blocked
on the Pis with an explicit taint and application placement rules. Host services
such as Kodi and Bluetooth capture run independently of pod scheduling.

These are fresh provisioning names, recorded in [machine-names.json](machine-names.json).
Existing PCs receive their new names during their controlled migration; current
service addresses keep working until their replacements and DNS changes pass
acceptance. The Pi images use the new names from first boot.

Three voters require two votes and can tolerate one voter failing. Adding a
fourth voter would still tolerate only one failure. Keep the voter set at three
while adding worker machines. See [K3s embedded etcd HA](https://docs.k3s.io/datastore/ha-embedded).

## Current position

As of 2 December 2026, the existing PCs and both Pi 5s have been inventoried.
The first Dell is inventoried and prepared as k3s-worker-01, with headless boot,
SSH and its new DNS name verified after reboot. The second Dell still needs boot
and hardware checks. Both Pis have now been freshly
imaged by the user and booted under their new names. SSH access to k3s-cp-02 has
been verified remotely and its existing WSL public key installed. The user has
also confirmed SSH and package updates on both Pis. No K3s cluster is installed.

Both Pis will use a fresh **Raspberry Pi OS Lite 64-bit** installation. The user
has authorised discarding the existing card contents. Imaging will use a card
reader on the Windows workstation. Both cards were written manually after Imager
automation failed to register input. The staged NAS image has both hashes verified;
those checks do not independently verify which image was selected in the manual
writes. The user has confirmed Kodi playback on k3s-cp-02. Bluetooth capture on
k3s-cp-03 has passed a normal capture and automatic restart after reboot. The old
reader is disabled. The mini PC is now k3s-cp-01 and has passed a headless reboot
and SSH verification after removal of obsolete desktop/media packages; see
[the rollout](ROLLOUT.md).

The two Pis each have 2 GB RAM and currently boot from microSD. K3s lists 2 GB
as its server minimum before additional applications. Kodi sharing that memory
needs a real playback test. For reliable etcd operation, plan local SSD/NVMe
storage on the Pis; larger SD-card capacity does not establish suitable write
performance or endurance. See [K3s requirements](https://docs.k3s.io/installation/requirements).

## Storage and records

This folder holds architecture, rollout decisions, generic configuration and
synthetic checks. Detailed live inventories and private operational records are
on NAS at `N:\Health\health-monitor\review\infrastructure\hardware-inventory.json`.
Node probe snapshots are in the adjacent `nodes` directory. Future infrastructure
storage can be separated from the health application without copying private
records into this repository.

All health records, original reports, device keys, captures, images, database
snapshots and backups remain NAS-only. K3s cluster metadata lives on each voting
server's local disk; keep health payloads and health credentials out of cluster
manifests, environment variables, Kubernetes Secrets and container logs.

See [architecture and failure behaviour](ARCHITECTURE.md) and
[the staged rollout](ROLLOUT.md). The daily OS patch policy and its limits are in
[daily maintenance](UPDATES.md).
Retained applications, placement and failover limits are tracked in the
[service migration plan](SERVICES.md).

The agent/GPU host has passed a headless reboot after OS, NVIDIA and Docker
updates. Its desktop and Firefox have been retired, with GPU compute and host services retained. Its
current service hostname stays in use until worker migration and endpoint aliases
are handled together.
