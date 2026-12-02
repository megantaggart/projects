# Service migration plan

This is the desired workload plan, not evidence that a cluster or migration is
already running. Private live container, volume and startup inventories stay on NAS.

| Retained service | Placement | Initial availability model |
| --- | --- | --- |
| Health dashboard | Ordinary CPU nodes | Multiple read-only replicas, after NAS guards and authentication pass on each node |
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
