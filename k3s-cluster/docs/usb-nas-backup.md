# Ordinary-file NAS backups on USB drives

The backup targets are independent ext4 filesystems attached to application
hosts. Each has an explicit UUID and a private identity marker. Files remain
ordinary files under `Current`, preserving their paths relative to the NAS.
Overwritten files are retained under `History`. The initial rollout does not
delete USB files when their NAS originals disappear and does not automatically
prune history. Thus `Current` can retain files deleted from the NAS; it is not an
exact deletion mirror. Copies stop and raise an alarm at the configured free-space
reserve, which is at least ten percent of the disk. This is a periodic copy,
not synchronous storage replication.

The host that physically holds a drive runs its copy job. K3s cannot move that
USB device to another node. Six-hour systemd timers are staggered and persistent;
the initial copy can run for days, and a timer does not start a second instance
while its job is active. Runtime locking also protects manual starts. Independent
minute status checks publish generic operational receipts even when copying is
blocked. An initial/incomplete copy must not be represented as a completed backup.
Runtime/service failures retry after fifteen minutes without exhausting a start
rate limit; the six-hour timer supplies the regular schedule. Mount-dependency
activation failures remain distinct from a failed running service.

## Mounts and source scope

Before formatting, identify the physical USB disk again from its recorded serial,
capacity and transport, and reject OS disks, mounted partitions and ambiguous
matches. Retain the source partition metadata and exact intended operation on NAS.
Real identifiers, file assignments, credentials and acceptance records remain
outside the code repository.

The copy runtime verifies the actual read-only NAS filesystem and the intended
ext4 UUID, rather than trusting mount-point directories. Files are accessed
through guarded open descriptors, so a missing mount cannot redirect work onto
the node's system disk. Source assignments must be disjoint and include capacity
headroom. Writes, partial transfers and history stay on the intended USB disk.

The source projection uses private ownership for the intended backup account.
`Current` and `History` are traversable by that account without broadening access
to every local user. This copy/browsing implementation provides backup-only
access to NAS health material; current live health storage remains on NAS.
On 5 December the user also authorised temporary live USB recovery during NAS
failure, including health data. That separate path must be designed and accepted;
this backup service does not promote storage or enable application writes.
No clinical data, file names, keys or credentials enter Git or a
cloud service. A running database needs its established consistent snapshot, not
an assumed-consistent copy of changing database files.

## Read-only browsing

`tools/render_usb_backup.py` accepts private JSON and renders host configurations;
it does not install or activate them. Each drive gets an authenticated, read-only
Samba share. SMB is bound to explicit LAN addresses and client networks, uses
port 445 and requires the existing nonroot share account. Passwords are provisioned
separately through protected input and are never accepted by the renderer.
New share connections run a filesystem guard and are refused when the intended
USB filesystem is unavailable. Symlink following and wide links are disabled.

An optional gateway provides one combined read-only tree using mergerfs. Its
local branches are the local `Current` directories; remote branches are read-only
NFS exports from the other backup host. Each export is restricted to the gateway's
exact address, requires its USB mount, and maps requests to the private backup
account. Nothing exports `History`, identity markers or the system disk.

The gateway checks every branch before first mounting the union and reports
completeness every minute. Share connections and the status check additionally
require the actual read-only mergerfs mount and its configured branch fingerprint;
healthy branches alone cannot expose an empty underlying gateway directory.
When all branches are available, the status job retries an unavailable union and
checks the actual mount again before reporting success.
The check does not require the original NAS: backup browsing must remain possible
when the source NAS is down. A missing disk/node reports an incomplete view, not
an empty successful backup. A remote hard-NFS outage can stall existing reads;
direct shares on surviving hosts remain the recovery path. The union supplies
one directory view and does not create an additional copy or parity protection.

## Rendered interface

The renderer returns a `files` mapping of absolute destination path to text, plus
`enable_units` and `start_mounts`. The installer must write configuration JSON
with root-only permissions and create the configured directories before starting
services. Runtime code goes under `/usr/local/libexec/homelab-usb-backup`;
private configuration goes under `/etc/homelab-usb-backup`.
The rendered Samba file is a complete, separate configuration, not a fragment to
append beneath an existing share section. Activation must explicitly select this
configuration or merge it deliberately while preserving the verified policy.

Each local drive configuration includes `disk_id`, `destination_root`,
`expected_uuid`, `source_root` and `evidence_root`, plus the identity marker and a
NAS assignment-manifest pointer. Actual source names and exclusion lists remain
inside that NAS manifest; the deployment controller refuses inline assignments
before publishing host configuration. The host-level configuration also includes
`share_user`, `client_cidrs`, `listen_addresses` and optional `nfs_clients`.
The optional `gateway` specifies its mount point, selected local drive IDs and
remote branches with their exact NFS source and local mount point.

Activate the rendered backup/status timers only after disk-identity, missing-mount,
sample copy/restore, authentication and read-only-share checks pass. Full initial
copy completion and later retention/restore checks are separate acceptance facts.

The renderer also supplies the browsing guards: `--check-branches` is the union's
startup prerequisite, `--check-share` checks the actual exported view for each new
SMB connection, and `--check-view --recover-view` publishes the minute operational
receipt and retries a missing union when its branches are available. The guards
read filesystem metadata, never file names or payloads.

`tools/deploy_usb_backup_private.py` reads the host's private deployment plan from
NAS and installs the rendered configuration through a protected zero-swap unit.
Its controller also requires a protected WSL context before reading private input
or the plan. Sudo authentication consumes only its password line; the remaining
JSON stream goes unchanged into the protected installer before it is parsed.
Existing owned files and operational before/after evidence are retained on NAS.
The controller never formats disks, copies credential files or records passwords.
An initial install with `start_copy: false` leaves copy timers disabled while
enabling inspection/status and read-only browsing for acceptance checks.

The coverage probe checks the NAS root and directory boundaries split across
drives. Newly created unassigned folders raise an alarm instead of silently
falling outside the backup. Its detailed assignment manifest and diagnostics
stay on NAS; the shared wall receives only freshness, health and counts.

Health backup copies are authorised on the inspected USB backup disks. Current
live applications still use NAS guards; the approved future temporary USB
recovery must preserve protections and safely reconcile back to NAS.
The Health writer already publishes
complete SQLite snapshots by atomic replacement. Generic copies of other live
databases are not a point-in-time application backup: retain their consistent
database exports/snapshots as well. Filesystem ownership exposed by a NAS mount
does not preserve the NAS appliance's complete user/share ACL configuration.
