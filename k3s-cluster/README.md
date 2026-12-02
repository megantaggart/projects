# Home K3s cluster

Build a home cluster that keeps shared services available when one machine is
lost, then migrate existing services in small, tested steps.

## Agreed roles

| Machine | Cluster role | Local duties |
| --- | --- | --- |
| ShackUbu | Full K3s server: control plane and embedded etcd; eligible for application workloads | Existing Kodi and health Bluetooth until their replacements pass acceptance |
| lab-pi-a | Full voting K3s server; ordinary application scheduling blocked | Kodi installed on the host |
| lab-pi-b | Full voting K3s server; ordinary application scheduling blocked | Bluetooth health capture installed on the host |
| Agent box | Application worker, including GPU workloads | Existing services remain until individually migrated |
| Two Dell PCs | Additional workers after hardware and disk checks | None assigned yet |
| Home Assistant mini PC | Deferred until its installation is identified | Existing Home Assistant |

The three initial voters are **ShackUbu and both Pi 5s**. The Pis are not planned
as general application workers. Each voter runs the API server, controllers,
scheduler and a full etcd replica. Ordinary workload scheduling will be blocked
on the Pis with an explicit taint and application placement rules. Host services
such as Kodi and Bluetooth capture run independently of pod scheduling.

Three voters require two votes and can tolerate one voter failing. Adding a
fourth voter would still tolerate only one failure. Keep the voter set at three
while adding worker machines. See [K3s embedded etcd HA](https://docs.k3s.io/datastore/ha-embedded).

## Current position

As of 2 December 2026, the existing PCs and both Pi 5s have been inventoried.
The Dells still need boot and hardware checks. No cluster has been installed and
neither Pi has been reimaged.

Both Pis will use a fresh **Raspberry Pi OS Lite 64-bit** installation. The user
has authorised discarding the existing card contents. Imaging will use a card
reader on the Windows workstation, one card at a time. The first card is identified
and the OS image is staged on NAS with both hashes verified. Next, open Imager,
configure lab-pi-a and write/verify the card; see [the rollout](ROLLOUT.md).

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
[the staged rollout](ROLLOUT.md).
