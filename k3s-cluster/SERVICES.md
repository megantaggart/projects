# Service migration plan

The health dashboard now runs in K3s with two read-only replicas; its original
primary address forwards directly to that backend. The superseded Docker
container is stopped and retained for rollback. Other retained applications stay
in Docker pending their individual migrations. Private container, volume,
startup and acceptance inventories stay on NAS.

On 3 December, two read-only health dashboard replicas and replicated monitoring
services were deployed and tested. The existing Docker dashboard is retained
stopped, with restart disabled, after its primary URL moved to the K3s backend.
Audiobookshelf now runs as one K3s server after a verified controlled cross-host
restore; its old Docker container is stopped and retained for rollback.
The downloader now has a qBittorrent/maintenance core Pod and a separate
browser/Tor search Pod, preserving downloads, search and automation while using
the existing host Double VPN. Its old five-container Docker stack is stopped
with restart disabled. Recurring NAS snapshots, actual app monitoring, a bounded
legal transfer and a real plugin search have passed. Neither
stateful service has automatic application takeover yet.
Per-service Internet and recovery decisions are in
[service-policies.json](service-policies.json).

| Retained service | Placement | Initial availability model |
| --- | --- | --- |
| Health dashboard | Ordinary CPU nodes | Two read-only replicas and resilient LAN entry accepted; original protected relay retained as a compatibility address |
| LibreChat web/API | Ordinary CPU nodes | Start with one instance; add replicas after shared session, upload and database behaviour is verified |
| LibreChat MongoDB | CPU nodes with suitable database storage | Preserve existing database; plan replication, backup and restore before claiming failover |
| LibreChat Meilisearch | CPU nodes | Initially one index service with persistent state and a tested rebuild procedure |
| Ollama | GPU worker | One GPU-backed instance; GPU outage waits for that worker unless a CPU fallback is explicitly configured and tested |
| Books/fiction/search | CPU nodes | Move read-only web/search components first; handle PostgreSQL/vector data and each writer separately |
| Audiobookshelf | One explicitly selected NAS-capable CPU host | Live SQLite/local metadata, read-only NAS media, 15-minute NAS backups and controlled cross-host recovery verified |
| Speech/TTS | GPU worker for GPU engines; CPU nodes for compatible engines | Queue heavy jobs; preserve checkpoints and outputs; do not assume every engine has a usable CPU fallback |
| Download stack | One selected NAS-capable CPU host | One qBittorrent/maintenance core, separate browser/Tor search pair, required host Double VPN, NAS snapshots and dedicated LAN address; one writer per session |

Physics Learning Tree and Ink Workbook are retired. Their application containers
and Physics startup/download jobs were stopped/disabled. NAS files and Docker
volumes were preserved; do not delete them as part of cluster migration.

## Shared-platform target

The [local service platform design](docs/resilient-service-platform.md) extends
this migration plan with shared base services and explicit failure contracts.
Chat and voice are part of the same assistant design, with multiple devices and
owner permissions. Shared local knowledge, public search, information/control,
events/alarms, local repositories and project lifecycle services are designed
together before choosing implementation order.

The target adds a commissioned Ubuntu GPU worker and model request routing,
including a smaller compatible fallback where needed. Current retained services
above do not yet establish multi-GPU AI failover, replicated assistant session
state or offline cold-start acceptance. Preserve the running stack until each
replacement passes its own checks. Experimental projects need scoped resources,
hardware bindings and reversible pause/resume/retirement, rather than ad hoc
installation and deletion of shared dependencies.

## Spreading load

The initial application hosts are the mini PC, first Dell and GPU workstation.
Both Pis remain full control-plane voters, tainted against ordinary application
placement. Use measured CPU/RAM requests and limits, spread supported replicas
across hosts, and queue expensive work. Scheduling places pods on suitable nodes;
it does not automatically split one process or one GPU job across computers.
Add metric-based autoscaling only for applications that support extra replicas.

Give applications stable LAN service addresses with redundant ingress. Kubernetes
Services distribute requests across ready replicas. A resilient application URL
also needs a resilient ingress address; one reverse proxy on the agent remains a
single dependency. Keep current URLs working through a tested endpoint cutover.

## Failure behaviour

Three embedded-etcd servers retain quorum after one voter fails. The Wi-Fi
Bluetooth Pi remains in this voter set. Lost application pods can be replaced on
eligible surviving hosts when capacity and storage permit. Test actual recovery
times and client behaviour; neither process memory nor an in-flight request is
preserved merely by restarting a container elsewhere.

One replica is not writer fencing. A partitioned old node can continue writing
after a replacement starts. Preserve the health database lease and implement
safe owner recovery before automatic writer takeover. Do not run independent
copies of SQLite, PostgreSQL, MongoDB or a downloader against the same writable
files and call that replication.

Having source files on NAS does not prove every application's database and index
are already recoverable there. Inventory and protect each volume separately.
Live etcd stays on local storage with NAS snapshots and the matching server token.
Current health records, keys, source material and database snapshots use protected
NAS storage with approved USB backups. Temporary live USB recovery during NAS
failure is now authorised, including health, but requires its own accepted path;
the existing application guards have not been changed.
The single NAS and single GPU remain separate availability dependencies.
Periodic [USB backups](docs/usb-nas-backup.md) provide independent ordinary-file
copies after a successful run; they do not make the live NAS highly available.

For Audiobookshelf, serving NAS media takes priority over retaining every recent
progress change. Its live SQLite config remains local to its server; recurring
NAS snapshots use SQLite's consistent online backup into memory before writing a
standalone database and metadata archive. Metadata files copied afterwards can
have minor differences. qBittorrent's initial NAS state snapshot copies stable
config/torrent/resume files without stopping downloads; cross-file consistency is
best effort and a restored session may require a file recheck. Its recurring
snapshots, bounded retention and backup alarms are installed. The accepted core
uses a restored owner generation; original config, downloaded content and stopped
Docker containers remain available for reviewed rollback. The unused legacy host
URL is intentionally retired; there is no compatibility proxy.

Two observers monitor actual Audiobookshelf/downloader availability separately
from backup success. The earlier external LAN authentication bypass was repaired
on 4 December: fresh cookie-free API403 and normal authenticated API200 were
verified before both known-bypass flags were cleared. App availability also
requires static-root200. No recurring probe resets credentials or reads API
response bodies.

Audiobookshelf passed a controlled mini-PC-to-GPU restore with the former actual
process confirmed stopped before the replacement started. Both its original URL
and dedicated LAN address recovered; the measured exercise took 28.6 seconds and
included failed requests during the planned interruption. Its 337-file snapshots,
bounded retention and new-owner backup receipt passed validation. This does not
claim uninterrupted playback or automatic takeover of an unreachable host. See
[Audiobookshelf recovery](docs/audiobookshelf-migration.md).

The health LAN preview uses a direct, fixed-upstream streaming relay with verified
zero swap/core dumps, disabled output logs and RAM-only runtime. Do not use a plain
`kubectl port-forward` for clinical responses: it also carries those bytes through
API/runtime processes that may allow swap. The ordinary operational alarm view
contains no health payloads and has a different data-handling requirement.

## Order

1. Finish the three voters' prerequisite, storage and stable-address checks.
2. Install K3s, join the CPU/GPU workers and test a synthetic replicated service.
3. Verify a stable ingress endpoint and loss/return of one voter and one worker.
4. Move the health dashboard first and test it with the agent unavailable.
5. Move supported read-only book/web services, then the retained application groups.
6. Add database replication, writer fencing, restore tests and rolling update jobs
   before advertising application-level failover for stateful services.

References: [K3s HA](https://docs.k3s.io/datastore/ha-embedded),
[Kubernetes recovery](https://kubernetes.io/docs/concepts/architecture/self-healing/),
[K3s networking](https://docs.k3s.io/networking/networking-services).
