# Service migration and recovery

Keep remaining Docker applications running until their replacements pass acceptance
and endpoint cutover. Never copy live app data or private render inputs into this
folder.

## Current position

On 3 December 2026 the read-only health dashboard moved into
K3s with two Ready replicas on separate NAS-capable application hosts. Its
ClusterIP service is working. The original primary dashboard address now uses a
direct streaming relay to this K3s backend. The old Docker container is retained
stopped with its restart policy disabled; its inspection and original restart
policy are saved on NAS for rollback.
An additional LAN-only view on the mini PC's port 19092 serves the same backend.
The original listeners remain single-host compatibility addresses. A separate
resilient LAN address has now passed external access and speaker-withdrawal
acceptance. See [LAN ingress](../LAN-INGRESS.md). Private URLs and deployment
evidence are recorded on NAS.

`../tools/service_migration_view.py` implements that fixed-upstream HTTP stream
relay. It has no Kubernetes credentials and does not carry medical response bytes
through Kubernetes API-server buffers. Its DynamicUser service asserts its own
zero-swap cgroup before listening, disables core dumps and output logs, and uses
a verified tmpfs runtime. It streams through bounded memory, has no disk cache,
retains existing application authentication and uses a persistent LAN-only input
firewall. The primary address and preview passed health 200,
unauthenticated API 401, authenticated API 200 and rejected writes 405.

Both K3s startup and direct Linux dashboard entry disable process dumpability
with `PR_SET_DUMPABLE=0` and verify the actual kernel result before storage is
read. The relay does the same before listening, recording only its operational
proof on tmpfs. A zero core-size limit alone is insufficient for a piped Linux
core handler. No clinical process was intentionally crashed and no host core
setting was changed. See [Linux core handling](https://man7.org/linux/man-pages/man5/core.5.html).

Both replicas passed authenticated API access, rejection of unauthenticated API
requests, read-only NAS, zero swap, core-dump prevention, empty application logs
and denied Internet/cross-pod egress. A one-pod namespace-only NAS-loss simulation
returned 503, removed that readiness endpoint and recovered after its mount was
restored. Shared-service sampling passed 23 of 25 requests during this test;
two failed before readiness detection completed. This was not a physical NAS
outage. Removing the GPU host's dashboard replica while that node was briefly
cordoned left the CPU replica serving 10 of 10 sampled requests; both replicas
recovered after uncordoning. No host was powered off by this application test.

The reviewed scoped-storage update mounts only `Health/health-monitor` into each
dashboard container. `HEALTHDB_READONLY_DATA_ROOT` requires the actual project
mount to be kernel read-only and a verified network filesystem; the parent Health
and archive tree is no longer mounted. Normal host collectors/writers retain
their original configuration. A third CPU host is prepared in plan only: copying
the NAS login onto that Dell requires specific user approval and has not occurred.

Private manifests, image identities and acceptance results are on NAS under
`review/infrastructure/k3s/health-dashboard-*` and `health-*-test.json`.

## Read-only health dashboard

`../tools/service_migration_health.py` renders the initial two-replica dashboard
from private JSON on stdin. The code-only image must already be imported into
K3s/containerd on both selected CPU nodes under a content-addressed tag or digest.
The manifest uses `imagePullPolicy: Never`; no registry publication is needed.

Input fields are `image`, `eligible_nodes`, `nas_health_path`, `allowed_hosts`,
`client_cidrs`, optional `readonly_data_path` (the project subtree), and optional
`namespace`. Real hosts, ingress networks and mount
identity evidence belong in private NAS deployment records. This renderer does
not read credentials or records. Capture rendered output on NAS or pass it to a
reviewed `kubectl` invocation; do not print real deployment payloads into logs.

Before applying:

1. Verify the current code-only build and its imported image identity on each node.
2. Prepare the expected NAS mount read-only for the dashboard. Check server/share
   identity, filesystem type and UID 1000 read access to the committed snapshot and
   dashboard authentication file. The hostPath requires an existing directory;
   application network-filesystem checks reject a missing mount or local fallback.
3. Verify Kubernetes NetworkPolicy enforcement. The dashboard denies all egress,
   including DNS; allow inbound HTTP only from explicit LAN/proxy networks. The
   initial deployment uses the LAN subnet alone, not the entire pod CIDR. Test
   denied egress against an unfiltered control endpoint as well as another
   protected replica; permitting broad pod ingress can conceal policy interactions.
   ClusterIP/NodePort forwarding can originate from node CNI/flannel gateway
   addresses. The tested manifest admits those explicit node addresses as /32
   peers, rather than allowing arbitrary application pods. Review these peers
   when adding nodes or an ingress implementation.
4. Verify kubelet pod swap policy does not swap application memory to local disk.
   Its startup checks its own `memory.swap.max` is zero before touching NAS.
   The container disables core dumps, has no writable volume, suppresses output,
   runs as UID 1000 and reads both database and authentication directly from NAS.
5. Keep the old endpoint serving until the candidate passes acceptance. The initial
   service is ClusterIP only; stable LAN ingress and authenticated browser access
   need a separate, reviewed endpoint configuration. Any reverse proxy must disable
   access/body logs and disk buffering/caching of health responses.

Two replicas are required on separate approved hosts. Updates replace one replica
at a time, allowing progress even when only those two hosts are eligible. NAS
failure removes readiness; it does not repeatedly restart a healthy HTTP process.
No clinical payloads or authentication material are Kubernetes objects or logs.

Acceptance: test healthy NAS, missing NAS, remount/recovery, unauthenticated API
rejection, authenticated browser access, distinct-host placement, one host lost,
NAS records unchanged, and continued Bluetooth collection. Record counts/status
only in routine output; retain any detailed operational evidence on NAS.

## Audiobookshelf and downloader

Audiobookshelf now runs as one K3s server, after a successful controlled restore
from the mini PC to the GPU host. Its live SQLite `/config` and `/metadata` remain
on local ext4; existing media paths are NAS-backed and mounted read-only. Both the
original URL and dedicated LAN service address passed ping/static checks and HTTP
Range206, and the recovered Pod read a real NAS media file. The old Docker
container is stopped with restart disabled and retained for rollback.
See [Audiobookshelf migration](../docs/audiobookshelf-migration.md).

Both services require Nord Double VPN with no direct fallback. Their LAN access
must continue while Internet activity is blocked. The downloader now runs a
qBittorrent/maintenance core Pod and a separate browser/Tor search Pod, preserving
all existing functions and each necessary local relationship. A narrow internal
Service connects search callers. Both use the existing guarded host Double VPN
without nested tunnels or application VPN privileges. Actual Pod TCP/UDP,
loss/recovery, DNS and NetworkPolicy evidence stays on NAS.

Use one active application instance initially. Audiobookshelf backups run every
15 minutes on the active owner, using SQLite's online backup into RAM, followed by
config/cover copies, complete archive hash verification and guarded NAS publication.
These are consistent standalone database snapshots, not native Audiobookshelf
backup packages or blind copies of live SQLite/WAL files. Keep the same internal
media paths on recovery.
Loss of recent listening progress/queue changes is acceptable; loss of actual
books/downloaded files is not. A simple restore/restart may meet this service's
needs; do not claim seamless playback or exact resume without testing.

For an unreachable old host, avoid automatically starting a competing downloader
against the same writable files until the old process is stopped or excluded.
This can be a simple conservative handover check; a full database replication
cluster is not required merely to protect reading progress.

Audiobookshelf's retained initial and final-source snapshots contain 337 verified
config/cover files. Its controlled cross-host restore took 28.6 seconds in the
measured controller exercise, with failed requests during the planned interruption;
this does not establish uninterrupted playback or automatic partition recovery.
The active-owner backup receipt is monitored separately from inactive standbys.
Retention keeps 48 recent snapshots, one per day for 14 days, latest-per-generation
and protected migration baselines. A measured snapshot was about 44.5 MB compressed.

qBittorrent has recurring 15-minute NAS snapshots of 21 durable config/resume and
maintenance files, excluding logs, caches and IPC files. Live copies remain best
effort across files; a separate verified stopped-source snapshot protects each
handover. The timer and manual snapshot paths use zero-swap/non-dumpable execution,
and bounded retention preserves owner generations and migration baselines. Its
old five-container Docker stack is stopped with restart disabled. The restored
core owner passed normal API/settings/NAS/backup acceptance, a bounded official
Ubuntu transfer and actual plugin search. Cross-host restore remains a separate
drill. Its unused legacy URL is intentionally retired in favor of the accepted
dedicated LAN address; no compatibility proxy was installed. See
[qBittorrent migration](../docs/qbittorrent-migration.md). The earlier manual
25-file archive and `review/infrastructure/k3s/service-backup-latest.json` remain
retained separately. Books/downloaded content are not included in state archives.
Both observers now check app availability separately from backups. The original
downloader's external LAN API200 remains an authentication warning even though
node-origin requests return403. A reviewed external-bypass flag prevents a false
healthy result until explicit external recheck. Both classifications require
static-root200 and share one cached API observation, without credentials/bodies.

For restore, stop the former instance first, verify the archive hashes from the
NAS manifest, restore state onto the replacement's local application disk with
the original container ownership, preserve its existing in-container NAS paths,
then start exactly one instance with the agreed VPN-required policy. Do not
restore old SQLite WAL/SHM sidecars over the standalone ABS database snapshot.
Keep the original source state until the replacement serves books/resumes files
and its client-facing endpoint has been checked.

Before interrupting an active owner, run the exact candidate image, entrypoint
and startup wrapper for every required container with isolated synthetic state
and a sentinel command. Exercise
the complete startup path, including retained hooks and dependency waits, rather
than relying on manifest review or a container whose command bypasses the wrapper.
Confirm the intended application can actually launch with the replacement's
network layout; an obsolete localhost dependency can otherwise pass image and
readiness-spec review yet prevent startup after the source has stopped.
Use application protocol readiness for each required companion too; a container
remaining in `Running` state does not establish that its listener is serving.

References: [Audiobookshelf Docker](https://www.audiobookshelf.org/docs/documentation/install/docker/),
[Audiobookshelf backups](https://github.com/audiobookshelf/audiobookshelf-docs/blob/master/docs/documentation/server-management/backups.md),
[Kubernetes stateful termination](https://kubernetes.io/docs/tasks/run-application/force-delete-stateful-set-pod/).
