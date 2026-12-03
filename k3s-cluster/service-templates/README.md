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
Both entry points are single-host listeners; automatic failover of the primary
address still needs a resilient LAN endpoint. Private URLs and deployment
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

Live inspection on 3 December 2026 confirmed that Audiobookshelf `/config` and
`/metadata` and qBittorrent `/config` currently use local disk; media/downloads
use NAS. A source inventory with image digests and private mount paths is retained
on NAS. Moving only the media/download mount will not preserve users, library
mapping, torrent queue or resume state.

Both services require Nord Double VPN with no direct fallback. Their LAN access
must continue while Internet activity is blocked. qBittorrent and its maintenance
process currently share the existing Gluetun network namespace; preserve that
relationship or supply an equivalent verified policy during migration.

Use one active application instance initially. Preserve a consistent state backup
on NAS before cutover. Audiobookshelf requires its live SQLite config on supported
local filesystem storage; use its application-generated backup rather than blind
copying active SQLite/WAL files. Keep the same internal media paths on recovery.
Loss of recent listening progress/queue changes is acceptable; loss of actual
books/downloaded files is not. A simple restore/restart may meet this service's
needs; do not claim seamless playback or exact resume without testing.

For an unreachable old host, avoid automatically starting a competing downloader
against the same writable files until the old process is stopped or excluded.
This can be a simple conservative handover check; a full database replication
cluster is not required merely to protect reading progress.

Initial private state backups were created on NAS on 3 December without stopping
either application. `review/infrastructure/k3s/service-backup-latest.json` points
to the backup manifest. Audiobookshelf's archive contains a consistent SQLite
online snapshot and config/cover files (337 files); cover files were copied after
the DB snapshot, so the combined archive is not one atomic application transaction.
SQLite integrity and all archive content hashes passed verification. This is a
manual-recovery archive, not a native Audiobookshelf backup package.

qBittorrent's archive contains 25 config/resume files copied with stable
stat-before/after checks and retries. The running application was not stopped;
cross-file consistency is best effort and recovered downloads may require a
recheck. Books and downloaded content were not modified or included in these
state archives. Recurring backup schedules and full application restore drills
remain to be installed/tested; do not advertise a measured recovery time yet.

For restore, stop the former instance first, verify the archive hashes from the
NAS manifest, restore state onto the replacement's local application disk with
the original container ownership, preserve its existing in-container NAS paths,
then start exactly one instance with the agreed VPN-required policy. Do not
restore old SQLite WAL/SHM sidecars over the standalone ABS database snapshot.
Keep the original source state until the replacement serves books/resumes files
and its client-facing endpoint has been checked.

References: [Audiobookshelf Docker](https://www.audiobookshelf.org/docs/documentation/install/docker/),
[Audiobookshelf backups](https://github.com/audiobookshelf/audiobookshelf-docs/blob/master/docs/documentation/server-management/backups.md),
[Kubernetes stateful termination](https://kubernetes.io/docs/tasks/run-application/force-delete-stateful-set-pod/).
