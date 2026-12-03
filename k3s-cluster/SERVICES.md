# Service migration plan

The health dashboard now runs in K3s with two read-only replicas; its original
primary address forwards directly to that backend. The superseded Docker
container is stopped and retained for rollback. Other retained applications stay
in Docker pending their individual migrations. Private container, volume,
startup and acceptance inventories stay on NAS.

On 3 December, two read-only health dashboard replicas and replicated monitoring
services were deployed and tested. The existing Docker dashboard is retained
stopped, with restart disabled, after its primary URL moved to the K3s backend.
Audiobookshelf and qBittorrent still run in Docker; their first
verified state backups are on NAS. Neither has automatic application takeover yet.
Per-service Internet and recovery decisions are in
[service-policies.json](service-policies.json).

| Retained service | Placement | Initial availability model |
| --- | --- | --- |
| Health dashboard | Ordinary CPU nodes | Two read-only replicas verified; primary URL uses a protected single-host relay, with resilient ingress still pending |
| LibreChat web/API | Ordinary CPU nodes | Start with one instance; add replicas after shared session, upload and database behaviour is verified |
| LibreChat MongoDB | CPU nodes with suitable database storage | Preserve existing database; plan replication, backup and restore before claiming failover |
| LibreChat Meilisearch | CPU nodes | Initially one index service with persistent state and a tested rebuild procedure |
| Ollama | GPU worker | One GPU-backed instance; GPU outage waits for that worker unless a CPU fallback is explicitly configured and tested |
| Books/fiction/search | CPU nodes | Move read-only web/search components first; handle PostgreSQL/vector data and each writer separately |
| Audiobookshelf | CPU nodes | One stateful application initially; library on NAS, metadata and recovery verified before relocation |
| Speech/TTS | GPU worker for GPU engines; CPU nodes for compatible engines | Queue heavy jobs; preserve checkpoints and outputs; do not assume every engine has a usable CPU fallback |
| Download stack | CPU nodes | Move the downloader, VPN and search components as a checked group; one writer per download session |

Physics Learning Tree and Ink Workbook are retired. Their application containers
and Physics startup/download jobs were stopped/disabled. NAS files and Docker
volumes were preserved; do not delete them as part of cluster migration.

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
All health records, keys, source material and database snapshots remain NAS-only.
The single NAS and single GPU remain separate availability dependencies.

For Audiobookshelf, serving NAS media takes priority over retaining every recent
progress change. Its live SQLite config remains local to its server; the initial
NAS snapshot uses SQLite's consistent online backup into memory before writing a
standalone database and metadata archive. Metadata files copied afterwards can
have minor differences. qBittorrent's initial NAS state snapshot copies stable
config/torrent/resume files without stopping downloads; cross-file consistency is
best effort and a restored session may require a file recheck. These are initial
snapshots, not a recurring backup or completed restore/failover drill.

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
