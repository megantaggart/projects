# Audiobookshelf migration and recovery

On 3 December 2026 Audiobookshelf moved from Docker into K3s. The existing LAN
address forwards TCP directly to its Kubernetes Service; a dedicated MetalLB LAN
address also reaches the same server. The original Docker container is stopped,
its restart policy is disabled, and its image, original state and inspection are
retained for rollback. Detailed paths, addresses and receipts remain on NAS.

## Storage and ownership

One server runs on an explicitly selected NAS-capable CPU host. `/config` contains
the live SQLite database on local ext4; `/metadata` is local too. `/books` and
`/fiction-audiobooks` retain their original in-container paths and use existing NAS
mounts, read-only in this initial migration. Uploads and changes that write
sidecars into the media folders are deferred. No new NAS login was transferred to
the Dell. Its separate mount approval is still pending.

Both application hosts already enforce required Nord Double VPN for Internet
traffic, without a direct fallback. LAN access and NAS media are direct. The Pod
uses normal CNI networking, an unprivileged server on port 8080, a read-only root
filesystem, suppressed application output and no Kubernetes API credentials. Its
init check requires an actual read-only network media mount, writable local state,
SQLite integrity and zero swap before startup. The recovered server's actual
cgroup `memory.swap.max` was also checked as zero.

The NAS `state/owner.json` records a node and generation. The Deployment is pinned
to that owner, uses `Recreate`, and permits only zero or one replica. Ownership is
an operational handover rule, not a distributed lock: an unreachable old owner
must be stopped or otherwise fenced before another writer is started. If that
cannot be confirmed, hold the move and raise an alarm. Do not force-delete its Pod
and assume the former process is dead.

## Backups

`homelab-audiobookshelf-backup.timer` runs every 15 minutes on the active owner.
`audiobookshelf_node.py` checks machine identity, generation ownership and exactly
one local running server before making a backup. SQLite's online backup API copies
the database into RAM and verifies a standalone snapshot; no API token is queried
or reused. Config and metadata `items`/`authors` files follow as stable individual
copies. The database snapshot is consistent; the later metadata copies are not
one atomic application transaction. Media, caches and logs are excluded.

Archives and checksums are published atomically through an open NAS directory
descriptor. A lost mount cannot redirect the backup to local disk. Restore checks
the archive and every ordinary file before creating a new local state directory;
it rejects traversal, symlinks, existing destinations and corrupt bytes. Old WAL
and SHM sidecars are not restored over the standalone database.
Archive publication and restore share limits of 512 MiB per file and 1 GiB total
uncompressed state. Over-budget generation fails before publishing the archive,
manifest or latest pointer, preserving the former recoverable snapshot.

The roughly quarter-GiB source database produced a verified compressed snapshot
of about 43 MiB. Exact resource receipts remain on NAS. The backup service has a
2 GB memory cap because an initial
512 MB cap was insufficient for the in-memory SQLite copies. That failed attempt
did not affect the application. Swap and core dumps are disabled for the backup
process, including process dumpability under piped Linux core handlers.

Retention keeps the latest 48 snapshots, one snapshot per day for 14 days, the latest
snapshot of every owner generation, every latest-pointer target and explicit
migration baselines. Forty-eight snapshots at the measured size use about 2.14 GB,
before daily and owner baselines; size will vary with the library. Pruning touches
only this service's validated archive/manifest pairs inside its open NAS state
directory. Foreign, corrupt, missing or symlinked state objects stop deletion.
A plan is saved on NAS before removal, with a result receipt afterwards. Original
manual backups, import archives and NAS media are outside this retention scope.
The integrity pass reads every retained archive before pruning, roughly 2 GiB per
15-minute cycle (about 190 GiB/day) at 48 snapshots of the measured size, plus
backup verification and daily/owner baselines. This is a deliberate initial I/O
budget, not an incremental integrity cache.

Backup, pruning and pointer/pin changes are cooperative serialized maintenance.
Only one supervised backup job runs on the owner. Before a manual handover or
baseline change, stop the timer and wait for the backup service to finish, then
change the owner/pointers. Pruning rechecks manifest/archive fingerprints,
latest pointers, baseline pins and directory entries before deleting; that
recheck alone is not an atomic lock against an uncooperative writer.

The operational receipt is `/run/homelab-services/audiobookshelf-backup.json`:
`timestamp` is Unix seconds and `healthy` is true only for `backup_complete`.
Failures and inactive/not-running skips are false; `last_success_at` is retained
for diagnosis. The alarm exporter must follow the current active owner; a stale
standby's receipt must not be treated as the active service's backup health.
An `ExecStopPost` hook also publishes a failed receipt after a supervisor timeout
or OOM kill, so an earlier successful attempt cannot conceal that failure.
Application availability is checked separately from backups by both voting
observers. Their fixed unauthenticated `/ping` probe requires exactly
`{"success": true}` and publishes `frontend_audiobookshelf` with a 90-second
freshness limit. A recent backup alone does not establish that books are being
served.

## Tested handover and rollback

The first K3s server restored 337 config/cover files onto the mini PC and passed
SQLite integrity, HTTP ping, static frontend and actual NAS media-file reads.
The original URL also passed from the Windows workstation.

A controlled recovery then stopped the mini PC server, checked its actual local
CRI server count was zero, and made a final NAS snapshot. The GPU host restored
the verified archive into a new local directory before ownership moved and one
K3s server started there. Both the shared LAN address and the original URL were
sampled through the move. The controller exercise took 28.6 seconds, with 15 failed
observations among 24 checks during its planned interruption; the final four
checks succeeded. This measures a controlled cold restore, not a power-loss test
or uninterrupted playback. User login and authenticated book playback were not
automated; no stored bearer token or guessed login was used for testing.

For another move:

1. Disable the former owner's backup timer and wait for its backup job. Scale the server to zero and confirm
   its actual local CRI process is stopped; API Pod disappearance alone is not enough.
2. Take a final consistent snapshot on that stopped owner. Restore its validated
   archive into a new local directory on an approved NAS-capable host.
3. Record a new owner generation and apply only the Deployment pinned to that
   node. Preserve the existing Service and resilient LAN ingress configuration.
4. Confirm one actual server, SQLite integrity, NAS reads and both LAN endpoints.
   Enable backups on the new owner and move the alarm's backup source there.

For initial-container rollback, first stop the K3s instance and verify actual
process termination. Stop the original-address socket relay, restore the saved
Docker restart policy, and start only the retained Audiobookshelf container.
Its original local state and NAS media remain intact. A rollback uses that
original state unless a separate reviewed state restore is performed, so recent
listening progress can be lost. Do not start Docker while an unfenced K3s server
may still be running.

The former project's Docker restart policy was its only identified automatic
startup mechanism. A scoped audit of system/user units, cron, rc.local, autostart
entries and referenced scripts found no separate project startup/watchdog job.
Unrelated book-application backup jobs were preserved. Retained old Compose
sources are for reviewed rollback; manually running their old `up` command could
start another writer and must follow the stopped-process check above.

Private deployment and recovery evidence is under
`Health/health-monitor/review/infrastructure/k3s/audiobookshelf-migration/` on NAS.
Its `state/` subdirectory holds consistent snapshots, owner settings, protected
baseline list, retention receipts and current-generation pointers.

References: [official Docker storage requirements](https://www.audiobookshelf.org/docs/documentation/install/docker/),
[official backup and restore documentation](https://github.com/audiobookshelf/audiobookshelf-docs/blob/master/docs/documentation/server-management/backups.md),
[official caching documentation](https://www.audiobookshelf.org/docs/documentation/server-management/caching/),
[Kubernetes warning about force deletion](https://kubernetes.io/docs/tasks/run-application/force-delete-stateful-set-pod/).
