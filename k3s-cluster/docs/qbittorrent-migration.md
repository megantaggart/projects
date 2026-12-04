# Downloader migration and recovery

Downloading, search and maintenance automation remain one managed application
bundle. qBittorrent and maintenance share the `homelab-downloads` core Pod,
preserving their localhost API and normal mounted-password context. Browser
search and Tor share a separate `homelab-download-search` Pod, preserving their
local proxy relationship. The internal `torrent-search` Service admits the core
callers on the original HTTP/SOCKS ports through narrow NetworkPolicies.

The core and search pair are running. Normal API login, preserved settings/queue,
NAS paths and the new owner's backup have passed. Actual browser retrieval,
end-to-end plugin search and the existing maintenance cycle also passed.
The retained five Docker containers are stopped with
restart disabled; they are rollback material, not another active writer.
The original host URL is intentionally retired following the user's approval to
reorganize this unused service. A dedicated LAN service address replaces it;
there is no compatibility host proxy.

Both Pods use the existing host's required Nord Double VPN without direct
Internet fallback. There is no nested Gluetun tunnel, Nord credential mount,
`/dev/net/tun`, `NET_ADMIN` or `NET_RAW` in the application Pods. The host guard
covers forwarded Pod traffic as well as host output. DNS and internal helper
access have narrow exceptions rather than broad private-network access.

Private plans, image identities, source bytes, settings baselines and acceptance
results remain on NAS under `review/infrastructure/qbittorrent/`. No NAS
credential was copied to another host.

## State and ownership

Use one pinned core owner, `Recreate`, and zero or one replica. Live config and
maintenance state use supported local storage; downloaded content remains on NAS
at its existing in-container path. Core startup verifies the actual download
mount is CIFS/NFS and rejects an empty local fallback. The single NAS, host VPN
and active application host remain dependencies.

For handover, pause the backup timer and wait for its job. Stop the exact former
processes, disable their restart policies and verify actual PIDs/CRI state. Take
and verify a stopped-source snapshot before restoring to new local directories
with original ownership and a new owner generation. Keep downloaded files in
place. Allow the image's 1800-second graceful shutdown window.

An unreachable former owner requires a hold and alarm until it is stopped or
fenced. Pod deletion and lease expiry do not prove a writer stopped. Automatic
cross-host application takeover is not implemented. Losing recent queue/progress
changes or requiring a recheck is acceptable; losing downloaded content is not.

## LAN authentication and credentials

The LAN authentication bypass was resolved on 4 December 2026. A fresh external
LAN client received root HTTP200 and unauthenticated API403, then completed a
normal login with the user-requested credentials and received authenticated
API200. Both observers' known-LAN-bypass latches were cleared only after this
external proof. The credential values remain private.

The requested password required manual source-compatible native configuration
administration because the API password setter rejected its length. The pure
PBKDF2 helper supports modern `[WebUI]` and legacy `[Preferences]` layouts,
changes only the password record and preserves all other configuration bytes.
That password rotation used a controlled zero-owner stop and same-owner restart.
The later API change disabled only the two authentication-bypass booleans and
required no restart. Fresh login, the normal maintenance flow, queue and unrelated
settings were preserved; before/after NAS backups were healthy. The retained
Docker stack's original credential file was not changed.

The replacement plaintext credential remains NAS-only behind a dedicated
read-only CIFS overlay on its canonical directory. The GPU host and cp01 both
verified file mode 0600, directory mode 0700, intended UID1000 access and denial
to the unrelated nobody UID. Persistent automounts cover the broad pathname;
existing protected bootstrap credentials are reused only by file reference.
The replacement application credential has no local or Kubernetes Secret copy.
Persistence is configured, but no cold-boot or physical NAS-outage drill was performed.

## Search endpoint semantics

Only the retained browser-backed plugin's HTTP helper origin moves to the
internal Service. Its `TOR_PROXY` value is sent to the browser API and interpreted
inside the addon Pod, so it remains pair-local. This is distinct from a direct
core SOCKS client. The global qBittorrent proxy is disabled and needs no move.
The optional second plugin is installed but disabled; its default local endpoint
and configuration remain preserved. The maintenance API stays core-local.
The old browser launcher's obsolete VPN-health waiter is absent from the new
launcher, while its final application command is retained.

Candidate changes are generation-bound. Protected jobs verify zero swap,
non-dumpability and zero core limits before private state, check expected source
hashes and retain exact before bytes on NAS. General clone changes require zero
core runtimes and disabled old Docker processes. The bounded source-only proxy
payload correction additionally checked no active searches and the same accepted
core sandbox before/after, preserving all other AST semantics. Publications use
atomic replace and file/directory fsync. Original sources are unchanged.
A missing, failed or wrong-generation receipt keeps a candidate held.

## Backups and monitoring

The active-owner timer snapshots config/resume and maintenance state every
15 minutes. Logs, caches, bytecode and IPC files are excluded. Live-session copies
are best effort across files; controlled handovers also have a verified
stopped-source archive. SQLite, if present, uses a standalone online snapshot
without old WAL/SHM sidecars. Downloaded content is not duplicated in state archives.

NAS publication verifies the archive and every retained file hash. Backup and
restore share 512 MiB per-file and 1 GiB total uncompressed budgets, so an oversized
archive cannot replace the latest recovery pointer. Retention keeps 48 recent
snapshots, one per day for 14 days, latest owner generations/pointers and protected
migration baselines. Corrupt, foreign, incomplete or symlinked objects stop pruning.
Backup, pin/pointer changes and handovers require cooperative serialization.

Backup services and manual final snapshots use a 2 GB memory cap, verified zero
swap, `PR_SET_DUMPABLE=0`, zero core limits and null output logs. A supervised
finish hook publishes timeout/OOM failure. The monitored receipt contains only
timestamp, status and counts. Backup success and app availability are separate.

Observers check the fixed static root and unauthenticated version endpoint
without credentials, cookies, redirects or reading API bodies. Availability needs
root HTTP200 as well as API200/401/403; authentication-policy health needs root200
and API401/403. Host-validation failure must not appear healthy. The earlier
external LAN API200 warning was resolved by the fresh denial and normal-login
proof above. Node-origin responses alone do not establish external LAN
authentication. Host validation and CSRF remain enabled; the new LAN alias was
the only domain-list addition.

## Acceptance and rollback

Exercise every exact image entrypoint/startup wrapper with isolated synthetic
state before interrupting an owner, then test each application protocol.
`Running` alone does not establish a listener. Required functional checks include
normal password login in maintenance, preserved settings/queue, automation,
browser HTTP, Tor SOCKS and a benign actual search through the retained plugin.
Search validation keeps counts/status, deletes only its own job and adds no download.
The actual repaired browser workflow retrieved the official Debian page through
the addon with HTTP200 and 15,516 HTML bytes. A real Ubuntu Linux plugin search
returned 99 results in 25 seconds, validated five result records and removed only
its new job, preserving other search jobs and the empty download queue. No page
content, result titles/links or provider details were printed.
The normal maintenance process retained the same container, sandbox, PID and
starttime while a state-file metadata change was observed. Its configured cycle
is 30 seconds; the sample encountered the next write after 3.134 seconds. No
second maintenance instance or state-payload/log inspection was needed.

The bounded official-Ubuntu transfer passed: one verified piece, 1,677,898 received
bytes, actual NAS writes, unchanged queue and exact API/file cleanup. Complete and
incomplete data used one unique NAS test directory through qBittorrent's supported
per-torrent path override; global temporary-folder settings were unchanged.
Preallocation, export and autorun hazards cause refusal. Rate, time and byte
budgets are bounded; the normal password/cookie stays in protected maintenance.

An isolated startup test rejected a local ext4 download directory with exit78
and accepted the approved read-only CIFS mount with exit0. Only mount metadata was
read. This proves startup fallback rejection, not a physical NAS outage/recovery
drill. Actual Pod TCP/UDP, tunnel loss/recovery, no-fallback routing, DNS and
NetworkPolicy tests are recorded separately on NAS.

Rollback first stops the replacement and verifies controllers, Pods and actual
CRI processes are gone. Only then restore the retained Docker restart policies
and start that stack. Do not run both owners. A scoped startup audit found no
independent downloader Compose/cron/watchdog startup job; old sources/images remain
available for reviewed rollback.

References: [qBittorrent container guidance](https://github.com/qbittorrent/docker-qbittorrent-nox),
[Web API](https://github.com/qbittorrent/qBittorrent/wiki/WebUI-API-(qBittorrent-5.0)),
[per-torrent path handling](https://github.com/qbittorrent/qBittorrent/blob/release-5.2.0/src/base/bittorrent/sessionimpl.cpp#L2495),
[official Ubuntu metadata](https://releases.ubuntu.com/releases/26.04/),
[Kubernetes stateful fencing](https://kubernetes.io/docs/tasks/run-application/force-delete-stateful-set-pod/).
