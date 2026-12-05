# Architecture and failure behaviour

## Control plane and applications

k3s-cp-01, k3s-cp-02 and k3s-cp-03 form the initial three-member control plane and
embedded etcd datastore. All three retain API and controller components so that
losing k3s-cp-01 does not leave a datastore with no working control plane.

The Pis participate in voting and cluster management. They hold complete etcd
replicas rather than lightweight witness records. Block ordinary application
pods on both Pis with an explicit `NoSchedule` taint and application placement
rules. System pods required by the selected setup must be reviewed separately.
Keep Kodi and Bluetooth capture as local supervised host services.

Start with ordinary K3s servers. The `--disable-agent` alternative is currently
experimental and affects node discovery, upgrade controllers and API egress;
it is not the initial installation plan. See
[K3s advanced options](https://docs.k3s.io/advanced#running-agentless-servers-experimental).

k3s-gpu-01 provides general and GPU application capacity. k3s-cp-01 can also host
applications after its local Kodi and Bluetooth duties move. Add the Dells as
workers after checking their installed CPU, RAM, disks, Ethernet and stability.
Keep intermittently powered machines out of the voter set.

## Service addresses and capacity

Provide stable LAN endpoints for cluster management and shared applications.
They must remain reachable when the machine currently serving them fails. Choose
the endpoint implementation and addresses after reviewing existing DHCP, DNS,
routes and ports. Confirm pod and service subnets do not overlap existing LAN,
VPN or container networks. The agreed network layout is wired Ethernet for
k3s-cp-01 and k3s-cp-02, with Wi-Fi for the Bluetooth voter k3s-cp-03. Loss of its
Wi-Fi leaves the two wired servers with quorum and no further voter-failure
margin. Test reconnect and latency with this actual layout.

Set application CPU and memory requests from measured use. Reserve enough spare
capacity for the services expected to survive a host failure. The smaller hosts
cannot absorb every workload that fits on a GPU machine. Both GPU workers have
passed device-access checks; the second retains its desktop with OS/interactive
CPU and RAM reservations. Hardware admission alone does not provide model
failover. Compatible alternate model endpoints, VRAM headroom and reserved
survival capacity still need workload-specific acceptance.

Build portable application images for AMD64 and ARM64 where needed, or constrain
each application to compatible nodes. Hardware-dependent workloads also need
matching device access and placement.

## Shared local platform design

The [service platform design](docs/resilient-service-platform.md) defines the
5 December target: bounded base-service contracts, local chat and voice through
multiple devices, authenticated owner access, shared knowledge and Internet search,
information/control and events, project lifecycles and offline Git/build inputs.
Essential services must have measured behaviour after any one compute host fails.

Edge routing, DHCP, DNS and time need independent bootstrap and a backup path
outside the primary firewall. Proposed NAS-to-USB writable recovery needs
dataset-specific consistency, ownership fencing and verified failback. Existing
NAS mount guards and deployed VPN restrictions remain in force until reviewed
replacements pass acceptance. The user has authorised temporary USB recovery,
including health data, during NAS failure. This document does not mark those
future capabilities installed or choose their implementation order.

## Application bundles

A service normally consists of a container image and declarations for settings,
approved credential references, storage, ports, resources, startup/readiness and
network policy. Manage related components as one application bundle; the number
of containers does not determine how many applications the user must manage.
Preserve useful functionality when reorganising an existing deployment, rather
than copying its old container boundaries or silently dropping its helpers.

The agreed downloader layout separates its single-writer core from stateless
search. qBittorrent and its maintenance sidecar share local API access. Browser
and Tor search helpers share a separate Pod and communicate with the core through
an internal Service. Search startup failure must not trigger rollback of a
healthy downloader writer. Full application acceptance still requires working
downloads, search and maintenance; a Running container is insufficient.

```mermaid
flowchart LR
    user[LAN user] --> address[Cluster service address]
    subgraph bundle[Downloader application bundle]
        subgraph core[Stateful core Pod]
            qb[qBittorrent] <--> maintenance[Maintenance]
        end
        subgraph search[Stateless search Pod]
            browser[Browser helper] --> tor[Tor helper]
        end
        qb -->|Internal Service| browser
    end
    address --> qb
    qb --> nas[NAS downloads]
    core -. Internet .-> vpn[Required host Double VPN]
    search -. Internet .-> vpn
```

The host VPN guard protects forwarded container traffic, so this application
does not need a second VPN container. LAN, cluster and NAS paths remain direct.
Expose only the intended user interface; search helpers receive narrowly scoped
internal access. Keep the current rollout and its acceptance status in
[the downloader guide](docs/qbittorrent-migration.md).

## Data and safe ownership

Cluster-management state belongs on local disks with NAS snapshots and the K3s
server token backed up together. Test restoration before relying on the cluster.
[K3s backup requirements](https://docs.k3s.io/datastore/backup-restore).

Health data currently lives on NAS. The user has also authorised a designed,
tested temporary USB recovery path during NAS failure, preserving private access
and writer fencing until reconciliation back to NAS. Currently eligible
application nodes need guarded NAS paths; missing access must not create an
unapproved node-disk/empty-directory fallback.
The current health dashboard reads committed snapshots and is the first health
component to migrate, with replicas on separate application hosts.

Database writers require safe ownership and recovery rules. A node isolated from
cluster management can keep its old process running while another host starts a
replacement. One replica and a volume access-mode label are insufficient to
establish exclusive ownership. Preserve the health writer lease and design
fencing and stale-owner recovery before enabling automatic writer takeover.
[Kubernetes partition behaviour](https://kubernetes.io/docs/concepts/scheduling-eviction/taint-and-toleration/).

The NAS, network switch, DNS and shared power remain failure dependencies. Keep
essential infrastructure independently reachable while building the cluster.

## Local hardware

Kodi uses the television's HDMI/audio path. Test playback, hardware decoding,
audio, CEC and reboot recovery on k3s-cp-02 before retiring the k3s-cp-01 player.
Run that test while the Pi is participating in cluster management, including
resource use and cluster-response checks.

Bluetooth collection uses a particular radio, its range and controller-specific
pairing. Keep BlueZ keys and health capture files on the dedicated NAS storage
with no local fallback. Test final bathroom placement, idle wake-up, reconnect,
backlog and host restart before moving the automatic collector from k3s-cp-01.
Moving a container alone does not provide a replacement radio or pairing.

## Acceptance

Test each voting server's loss individually. Check continued quorum, API access,
stable service addresses and restart or rescheduling of the test application.
Kubernetes recovery is not instantaneous; default not-ready/unreachable
tolerations commonly retain pods for five minutes after detection. Choose and
test recovery targets per service before tuning those defaults.

Also test controlled NAS interruption, host reboot, return of a failed node,
backup restoration and prevention of duplicate writers. Keep results and full
operational evidence on NAS.
